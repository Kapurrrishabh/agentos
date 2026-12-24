"""Project-scoped cryptographic capability authentication for the AgentOS MCP server.

Implements locked Decision 4:
- High-entropy token generated per (client_id, project_id) pair.
- Raw secret stored exclusively in verified OS Keychain via ``CredentialManager``.
- Non-secret metadata (client_id, project_id, scopes, SHA-256 digest, expiry,
  revocation state) persisted in existing ``provider_credentials`` table.
- ``credential_ref`` is a non-secret reference; plaintext tokens are never stored
  in SQLite, logs, MCP config files, CLI arguments, or audit metadata.
- ``caller_session_id`` is attribution metadata ONLY and never authenticates a call.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.credentials.manager import CredentialManager
from app.credentials.security import SecureBackendError
from app.database.models import AuditLog, ProviderCredential

MCP_PROVIDER_TYPE = "mcp_client"
MCP_KEYCHAIN_SERVICE_PREFIX = "com.agentos.provider.mcp_client"

# Explicit MCP capability scopes.
SCOPE_PROJECT_READ = "project:read"
SCOPE_PROJECT_SEARCH = "project:search"
SCOPE_TASK_READ = "task:read"
SCOPE_TASK_WRITE = "task:write"
SCOPE_PROPOSAL_WRITE = "proposal:write"
SCOPE_INTEGRATION_WRITE = "integration:write"
SCOPE_MEMORY_READ = "memory:read"
SCOPE_MEMORY_WRITE = "memory:write"
SCOPE_DELEGATION_WRITE = "delegation:write"
SCOPE_MODEL_READ = "model:read"
# Let AgentOS put checked changes of free models into the worktree of a run. Only issued for a
# run whose agent may edit the same files without asking each time.
SCOPE_WORKTREE_PATCH = "worktree:patch"

ALL_MCP_SCOPES: frozenset[str] = frozenset(
    {
        SCOPE_PROJECT_READ,
        SCOPE_PROJECT_SEARCH,
        SCOPE_TASK_READ,
        SCOPE_TASK_WRITE,
        SCOPE_PROPOSAL_WRITE,
        SCOPE_INTEGRATION_WRITE,
        SCOPE_MEMORY_READ,
        SCOPE_MEMORY_WRITE,
        SCOPE_DELEGATION_WRITE,
        SCOPE_MODEL_READ,
        SCOPE_WORKTREE_PATCH,
    }
)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _sha256_hex(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


class MCPAuthError(PermissionError):
    """Raised when MCP authentication, scope, or project-isolation checks fail."""

    def __init__(self, message: str, *, reason_code: str = "MCP_AUTH_DENIED") -> None:
        super().__init__(message)
        self.reason_code = reason_code


class MCPClientContext(BaseModel):
    """Immutable authenticated MCP client context established before tool dispatch."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    client_id: str
    project_id: str
    scopes: frozenset[str]
    credential_ref: str
    expires_at: datetime
    revoked: bool = False
    rotation_count: int = 0

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes

    def is_valid(self, *, now: datetime | None = None) -> bool:
        if self.revoked:
            return False
        if not self.client_id or not self.project_id or not self.credential_ref:
            return False
        ts = _as_utc(now or datetime.now(UTC))
        return _as_utc(self.expires_at) > ts


class MCPAuthManager:
    """Issues, resolves, validates, and revokes Keychain-backed MCP capabilities."""

    def __init__(
        self,
        db: Session,
        *,
        credential_manager: CredentialManager | None = None,
    ) -> None:
        self.db = db
        self.credentials = credential_manager or CredentialManager(db)

    @staticmethod
    def credential_name(client_id: str, project_id: str) -> str:
        return f"{client_id}:{project_id}"

    @staticmethod
    def build_credential_ref(client_id: str, project_id: str) -> str:
        return CredentialManager.credential_ref(
            MCP_PROVIDER_TYPE,
            MCPAuthManager.credential_name(client_id, project_id),
        )

    def _audit(
        self,
        *,
        action: str,
        resource_id: str,
        result: str,
        metadata: dict[str, object],
    ) -> None:
        self.db.add(
            AuditLog(
                actor_type="orchestrator",
                action=action,
                resource_type="mcp_capability",
                resource_id=resource_id,
                result=result,
                metadata_json=metadata,
            )
        )

    def issue_capability(
        self,
        *,
        client_id: str,
        project_id: str,
        scopes: frozenset[str] | set[str] | list[str] | tuple[str, ...],
        ttl_seconds: int = 86400,
        now: datetime | None = None,
    ) -> MCPClientContext:
        """Issue a high-entropy project-scoped token stored solely in OS Keychain."""
        clean_client = client_id.strip() if isinstance(client_id, str) else ""
        clean_project = project_id.strip() if isinstance(project_id, str) else ""
        if not clean_client or not clean_project:
            raise MCPAuthError(
                "MCP client_id and project_id are required.",
                reason_code="MCP_INVALID_IDENTITY",
            )
        scope_set = frozenset(scopes)
        if not scope_set or not scope_set.issubset(ALL_MCP_SCOPES):
            unknown = sorted(scope_set - ALL_MCP_SCOPES)
            raise MCPAuthError(
                f"Invalid or empty MCP scopes: {unknown}",
                reason_code="MCP_INVALID_SCOPES",
            )

        backend = self.credentials.require_secure_backend()
        cred_name = self.credential_name(clean_client, clean_project)
        cred_ref = self.build_credential_ref(clean_client, clean_project)
        service_name, account_name = CredentialManager._keychain_coords(
            MCP_PROVIDER_TYPE, cred_name
        )

        token = secrets.token_urlsafe(32)
        token_digest = _sha256_hex(token)
        ts = _as_utc(now or datetime.now(UTC))
        expires_at = ts + timedelta(seconds=max(60, int(ttl_seconds)))

        try:
            backend.set_password(service_name, account_name, token)  # type: ignore[attr-defined]
        except Exception as exc:
            raise MCPAuthError(
                "Failed to persist MCP capability secret in OS Keychain.",
                reason_code="MCP_KEYCHAIN_ERROR",
            ) from exc

        row = (
            self.db.query(ProviderCredential)
            .filter(
                ProviderCredential.provider_type == MCP_PROVIDER_TYPE,
                ProviderCredential.credential_name == cred_name,
            )
            .first()
        )
        meta = {
            "client_id": clean_client,
            "project_id": clean_project,
            "scopes": sorted(scope_set),
            "token_sha256": token_digest,
            "expires_at": expires_at.isoformat(),
            "revoked": False,
        }
        if row is None:
            row = ProviderCredential(
                provider_type=MCP_PROVIDER_TYPE,
                category="mcp",
                credential_name=cred_name,
                credential_ref=cred_ref,
                auth_method="capability_token",
                connection_status="CONNECTED",
                expires_at=expires_at,
                metadata_json=meta,
            )
            self.db.add(row)
        else:
            row.credential_ref = cred_ref
            row.connection_status = "CONNECTED"
            row.revoked_at = None
            row.expires_at = expires_at
            row.rotation_count = (row.rotation_count or 0) + 1
            row.rotated_at = ts
            row.metadata_json = meta
            self.db.add(row)

        self.db.flush()
        self._audit(
            action="mcp_capability_issued",
            resource_id=cred_ref,
            result="issued",
            metadata={
                "client_id": clean_client,
                "project_id": clean_project,
                "scopes": sorted(scope_set),
                "expires_at": expires_at.isoformat(),
            },
        )
        self.db.commit()
        return MCPClientContext(
            client_id=clean_client,
            project_id=clean_project,
            scopes=scope_set,
            credential_ref=cred_ref,
            expires_at=expires_at,
            revoked=False,
            rotation_count=int(row.rotation_count or 0),
        )

    def revoke_capability(self, credential_ref: str, *, now: datetime | None = None) -> None:
        """Revoke an MCP capability in SQLite metadata and delete its Keychain secret."""
        row = (
            self.db.query(ProviderCredential)
            .filter(
                ProviderCredential.provider_type == MCP_PROVIDER_TYPE,
                ProviderCredential.credential_ref == credential_ref,
            )
            .first()
        )
        if row is None:
            raise MCPAuthError(
                "MCP capability credential reference not found.",
                reason_code="MCP_CREDENTIAL_NOT_FOUND",
            )
        ts = _as_utc(now or datetime.now(UTC))
        meta = dict(row.metadata_json or {})
        meta["revoked"] = True
        row.metadata_json = meta
        row.connection_status = "REVOKED"
        row.revoked_at = ts
        self.db.add(row)

        try:
            backend = self.credentials.require_secure_backend()
            service_name, account_name = CredentialManager._keychain_coords(
                MCP_PROVIDER_TYPE, row.credential_name
            )
            delete_fn = getattr(backend, "delete_password", None)
            if callable(delete_fn):
                delete_fn(service_name, account_name)
        except Exception:
            pass

        self._audit(
            action="mcp_capability_revoked",
            resource_id=credential_ref,
            result="revoked",
            metadata={"client_id": meta.get("client_id"), "project_id": meta.get("project_id")},
        )
        self.db.commit()

    def authenticate(
        self,
        credential_ref: str | None,
        *,
        expected_client_id: str | None = None,
        expected_project_id: str | None = None,
        presented_token: str | None = None,
        now: datetime | None = None,
    ) -> MCPClientContext:
        """Verify caller possession of an MCP capability against OS Keychain and DB.

        Stage 0R2 (F6): ``credential_ref`` is NOT bearer proof. The server MUST NOT
        fall back to the secret it reads from OS Keychain as proof that the caller
        possesses the capability. ``presented_token`` is mandatory.
        """
        if not isinstance(credential_ref, str) or not credential_ref.strip():
            raise MCPAuthError(
                "Missing MCP credential reference.",
                reason_code="MCP_MISSING_CREDENTIAL_REF",
            )
        if not isinstance(presented_token, str) or not presented_token.strip():
            raise MCPAuthError(
                "Caller-presented MCP capability token is required; "
                "credential_ref alone is not proof of possession.",
                reason_code="MCP_CALLER_TOKEN_REQUIRED",
            )
        clean_ref = credential_ref.strip()
        try:
            row = (
                self.db.execute(
                    select(ProviderCredential)
                    .where(
                        ProviderCredential.provider_type == MCP_PROVIDER_TYPE,
                        ProviderCredential.credential_ref == clean_ref,
                    )
                    .execution_options(populate_existing=True)
                )
                .scalars()
                .first()
            )
        except (SQLAlchemyError, OSError) as exc:
            raise MCPAuthError(
                "Authoritative MCP credential state could not be loaded.",
                reason_code="MCP_AUTH_STATE_UNAVAILABLE",
            ) from exc
        if row is None:
            raise MCPAuthError(
                "Unknown MCP credential reference.",
                reason_code="MCP_UNKNOWN_CREDENTIAL_REF",
            )

        meta = dict(row.metadata_json or {})
        if row.connection_status == "REVOKED" or bool(meta.get("revoked")) or row.revoked_at:
            raise MCPAuthError(
                "MCP capability has been revoked.",
                reason_code="MCP_CREDENTIAL_REVOKED",
            )

        client_id = str(meta.get("client_id") or "")
        project_id = str(meta.get("project_id") or "")
        stored_digest = str(meta.get("token_sha256") or "")
        raw_scopes = meta.get("scopes") or []
        raw_expires = meta.get("expires_at")
        if not client_id or not project_id or not stored_digest or not raw_expires:
            raise MCPAuthError(
                "MCP capability metadata is incomplete or invalid.",
                reason_code="MCP_INVALID_METADATA",
            )
        try:
            expires_at = _as_utc(datetime.fromisoformat(str(raw_expires)))
        except ValueError as exc:
            raise MCPAuthError(
                "MCP capability expiry metadata is invalid.",
                reason_code="MCP_INVALID_METADATA",
            ) from exc

        ts = _as_utc(now or datetime.now(UTC))
        if expires_at <= ts:
            raise MCPAuthError(
                "MCP capability has expired.",
                reason_code="MCP_CREDENTIAL_EXPIRED",
            )

        if expected_client_id is not None and client_id != expected_client_id:
            raise MCPAuthError(
                "MCP client identity does not match capability.",
                reason_code="MCP_CLIENT_MISMATCH",
            )
        if expected_project_id is not None and project_id != expected_project_id:
            raise MCPAuthError(
                "MCP project identity does not match capability.",
                reason_code="MCP_PROJECT_MISMATCH",
            )

        try:
            backend = self.credentials.require_secure_backend()
        except SecureBackendError as exc:
            raise MCPAuthError(
                f"OS Keychain unavailable for MCP authentication: {exc}",
                reason_code="MCP_KEYCHAIN_UNAVAILABLE",
            ) from exc

        service_name, account_name = CredentialManager._keychain_coords(
            MCP_PROVIDER_TYPE, row.credential_name
        )
        try:
            keychain_secret = backend.get_password(service_name, account_name)  # type: ignore[attr-defined]
        except Exception as exc:
            raise MCPAuthError(
                "Failed to read MCP capability from OS Keychain.",
                reason_code="MCP_KEYCHAIN_ERROR",
            ) from exc

        if not isinstance(keychain_secret, str) or not keychain_secret:
            raise MCPAuthError(
                "MCP capability secret missing from OS Keychain.",
                reason_code="MCP_KEYCHAIN_ITEM_MISSING",
            )

        presented_digest = _sha256_hex(presented_token)
        if not hmac.compare_digest(presented_digest, stored_digest):
            raise MCPAuthError(
                "Invalid MCP capability token.",
                reason_code="MCP_INVALID_TOKEN",
            )
        if not hmac.compare_digest(_sha256_hex(keychain_secret), stored_digest):
            raise MCPAuthError(
                "OS Keychain MCP capability does not match persisted digest.",
                reason_code="MCP_INVALID_TOKEN",
            )

        scopes = frozenset(str(s) for s in raw_scopes if str(s) in ALL_MCP_SCOPES)
        return MCPClientContext(
            client_id=client_id,
            project_id=project_id,
            scopes=scopes,
            credential_ref=clean_ref,
            expires_at=expires_at,
            revoked=False,
            rotation_count=int(row.rotation_count or 0),
        )

    def active_reference(self, client_id: str, project_id: str) -> str | None:
        """Return the reference of a client's unexpired, unrevoked access, if it has any."""
        row = (
            self.db.query(ProviderCredential)
            .filter(
                ProviderCredential.provider_type == MCP_PROVIDER_TYPE,
                ProviderCredential.credential_name == self.credential_name(client_id, project_id),
                ProviderCredential.revoked_at.is_(None),
            )
            .first()
        )
        if row is None or row.expires_at is None or _as_utc(row.expires_at) <= datetime.now(UTC):
            return None
        return row.credential_ref

    def authenticate_launch(self, credential_ref: str | None) -> MCPClientContext:
        """Authenticate a stdio server at launch, as locked Decision 4 specifies.

        The client's config holds only the reference. The secret is read from the Keychain of
        the macOS user who starts the server and goes through every normal check: digest,
        expiry, revocation, project and scopes. The reference by itself grants nothing: without
        access to that user's Keychain item this fails.
        """
        if not credential_ref or not credential_ref.strip():
            raise MCPAuthError(
                "No MCP credential reference is configured.",
                reason_code="MCP_MISSING_CREDENTIAL_REF",
            )
        prefix = CredentialManager.credential_ref(MCP_PROVIDER_TYPE, "")
        name = credential_ref.strip().removeprefix(prefix)
        if name == credential_ref.strip() or not name:
            raise MCPAuthError(
                "This is not an AgentOS MCP credential reference.",
                reason_code="MCP_UNKNOWN_CREDENTIAL_REF",
            )
        try:
            backend = self.credentials.require_secure_backend()
            service, account = CredentialManager._keychain_coords(MCP_PROVIDER_TYPE, name)
            secret = backend.get_password(service, account)  # type: ignore[attr-defined]
        except SecureBackendError as exc:
            raise MCPAuthError(
                f"The Keychain is not available: {exc}", reason_code="MCP_KEYCHAIN_UNAVAILABLE"
            ) from exc
        except Exception as exc:
            raise MCPAuthError(
                "The MCP credential could not be read from the Keychain.",
                reason_code="MCP_KEYCHAIN_ERROR",
            ) from exc
        if not secret:
            raise MCPAuthError(
                "The MCP credential is not in the Keychain.",
                reason_code="MCP_KEYCHAIN_ITEM_MISSING",
            )
        return self.authenticate(credential_ref, presented_token=secret)

    def revalidate_context(
        self,
        context: MCPClientContext,
        *,
        now: datetime | None = None,
    ) -> MCPClientContext:
        """Authoritatively re-read persisted credential state on every tool dispatch (F5).

        Prevents stale in-memory contexts in long-running MCP servers from surviving
        cross-session revocation, expiry, scope narrowing, or secret rotation.
        """
        if not context.is_valid(now=now):
            raise MCPAuthError(
                "MCP capability is expired, revoked, or invalid.",
                reason_code="MCP_CREDENTIAL_INVALID",
            )
        try:
            row = (
                self.db.execute(
                    select(ProviderCredential)
                    .where(
                        ProviderCredential.provider_type == MCP_PROVIDER_TYPE,
                        ProviderCredential.credential_ref == context.credential_ref,
                    )
                    .execution_options(populate_existing=True)
                )
                .scalars()
                .first()
            )
        except (SQLAlchemyError, OSError) as exc:
            raise MCPAuthError(
                "Authoritative MCP credential state could not be refreshed.",
                reason_code="MCP_AUTH_STATE_UNAVAILABLE",
            ) from exc

        if row is None:
            raise MCPAuthError(
                "MCP capability record is missing or has been deleted.",
                reason_code="MCP_CREDENTIAL_NOT_FOUND",
            )

        meta = dict(row.metadata_json or {})
        if row.connection_status == "REVOKED" or bool(meta.get("revoked")) or row.revoked_at:
            raise MCPAuthError(
                "MCP capability has been revoked.",
                reason_code="MCP_CREDENTIAL_REVOKED",
            )

        client_id = str(meta.get("client_id") or "")
        project_id = str(meta.get("project_id") or "")
        stored_digest = str(meta.get("token_sha256") or "")
        raw_scopes = meta.get("scopes") or []
        raw_expires = meta.get("expires_at")
        if not client_id or not project_id or not stored_digest or not raw_expires:
            raise MCPAuthError(
                "MCP capability metadata is incomplete or malformed.",
                reason_code="MCP_INVALID_METADATA",
            )
        if client_id != context.client_id:
            raise MCPAuthError(
                "MCP client identity no longer matches persisted credential.",
                reason_code="MCP_CLIENT_MISMATCH",
            )
        if project_id != context.project_id:
            raise MCPAuthError(
                "MCP project identity no longer matches persisted credential.",
                reason_code="MCP_PROJECT_MISMATCH",
            )
        current_rotation = int(row.rotation_count or 0)
        if current_rotation != context.rotation_count:
            raise MCPAuthError(
                "MCP capability has been rotated; re-authentication required.",
                reason_code="MCP_CREDENTIAL_ROTATED",
            )
        try:
            expires_at = _as_utc(datetime.fromisoformat(str(raw_expires)))
        except ValueError as exc:
            raise MCPAuthError(
                "MCP capability expiry metadata is invalid.",
                reason_code="MCP_INVALID_METADATA",
            ) from exc
        ts = _as_utc(now or datetime.now(UTC))
        if expires_at <= ts:
            raise MCPAuthError(
                "MCP capability has expired.",
                reason_code="MCP_CREDENTIAL_EXPIRED",
            )

        live_scopes = frozenset(str(s) for s in raw_scopes if str(s) in ALL_MCP_SCOPES)
        if not live_scopes:
            raise MCPAuthError(
                "MCP capability has no valid active scopes.",
                reason_code="MCP_INVALID_SCOPES",
            )

        return MCPClientContext(
            client_id=client_id,
            project_id=project_id,
            scopes=live_scopes,
            credential_ref=context.credential_ref,
            expires_at=expires_at,
            revoked=False,
            rotation_count=current_rotation,
        )
