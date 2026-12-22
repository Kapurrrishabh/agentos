"""Secure CredentialManager backed by verified OS Keychain + SQLite metadata only."""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.credentials.security import (
    CredentialValidationError,
    KeychainBackendStatus,
    SecretRedactor,
    SecureBackendError,
    secure_store,
    verify_secure_keyring_backend,
)
from app.database.models import AuditLog, ProviderCredential

KEYCHAIN_SERVICE_PREFIX = "com.agentos.provider"

_PLACEHOLDER_MARKERS = (
    "your-key",
    "your_key",
    "your-api-key",
    "your-token",
    "changeme",
    "placeholder",
    "replace-me",
    "example-key",
)

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class CredentialMetadata(BaseModel):
    """Non-secret credential lifecycle record safe for CLI display and SQLite storage."""

    model_config = ConfigDict(extra="forbid")

    provider_type: str
    category: str
    credential_name: str
    credential_ref: str
    auth_method: str
    connection_status: str
    account_ref: str | None = None
    rotation_count: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None
    last_verified_at: datetime | None = None
    rotated_at: datetime | None = None
    revoked_at: datetime | None = None
    expires_at: datetime | None = None
    is_expired: bool = False
    has_secret_in_store: bool = False
    has_env_fallback: bool = False
    metadata: dict[str, object] = Field(default_factory=dict)


class CredentialManager:
    """Stores secrets ONLY in a verified OS Keychain and metadata ONLY in SQLite."""

    def __init__(
        self,
        session: Session,
        *,
        keyring_backend: object | None = None,
        allow_test_backend: bool = False,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self.session = session
        self._keyring_backend = keyring_backend
        self._allow_test_backend = allow_test_backend
        self.redactor = redactor or SecretRedactor()

    def check_backend(self) -> KeychainBackendStatus:
        return verify_secure_keyring_backend(
            self._keyring_backend,
            allow_test_backend=self._allow_test_backend,
        )

    def require_secure_backend(self) -> object:
        status = self.check_backend()
        if not status.is_secure or not status.available:
            raise SecureBackendError(status.reason)
        if self._keyring_backend is not None:
            return secure_store(self._keyring_backend)
        import keyring

        return secure_store(keyring.get_keyring())

    @staticmethod
    def credential_ref(provider_type: str, credential_name: str = "api_key") -> str:
        return f"{KEYCHAIN_SERVICE_PREFIX}:{provider_type.lower()}:{credential_name}"

    @staticmethod
    def _keychain_coords(provider_type: str, credential_name: str) -> tuple[str, str]:
        return (f"{KEYCHAIN_SERVICE_PREFIX}.{provider_type.lower()}", credential_name)

    @staticmethod
    def validate_secret_format(
        provider_type: str,
        secret: str,
        credential_name: str = "api_key",
    ) -> None:
        if not isinstance(secret, str):
            raise CredentialValidationError("Credential value must be a string.")
        cleaned = secret.strip()
        if not cleaned:
            raise CredentialValidationError(
                f"Credential '{credential_name}' for '{provider_type}' cannot be empty."
            )
        if _CONTROL_CHAR_RE.search(cleaned):
            raise CredentialValidationError(
                f"Credential '{credential_name}' contains invalid control characters or newlines."
            )
        if any(ch.isspace() for ch in cleaned):
            raise CredentialValidationError(
                f"Credential '{credential_name}' must not contain whitespace."
            )
        lowered = cleaned.lower()
        if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
            raise CredentialValidationError(
                f"Credential '{credential_name}' appears to be a placeholder value."
            )
        if lowered == "x" * len(lowered) or len(set(cleaned)) <= 1:
            raise CredentialValidationError(
                f"Credential '{credential_name}' is not a valid credential value."
            )
        if credential_name == "account_id":
            if len(cleaned) < 6:
                raise CredentialValidationError(
                    "Cloudflare account_id must be at least 6 characters."
                )
            return
        if len(cleaned) < 8:
            raise CredentialValidationError(
                f"Credential '{credential_name}' for '{provider_type}' is too short "
                "(minimum 8 characters)."
            )

    def _get_row(self, provider_type: str, credential_name: str) -> ProviderCredential | None:
        return (
            self.session.query(ProviderCredential)
            .filter(
                ProviderCredential.provider_type == provider_type.lower(),
                ProviderCredential.credential_name == credential_name,
            )
            .first()
        )

    def _audit(
        self,
        action: str,
        provider_type: str,
        *,
        actor: str,
        credential_name: str,
        metadata: dict[str, object] | None = None,
    ) -> None:
        safe_meta = self.redactor.redact_mapping(
            {
                "provider_type": provider_type.lower(),
                "credential_name": credential_name,
                "credential_ref": self.credential_ref(provider_type, credential_name),
                **(metadata or {}),
            }
        )
        self.session.add(
            AuditLog(
                actor_type="user" if actor == "cli" else "system",
                actor_id=actor,
                action=action,
                resource_type="provider_credential",
                resource_id=f"{provider_type.lower()}:{credential_name}",
                result="ok",
                metadata_json=safe_meta,
            )
        )

    def _has_secret_in_store(self, provider_type: str, credential_name: str) -> bool:
        status = self.check_backend()
        if not status.is_secure or not status.available:
            return False
        try:
            backend = self.require_secure_backend()
            service, account = self._keychain_coords(provider_type, credential_name)
            return bool(backend.get_password(service, account))
        except Exception:
            return False

    def _to_metadata(
        self,
        row: ProviderCredential,
        *,
        env_var: str | None = None,
    ) -> CredentialMetadata:
        now = _utc_now()
        exp = _as_utc(row.expires_at)
        expired = bool(exp is not None and exp <= now)
        has_store = self._has_secret_in_store(row.provider_type, row.credential_name)
        has_env = bool(env_var and os.environ.get(env_var))
        return CredentialMetadata(
            provider_type=row.provider_type,
            category=row.category,
            credential_name=row.credential_name,
            credential_ref=row.credential_ref,
            auth_method=row.auth_method,
            connection_status="credential_expired" if expired else row.connection_status,
            account_ref=row.account_ref,
            rotation_count=row.rotation_count,
            created_at=_as_utc(row.created_at),
            updated_at=_as_utc(row.updated_at),
            last_verified_at=_as_utc(row.last_verified_at),
            rotated_at=_as_utc(row.rotated_at),
            revoked_at=_as_utc(row.revoked_at),
            expires_at=exp,
            is_expired=expired,
            has_secret_in_store=has_store,
            has_env_fallback=has_env,
            metadata=self.redactor.redact_mapping(dict(row.metadata_json or {})),
        )

    def add_credential(
        self,
        provider_type: str,
        category: str,
        secret: str,
        *,
        credential_name: str = "api_key",
        account_ref: str | None = None,
        expires_at: datetime | None = None,
        metadata: dict[str, object] | None = None,
        actor: str = "cli",
    ) -> CredentialMetadata:
        """Validate, store secret in verified OS Keychain, and save metadata in SQLite."""
        ptype = provider_type.lower()
        cleaned = secret.strip() if isinstance(secret, str) else ""
        self.validate_secret_format(ptype, cleaned, credential_name=credential_name)
        self.redactor.register(cleaned)

        backend = self.require_secure_backend()
        service, account = self._keychain_coords(ptype, credential_name)
        backend.set_password(service, account, cleaned)

        now = _utc_now()
        safe_meta = self.redactor.redact_mapping(dict(metadata or {}))
        safe_meta.pop("secret", None)
        safe_meta.pop("api_key", None)
        safe_meta.pop("api_token", None)

        row = self._get_row(ptype, credential_name)
        is_rotation = row is not None and row.revoked_at is None
        if row is None:
            row = ProviderCredential(
                provider_type=ptype,
                category=category,
                credential_name=credential_name,
                credential_ref=self.credential_ref(ptype, credential_name),
                auth_method="keychain_api_key",
                connection_status="connected",
                account_ref=account_ref,
                rotation_count=0,
                created_at=now,
                updated_at=now,
                expires_at=_as_utc(expires_at),
                metadata_json=safe_meta,
            )
            self.session.add(row)
            action = "credential_added"
        else:
            row.category = category
            row.credential_ref = self.credential_ref(ptype, credential_name)
            row.auth_method = "keychain_api_key"
            row.connection_status = "connected"
            if account_ref is not None:
                row.account_ref = account_ref
            row.revoked_at = None
            row.expires_at = _as_utc(expires_at)
            row.updated_at = now
            row.metadata_json = safe_meta
            if is_rotation:
                row.rotation_count += 1
                row.rotated_at = now
                action = "credential_rotated"
            else:
                action = "credential_added"

        self._audit(
            action,
            ptype,
            actor=actor,
            credential_name=credential_name,
            metadata={
                "category": category,
                "auth_method": "keychain_api_key",
                "rotation_count": row.rotation_count,
            },
        )
        self.session.commit()
        self.session.refresh(row)
        return self._to_metadata(row)

    def replace_credential(
        self,
        provider_type: str,
        category: str,
        new_secret: str,
        *,
        credential_name: str = "api_key",
        account_ref: str | None = None,
        expires_at: datetime | None = None,
        metadata: dict[str, object] | None = None,
        actor: str = "cli",
    ) -> CredentialMetadata:
        return self.add_credential(
            provider_type,
            category,
            new_secret,
            credential_name=credential_name,
            account_ref=account_ref,
            expires_at=expires_at,
            metadata=metadata,
            actor=actor,
        )

    def rotate_credential(
        self,
        provider_type: str,
        category: str,
        new_secret: str,
        *,
        credential_name: str = "api_key",
        account_ref: str | None = None,
        expires_at: datetime | None = None,
        metadata: dict[str, object] | None = None,
        actor: str = "cli",
    ) -> CredentialMetadata:
        return self.add_credential(
            provider_type,
            category,
            new_secret,
            credential_name=credential_name,
            account_ref=account_ref,
            expires_at=expires_at,
            metadata=metadata,
            actor=actor,
        )

    def retrieve_credential(
        self,
        provider_type: str,
        *,
        authorized_provider: str,
        credential_name: str = "api_key",
        env_var: str | None = None,
        fallback_env_vars: tuple[str, ...] = (),
    ) -> tuple[str | None, str]:
        """Retrieve a secret ONLY for the matching authorized provider.

        Returns `(secret, source)` where source is one of:
        `keychain`, `env_var`, `revoked`, `expired`, `missing`.
        """
        ptype = provider_type.lower()
        if authorized_provider.lower() != ptype:
            raise CredentialValidationError(
                f"Cross-provider credential access denied: '{authorized_provider}' "
                f"cannot retrieve credentials belonging to '{ptype}'."
            )

        row = self._get_row(ptype, credential_name)
        if row is not None:
            if row.revoked_at is not None:
                return (None, "revoked")
            exp = _as_utc(row.expires_at)
            if exp is not None and exp <= _utc_now():
                if row.connection_status != "credential_expired":
                    row.connection_status = "credential_expired"
                    self.session.commit()
                return (None, "expired")

        # Try verified OS Keychain first.
        backend_status = self.check_backend()
        if backend_status.is_secure and backend_status.available:
            try:
                backend = self.require_secure_backend()
                service, account = self._keychain_coords(ptype, credential_name)
                value = backend.get_password(service, account)
                if value:
                    self.redactor.register(value)
                    return (value, "keychain")
            except Exception:
                pass

        # Read-only fallback to explicitly declared environment variables.
        env_candidates = (env_var, *fallback_env_vars) if env_var else fallback_env_vars
        for var in env_candidates:
            if not var:
                continue
            env_value = os.environ.get(var)
            if env_value:
                self.redactor.register(env_value)
                return (env_value, f"env_var:{var}")

        return (None, "missing")

    def revoke_credential(
        self,
        provider_type: str,
        *,
        credential_name: str = "api_key",
        actor: str = "cli",
    ) -> CredentialMetadata | None:
        """Delete secret from Keychain (if present) and mark metadata revoked."""
        ptype = provider_type.lower()
        backend_status = self.check_backend()
        if backend_status.is_secure and backend_status.available:
            backend = self.require_secure_backend()
            service, account = self._keychain_coords(ptype, credential_name)
            try:
                existing = backend.get_password(service, account)
                if existing is not None:
                    backend.delete_password(service, account)
            except Exception:
                # Deletion is idempotent if entry already does not exist.
                pass

        row = self._get_row(ptype, credential_name)
        now = _utc_now()
        if row is None:
            return None
        row.revoked_at = now
        row.connection_status = "not_configured"
        row.updated_at = now
        self._audit(
            "credential_revoked",
            ptype,
            actor=actor,
            credential_name=credential_name,
            metadata={"connection_status": "not_configured"},
        )
        self.session.commit()
        self.session.refresh(row)
        return self._to_metadata(row)

    def disconnect_provider(
        self,
        provider_type: str,
        *,
        credential_names: tuple[str, ...] = ("api_key",),
        actor: str = "cli",
    ) -> list[CredentialMetadata]:
        """Revoke all stored credentials associated with a provider."""
        ptype = provider_type.lower()
        existing_rows = (
            self.session.query(ProviderCredential)
            .filter(ProviderCredential.provider_type == ptype)
            .all()
        )
        names = set(credential_names) | {row.credential_name for row in existing_rows}
        results: list[CredentialMetadata] = []
        for name in sorted(names):
            revoked = self.revoke_credential(ptype, credential_name=name, actor=actor)
            if revoked is not None:
                results.append(revoked)
        return results

    def mark_verified(
        self,
        provider_type: str,
        *,
        status: str,
        credential_name: str = "api_key",
        account_ref: str | None = None,
        metadata: dict[str, object] | None = None,
    ) -> CredentialMetadata | None:
        row = self._get_row(provider_type.lower(), credential_name)
        if row is None:
            return None
        row.connection_status = status
        row.last_verified_at = _utc_now()
        if account_ref is not None:
            row.account_ref = account_ref
        if metadata is not None:
            merged = dict(row.metadata_json or {})
            merged.update(self.redactor.redact_mapping(metadata))
            row.metadata_json = merged
        row.updated_at = _utc_now()
        self.session.commit()
        self.session.refresh(row)
        return self._to_metadata(row)

    def record_native_auth(
        self,
        provider_type: str,
        category: str,
        *,
        auth_method: str,
        status: str,
        account_ref: str | None = None,
        metadata: dict[str, object] | None = None,
    ) -> CredentialMetadata:
        """Persist non-secret auth status for native CLI/daemon providers without copying tokens."""
        ptype = provider_type.lower()
        now = _utc_now()
        safe_meta = self.redactor.redact_mapping(dict(metadata or {}))
        row = self._get_row(ptype, "native_auth")
        if row is None:
            row = ProviderCredential(
                provider_type=ptype,
                category=category,
                credential_name="native_auth",
                credential_ref=f"native:{ptype}",
                auth_method=auth_method,
                connection_status=status,
                account_ref=account_ref,
                rotation_count=0,
                created_at=now,
                updated_at=now,
                last_verified_at=now,
                metadata_json=safe_meta,
            )
            self.session.add(row)
        else:
            row.category = category
            row.auth_method = auth_method
            row.connection_status = status
            if account_ref is not None:
                row.account_ref = account_ref
            row.last_verified_at = now
            row.updated_at = now
            row.metadata_json = safe_meta
        self.session.commit()
        self.session.refresh(row)
        return self._to_metadata(row)

    def get_status(
        self,
        provider_type: str | None = None,
        *,
        env_var_map: dict[tuple[str, str], str] | None = None,
    ) -> list[CredentialMetadata]:
        query = self.session.query(ProviderCredential)
        if provider_type:
            query = query.filter(ProviderCredential.provider_type == provider_type.lower())
        rows = query.order_by(
            ProviderCredential.category,
            ProviderCredential.provider_type,
            ProviderCredential.credential_name,
        ).all()
        lookup = env_var_map or {}
        return [
            self._to_metadata(row, env_var=lookup.get((row.provider_type, row.credential_name)))
            for row in rows
        ]
