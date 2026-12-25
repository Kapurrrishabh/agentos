"""Dedicated approval lifecycle for verification-command execution (Stage 0.2).

Distinct from generic ``Approval`` (file mutation, Git merge, or agent
permission approvals). Never stores raw credentials or unredacted command
arguments — persists only cryptographic binding digests and redacted previews.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import sys
import threading
import weakref
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.models import AuditLog, VerificationApprovalStatus, VerificationCommandApproval
from app.security.display import visible
from app.security.redaction import SecretRedactor
from app.security.sandbox import has_sandbox

APPROVAL_KIND = "verification_command_execution"
DEFAULT_APPROVAL_TTL_SECONDS = 900  # 15 minutes
MAX_APPROVAL_TTL_SECONDS = 900  # Untrusted configuration cannot extend this hard cap.

NATIVE_PRIVILEGE_WARNING = (
    "This command will run with your current macOS user privileges. "
    "AgentOS does not sandbox this native process."
)

# Disallowed non-human actors for granting verification command approvals.
_NON_HUMAN_ACTORS: frozenset[str] = frozenset(
    {"", "system", "agent", "worker", "inference_worker", "coding_agent", "auto", "bot"}
)

# Stable, non-secret reason codes.
REASON_APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
REASON_APPROVAL_EXPIRED = "APPROVAL_EXPIRED"
REASON_APPROVAL_REVOKED = "APPROVAL_REVOKED"
REASON_APPROVAL_DENIED = "APPROVAL_DENIED"
REASON_APPROVAL_BINDING_MISMATCH = "APPROVAL_BINDING_MISMATCH"
REASON_CONFIG_DIGEST_MISMATCH = "CONFIG_DIGEST_MISMATCH"
REASON_EXECUTABLE_IDENTITY_MISMATCH = "EXECUTABLE_IDENTITY_MISMATCH"
REASON_VERIFICATION_CWD_DENIED = "VERIFICATION_CWD_DENIED"
REASON_VERIFICATION_SCOPE_DENIED = "VERIFICATION_SCOPE_DENIED"
REASON_SHELL_EXECUTION_FORBIDDEN = "SHELL_EXECUTION_FORBIDDEN"
REASON_INVALID_COMMAND_CONFIG = "INVALID_COMMAND_CONFIG"
REASON_EXECUTABLE_NOT_FOUND = "EXECUTABLE_NOT_FOUND"
REASON_REDACTION_FAILED = "REDACTION_FAILED"
REASON_OUTPUT_LIMIT_EXCEEDED = "OUTPUT_LIMIT_EXCEEDED"
REASON_TIMED_OUT = "TIMED_OUT"
REASON_INTERACTIVE_TERMINAL_REQUIRED = "INTERACTIVE_TERMINAL_REQUIRED"
REASON_INVALID_HUMAN_CONFIRMATION = "INVALID_HUMAN_CONFIRMATION"
REASON_HUMAN_CONFIRMATION_ALREADY_CONSUMED = "HUMAN_CONFIRMATION_ALREADY_CONSUMED"


# Module-private sentinel and lock-protected weak-reference registry for issued human
# confirmation capabilities. Application-level control only — never serialized, copied,
# or persisted to SQLite, and not a security boundary against arbitrary malicious code
# running inside the same Python process or under the same OS user.
_CONFIRMATION_SENTINEL: object = object()
_CONFIRMATION_REGISTRY_LOCK = threading.Lock()
_ISSUED_CONFIRMATIONS: weakref.WeakKeyDictionary[HumanApprovalConfirmation, bool] = (
    weakref.WeakKeyDictionary()
)


class VerificationApprovalError(ValueError):
    """Raised on invalid verification-command approval transitions, actors, or capabilities."""

    def __init__(self, message: str, *, reason_code: str | None = None) -> None:
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(frozen=True, eq=False)
class HumanApprovalConfirmation:
    """Short-lived in-process capability proving interactive human confirmation.

    Uses identity-based equality/hashing (``eq=False``) and supports weak references
    so registry membership is bound to the exact issued instance and reclaimed on GC.
    Never serialized, copied, or persisted to SQLite. Application-level control only;
    does not protect against arbitrary malicious code running under the same OS user.
    """

    approval_id: str
    _marker: object = field(repr=False)

    def __copy__(self) -> HumanApprovalConfirmation:
        raise TypeError("HumanApprovalConfirmation cannot be copied.")

    def __deepcopy__(self, memo: object) -> HumanApprovalConfirmation:
        raise TypeError("HumanApprovalConfirmation cannot be copied.")

    def __getstate__(self) -> object:
        raise TypeError("HumanApprovalConfirmation is not serializable.")

    def __reduce__(self) -> tuple[object, ...]:
        raise TypeError("HumanApprovalConfirmation is not serializable.")


def _issue_human_confirmation(approval_id: str) -> HumanApprovalConfirmation:
    confirmation = HumanApprovalConfirmation(
        approval_id=approval_id,
        _marker=_CONFIRMATION_SENTINEL,
    )
    with _CONFIRMATION_REGISTRY_LOCK:
        _ISSUED_CONFIRMATIONS[confirmation] = False
    return confirmation


def _consume_human_confirmation_atomic(
    confirmation: object,
    approval_id: str,
) -> HumanApprovalConfirmation:
    if not isinstance(confirmation, HumanApprovalConfirmation):
        raise VerificationApprovalError(
            "Verification command approval requires an interactive human confirmation capability.",
            reason_code=REASON_INVALID_HUMAN_CONFIRMATION,
        )
    if confirmation._marker is not _CONFIRMATION_SENTINEL:
        raise VerificationApprovalError(
            "Invalid or forged human confirmation capability.",
            reason_code=REASON_INVALID_HUMAN_CONFIRMATION,
        )
    if confirmation.approval_id != approval_id:
        raise VerificationApprovalError(
            "Human confirmation capability does not match the requested approval ID.",
            reason_code=REASON_INVALID_HUMAN_CONFIRMATION,
        )
    with _CONFIRMATION_REGISTRY_LOCK:
        consumed = _ISSUED_CONFIRMATIONS.get(confirmation)
        if consumed is None:
            raise VerificationApprovalError(
                "Human confirmation capability was not issued by the trusted prompt.",
                reason_code=REASON_INVALID_HUMAN_CONFIRMATION,
            )
        if consumed:
            raise VerificationApprovalError(
                "Human confirmation capability has already been consumed.",
                reason_code=REASON_HUMAN_CONFIRMATION_ALREADY_CONSUMED,
            )
        _ISSUED_CONFIRMATIONS[confirmation] = True
    return confirmation


def _has_interactive_terminal() -> bool:
    """Return True only when BOTH real sys.stdin and sys.stdout are interactive TTYs."""
    try:
        stdin_fn = getattr(sys.stdin, "isatty", None)
        stdout_fn = getattr(sys.stdout, "isatty", None)
        if not callable(stdin_fn) or not callable(stdout_fn):
            return False
        return bool(stdin_fn()) and bool(stdout_fn())
    except Exception:
        return False


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def compute_command_binding_digest(
    *,
    canonical_repo_root: str,
    config_sha256: str,
    executable_path: str,
    argv: list[str] | tuple[str, ...],
    canonical_working_dir: str,
    scopes: list[str] | tuple[str, ...],
) -> str:
    """Compute a deterministic SHA-256 digest binding every execution parameter."""
    payload = {
        "approval_kind": APPROVAL_KIND,
        "canonical_repo_root": canonical_repo_root,
        "config_sha256": config_sha256,
        "executable_path": executable_path,
        "argv": list(argv),
        "canonical_working_dir": canonical_working_dir,
        "scopes": sorted(set(scopes)),
    }
    canonical_json = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def build_redacted_preview(
    argv: list[str] | tuple[str, ...],
    redactor: SecretRedactor,
) -> str:
    """Build a human-readable, redacted command preview. Fails closed on redaction error."""
    redacted_parts = [redactor.redact_text(arg) for arg in argv]
    return shlex.join(redacted_parts)


class VerificationCommandBinding(BaseModel):
    """Immutable binding describing a single exact verification command invocation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    canonical_repo_root: str
    config_sources: tuple[str, ...]
    config_sha256: str
    executable_path: str
    argv: tuple[str, ...]
    canonical_working_dir: str
    scopes: tuple[str, ...]
    command_binding_digest: str
    argv_redacted_preview: str

    @classmethod
    def create(
        cls,
        *,
        canonical_repo_root: str,
        config_sources: list[str] | tuple[str, ...],
        config_sha256: str,
        executable_path: str,
        argv: list[str] | tuple[str, ...],
        canonical_working_dir: str,
        scopes: list[str] | tuple[str, ...],
        redactor: SecretRedactor,
    ) -> VerificationCommandBinding:
        norm_scopes = tuple(sorted(set(scopes)))
        norm_argv = tuple(argv)
        digest = compute_command_binding_digest(
            canonical_repo_root=canonical_repo_root,
            config_sha256=config_sha256,
            executable_path=executable_path,
            argv=norm_argv,
            canonical_working_dir=canonical_working_dir,
            scopes=norm_scopes,
        )
        preview = build_redacted_preview(norm_argv, redactor)
        return cls(
            canonical_repo_root=canonical_repo_root,
            config_sources=tuple(config_sources),
            config_sha256=config_sha256,
            executable_path=executable_path,
            argv=norm_argv,
            canonical_working_dir=canonical_working_dir,
            scopes=norm_scopes,
            command_binding_digest=digest,
            argv_redacted_preview=preview,
        )


def _classify_binding_mismatch(
    candidate: VerificationCommandApproval,
    binding: VerificationCommandBinding,
) -> str:
    """Return the most specific stable mismatch reason code between approval and binding."""
    if candidate.canonical_repo_root != binding.canonical_repo_root:
        return REASON_APPROVAL_BINDING_MISMATCH
    if candidate.config_sha256 != binding.config_sha256:
        return REASON_CONFIG_DIGEST_MISMATCH
    if candidate.executable_path != binding.executable_path:
        return REASON_EXECUTABLE_IDENTITY_MISMATCH
    if candidate.canonical_working_dir != binding.canonical_working_dir:
        return REASON_VERIFICATION_CWD_DENIED
    if sorted(set(candidate.scopes_json or [])) != sorted(set(binding.scopes)):
        return REASON_VERIFICATION_SCOPE_DENIED
    return REASON_APPROVAL_BINDING_MISMATCH


class VerificationApprovalService:
    """Manages dedicated verification-command execution approvals and audit events."""

    def __init__(self, db: Session, *, redactor: SecretRedactor | None = None) -> None:
        self.db = db
        self.redactor = redactor or SecretRedactor()

    def _audit(
        self,
        *,
        actor_type: str,
        actor_id: str | None,
        action: str,
        resource_id: str,
        result: str,
        metadata: dict[str, object],
    ) -> None:
        safe_meta = self.redactor.redact_mapping(metadata)
        self.db.add(
            AuditLog(
                actor_type=actor_type,
                actor_id=actor_id,
                action=action,
                resource_type="verification_command_approval",
                resource_id=resource_id,
                result=result,
                metadata_json=safe_meta,
            )
        )

    def request_approval(
        self,
        binding: VerificationCommandBinding,
        *,
        proposal_id: str | None = None,
        task_id: str | None = None,
        requested_by: str = "system",
        ttl_seconds: int = DEFAULT_APPROVAL_TTL_SECONDS,
        now: datetime | None = None,
    ) -> VerificationCommandApproval:
        """Create (or reuse existing active PENDING) request without executing anything."""
        ts = _as_utc(now or datetime.now(UTC))
        # Hard cap TTL at MAX_APPROVAL_TTL_SECONDS (15 minutes); never extend past cap.
        effective_ttl = max(1, min(int(ttl_seconds), MAX_APPROVAL_TTL_SECONDS))

        existing = (
            self.db.query(VerificationCommandApproval)
            .filter(
                VerificationCommandApproval.approval_kind == APPROVAL_KIND,
                VerificationCommandApproval.command_binding_digest
                == binding.command_binding_digest,
                VerificationCommandApproval.status == VerificationApprovalStatus.PENDING.value,
            )
            .order_by(VerificationCommandApproval.created_at.desc())
            .first()
        )
        if existing is not None and _as_utc(existing.expires_at) > ts:
            return existing

        approval = VerificationCommandApproval(
            approval_kind=APPROVAL_KIND,
            proposal_id=proposal_id,
            task_id=task_id,
            canonical_repo_root=binding.canonical_repo_root,
            config_sources_json=list(binding.config_sources),
            config_sha256=binding.config_sha256,
            executable_path=binding.executable_path,
            argv_redacted_preview=binding.argv_redacted_preview,
            canonical_working_dir=binding.canonical_working_dir,
            scopes_json=list(binding.scopes),
            command_binding_digest=binding.command_binding_digest,
            status=VerificationApprovalStatus.PENDING.value,
            requested_by=self.redactor.redact_text(requested_by),
            created_at=ts,
            expires_at=ts + timedelta(seconds=effective_ttl),
        )
        self.db.add(approval)
        self.db.flush()
        self._audit(
            actor_type="system",
            actor_id=None,
            action="verification_approval_requested",
            resource_id=approval.id,
            result="pending",
            metadata={
                "approval_id": approval.id,
                "approval_kind": APPROVAL_KIND,
                "proposal_id": proposal_id,
                "config_sha256": binding.config_sha256,
                "command_binding_digest": binding.command_binding_digest,
                "argv_redacted_preview": binding.argv_redacted_preview,
                "scopes": list(binding.scopes),
                "expires_at": approval.expires_at.isoformat(),
            },
        )
        self.db.commit()
        self.db.refresh(approval)
        return approval

    def _expire_if_eligible(
        self,
        approval_id: str,
        ts: datetime,
        *,
        commit: bool = True,
    ) -> bool:
        """Conditionally transition an eligible PENDING/APPROVED record to EXPIRED."""
        result = self.db.execute(
            update(VerificationCommandApproval)
            .where(
                VerificationCommandApproval.id == approval_id,
                VerificationCommandApproval.approval_kind == APPROVAL_KIND,
                VerificationCommandApproval.status.in_(
                    [
                        VerificationApprovalStatus.PENDING.value,
                        VerificationApprovalStatus.APPROVED.value,
                    ]
                ),
                VerificationCommandApproval.expires_at <= ts,
            )
            .values(status=VerificationApprovalStatus.EXPIRED.value)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            if commit:
                self.db.rollback()
                self.db.expire_all()
            return False
        self._audit(
            actor_type="system",
            actor_id=None,
            action="verification_approval_expired",
            resource_id=approval_id,
            result="expired",
            metadata={"approval_id": approval_id},
        )
        if commit:
            self.db.commit()
            self.db.expire_all()
        return True

    def grant_approval(
        self,
        approval_id: str,
        *,
        approved_by: str,
        confirmation: HumanApprovalConfirmation | None = None,
        actor_type: str = "human_cli",
        now: datetime | None = None,
    ) -> VerificationCommandApproval:
        """Explicit human grant with atomic capability consumption and conditional SQL UPDATE."""
        if not isinstance(approval_id, str) or not approval_id.strip():
            raise VerificationApprovalError(
                "Verification command approval ID must be a non-empty string.",
                reason_code=REASON_INVALID_HUMAN_CONFIRMATION,
            )
        if actor_type not in {"human", "human_cli", "human_tui", "user"}:
            raise VerificationApprovalError(
                f"Actor type '{actor_type}' is not permitted to grant verification approvals."
            )
        if not isinstance(approved_by, str) or approved_by.strip().lower() in _NON_HUMAN_ACTORS:
            raise VerificationApprovalError(
                "Verification command approval requires an explicit human actor."
            )
        approval = self.db.get(VerificationCommandApproval, approval_id)
        if approval is None or approval.approval_kind != APPROVAL_KIND:
            raise VerificationApprovalError("Verification command approval not found.")

        if approval.status != VerificationApprovalStatus.PENDING.value:
            code: str | None = None
            if approval.status == VerificationApprovalStatus.REVOKED.value:
                code = REASON_APPROVAL_REVOKED
            elif approval.status == VerificationApprovalStatus.DENIED.value:
                code = REASON_APPROVAL_DENIED
            elif approval.status == VerificationApprovalStatus.EXPIRED.value:
                code = REASON_APPROVAL_EXPIRED
            raise VerificationApprovalError(
                f"Cannot grant approval in status '{approval.status}'.",
                reason_code=code,
            )
        ts = _as_utc(now or datetime.now(UTC))
        if _as_utc(approval.expires_at) <= ts:
            self._expire_if_eligible(approval.id, ts, commit=True)
            raise VerificationApprovalError(
                "Verification command approval has expired.",
                reason_code=REASON_APPROVAL_EXPIRED,
            )

        # Snapshot metadata before issuing the conditional UPDATE (synchronize_session=False).
        audit_metadata = {
            "approval_id": approval.id,
            "approval_kind": APPROVAL_KIND,
            "config_sha256": approval.config_sha256,
            "command_binding_digest": approval.command_binding_digest,
            "argv_redacted_preview": approval.argv_redacted_preview,
            "scopes": list(approval.scopes_json or []),
            "expires_at": approval.expires_at.isoformat(),
        }

        # Atomically validate binding and consume capability BEFORE the conditional DB write.
        # If the UPDATE affects 0 rows or commit fails, fail closed — do NOT restore capability.
        _consume_human_confirmation_atomic(confirmation, approval.id)
        clean_actor = approved_by.strip()

        result = self.db.execute(
            update(VerificationCommandApproval)
            .where(
                VerificationCommandApproval.id == approval_id,
                VerificationCommandApproval.approval_kind == APPROVAL_KIND,
                VerificationCommandApproval.status == VerificationApprovalStatus.PENDING.value,
                VerificationCommandApproval.expires_at > ts,
            )
            .values(
                status=VerificationApprovalStatus.APPROVED.value,
                approved_by=clean_actor,
                approved_at=ts,
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            self.db.rollback()
            self.db.expire_all()
            current = self.db.get(VerificationCommandApproval, approval_id)
            if current is None or current.approval_kind != APPROVAL_KIND:
                raise VerificationApprovalError("Verification command approval not found.")
            if current.status == VerificationApprovalStatus.REVOKED.value:
                raise VerificationApprovalError(
                    "Cannot grant approval in status 'REVOKED'.",
                    reason_code=REASON_APPROVAL_REVOKED,
                )
            if current.status == VerificationApprovalStatus.DENIED.value:
                raise VerificationApprovalError(
                    "Cannot grant approval in status 'DENIED'.",
                    reason_code=REASON_APPROVAL_DENIED,
                )
            if current.status == VerificationApprovalStatus.EXPIRED.value or (
                _as_utc(current.expires_at) <= ts
            ):
                if current.status == VerificationApprovalStatus.PENDING.value:
                    self._expire_if_eligible(current.id, ts, commit=True)
                raise VerificationApprovalError(
                    "Verification command approval has expired.",
                    reason_code=REASON_APPROVAL_EXPIRED,
                )
            raise VerificationApprovalError(
                f"Cannot grant approval in status '{current.status}'."
            )

        self._audit(
            actor_type=actor_type,
            actor_id=clean_actor,
            action="verification_approval_granted",
            resource_id=approval_id,
            result="approved",
            metadata=audit_metadata,
        )
        self.db.commit()
        self.db.expire_all()
        updated = self.db.get(VerificationCommandApproval, approval_id)
        assert updated is not None
        return updated

    def deny_approval(
        self,
        approval_id: str,
        *,
        denied_by: str,
        reason: str | None = None,
        now: datetime | None = None,
    ) -> VerificationCommandApproval:
        clean_actor = denied_by.strip() if isinstance(denied_by, str) else "user"
        safe_reason = self.redactor.redact_text(reason) if reason else None
        ts = _as_utc(now or datetime.now(UTC))

        result = self.db.execute(
            update(VerificationCommandApproval)
            .where(
                VerificationCommandApproval.id == approval_id,
                VerificationCommandApproval.approval_kind == APPROVAL_KIND,
                VerificationCommandApproval.status == VerificationApprovalStatus.PENDING.value,
            )
            .values(
                status=VerificationApprovalStatus.DENIED.value,
                revoked_by=clean_actor,
                revoked_at=ts,
                reason=safe_reason,
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            self.db.rollback()
            self.db.expire_all()
            current = self.db.get(VerificationCommandApproval, approval_id)
            if current is None or current.approval_kind != APPROVAL_KIND:
                raise VerificationApprovalError("Verification command approval not found.")
            raise VerificationApprovalError(
                f"Cannot deny approval in status '{current.status}'."
            )

        current = self.db.get(VerificationCommandApproval, approval_id)
        digest = current.command_binding_digest if current is not None else ""
        self._audit(
            actor_type="user",
            actor_id=clean_actor,
            action="verification_approval_denied",
            resource_id=approval_id,
            result="denied",
            metadata={
                "approval_id": approval_id,
                "command_binding_digest": digest,
                "reason": safe_reason or "",
            },
        )
        self.db.commit()
        self.db.expire_all()
        updated = self.db.get(VerificationCommandApproval, approval_id)
        assert updated is not None
        return updated

    def revoke_approval(
        self,
        approval_id: str,
        *,
        revoked_by: str,
        reason: str | None = None,
        now: datetime | None = None,
    ) -> VerificationCommandApproval:
        clean_actor = revoked_by.strip() if isinstance(revoked_by, str) else "user"
        safe_reason = self.redactor.redact_text(reason) if reason else None
        ts = _as_utc(now or datetime.now(UTC))

        result = self.db.execute(
            update(VerificationCommandApproval)
            .where(
                VerificationCommandApproval.id == approval_id,
                VerificationCommandApproval.approval_kind == APPROVAL_KIND,
                VerificationCommandApproval.status.in_(
                    [
                        VerificationApprovalStatus.PENDING.value,
                        VerificationApprovalStatus.APPROVED.value,
                    ]
                ),
            )
            .values(
                status=VerificationApprovalStatus.REVOKED.value,
                revoked_by=clean_actor,
                revoked_at=ts,
                reason=safe_reason,
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            self.db.rollback()
            self.db.expire_all()
            current = self.db.get(VerificationCommandApproval, approval_id)
            if current is None or current.approval_kind != APPROVAL_KIND:
                raise VerificationApprovalError("Verification command approval not found.")
            return current

        current = self.db.get(VerificationCommandApproval, approval_id)
        digest = current.command_binding_digest if current is not None else ""
        self._audit(
            actor_type="user",
            actor_id=clean_actor,
            action="verification_approval_revoked",
            resource_id=approval_id,
            result="revoked",
            metadata={
                "approval_id": approval_id,
                "command_binding_digest": digest,
                "reason": safe_reason or "",
            },
        )
        self.db.commit()
        self.db.expire_all()
        updated = self.db.get(VerificationCommandApproval, approval_id)
        assert updated is not None
        return updated

    def expire_stale(self, *, now: datetime | None = None) -> int:
        ts = _as_utc(now or datetime.now(UTC))
        candidates = (
            self.db.query(VerificationCommandApproval.id)
            .filter(
                VerificationCommandApproval.approval_kind == APPROVAL_KIND,
                VerificationCommandApproval.status.in_(
                    [
                        VerificationApprovalStatus.PENDING.value,
                        VerificationApprovalStatus.APPROVED.value,
                    ]
                ),
                VerificationCommandApproval.expires_at <= ts,
            )
            .all()
        )
        count = 0
        for (candidate_id,) in candidates:
            if self._expire_if_eligible(candidate_id, ts, commit=False):
                count += 1
        if count:
            self.db.commit()
            self.db.expire_all()
        return count

    def allows(
        self,
        working_dir: str | os.PathLike[str],
        scope: str,
        command: str,
        now: datetime | None = None,
    ) -> bool:
        """Whether a person allowed this command with this scope there. To say so, no proof."""
        ts = _as_utc(now or datetime.now(UTC))
        rows = self.db.query(VerificationCommandApproval).filter_by(
            canonical_working_dir=os.path.realpath(working_dir),
            status=VerificationApprovalStatus.APPROVED.value,
            argv_redacted_preview=command,
        )
        return any(scope in (r.scopes_json or []) and _as_utc(r.expires_at) > ts for r in rows)

    def validate_for_execution(
        self,
        binding: VerificationCommandBinding,
        *,
        approval_id: str | None = None,
        now: datetime | None = None,
    ) -> tuple[VerificationCommandApproval | None, str | None]:
        """Revalidate approval state and every binding field from fresh persisted DB state."""
        ts = _as_utc(now or datetime.now(UTC))
        try:
            if approval_id is not None:
                stmt = (
                    select(VerificationCommandApproval)
                    .where(VerificationCommandApproval.id == approval_id)
                    .execution_options(populate_existing=True)
                )
                record = self.db.execute(stmt).scalar_one_or_none()
                if record is None or record.approval_kind != APPROVAL_KIND:
                    return None, REASON_APPROVAL_REQUIRED
                if record.status == VerificationApprovalStatus.REVOKED.value:
                    return None, REASON_APPROVAL_REVOKED
                if record.status == VerificationApprovalStatus.DENIED.value:
                    return None, REASON_APPROVAL_DENIED
                if record.status == VerificationApprovalStatus.EXPIRED.value or (
                    _as_utc(record.expires_at) <= ts
                ):
                    if record.status != VerificationApprovalStatus.EXPIRED.value:
                        self._expire_if_eligible(record.id, ts, commit=True)
                    return None, REASON_APPROVAL_EXPIRED
                if record.status != VerificationApprovalStatus.APPROVED.value:
                    return None, REASON_APPROVAL_REQUIRED
                mismatch = _classify_binding_mismatch(record, binding)
                if record.command_binding_digest != binding.command_binding_digest or (
                    record.canonical_repo_root != binding.canonical_repo_root
                    or record.config_sha256 != binding.config_sha256
                    or record.executable_path != binding.executable_path
                    or record.canonical_working_dir != binding.canonical_working_dir
                    or sorted(set(record.scopes_json or [])) != sorted(set(binding.scopes))
                ):
                    return None, mismatch
                return record, None

            # Lookup by exact binding digest using fresh persisted state.
            exact_stmt = (
                select(VerificationCommandApproval)
                .where(
                    VerificationCommandApproval.approval_kind == APPROVAL_KIND,
                    VerificationCommandApproval.command_binding_digest
                    == binding.command_binding_digest,
                )
                .order_by(VerificationCommandApproval.created_at.desc())
                .execution_options(populate_existing=True)
            )
            exact_matches = list(self.db.execute(exact_stmt).scalars().all())
            for record in exact_matches:
                if record.status == VerificationApprovalStatus.REVOKED.value:
                    return None, REASON_APPROVAL_REVOKED
                if record.status == VerificationApprovalStatus.APPROVED.value:
                    if _as_utc(record.expires_at) <= ts:
                        self._expire_if_eligible(record.id, ts, commit=True)
                        return None, REASON_APPROVAL_EXPIRED
                    # Final field-by-field recheck (defense in depth).
                    if (
                        record.canonical_repo_root == binding.canonical_repo_root
                        and record.config_sha256 == binding.config_sha256
                        and record.executable_path == binding.executable_path
                        and record.canonical_working_dir == binding.canonical_working_dir
                        and sorted(set(record.scopes_json or [])) == sorted(set(binding.scopes))
                    ):
                        return record, None
                    return None, _classify_binding_mismatch(record, binding)
                if record.status == VerificationApprovalStatus.EXPIRED.value:
                    return None, REASON_APPROVAL_EXPIRED
                if record.status == VerificationApprovalStatus.DENIED.value:
                    return None, REASON_APPROVAL_DENIED

            # Check prior APPROVED record for specific invalidation reason code.
            prior_stmt = (
                select(VerificationCommandApproval)
                .where(
                    VerificationCommandApproval.approval_kind == APPROVAL_KIND,
                    VerificationCommandApproval.status == VerificationApprovalStatus.APPROVED.value,
                    VerificationCommandApproval.canonical_repo_root == binding.canonical_repo_root,
                )
                .order_by(VerificationCommandApproval.created_at.desc())
                .limit(1)
                .execution_options(populate_existing=True)
            )
            prior_approved = self.db.execute(prior_stmt).scalar_one_or_none()
            if prior_approved is not None:
                return None, _classify_binding_mismatch(prior_approved, binding)

            return None, REASON_APPROVAL_REQUIRED
        except (SQLAlchemyError, OSError):
            return None, REASON_APPROVAL_REQUIRED

    def record_execution_audit(
        self,
        approval: VerificationCommandApproval | None,
        *,
        binding: VerificationCommandBinding | None,
        status: str,
        exit_code: int | None = None,
        reason_code: str | None = None,
        proposal_id: str | None = None,
    ) -> None:
        """Record an audit log entry for every execution attempt (approved or blocked)."""
        resource_id = approval.id if approval is not None else (proposal_id or "verification")
        metadata: dict[str, object] = {
            "approval_id": approval.id if approval is not None else None,
            "approval_kind": APPROVAL_KIND,
            "proposal_id": proposal_id,
            "status": status,
            "exit_code": exit_code,
            "reason_code": reason_code,
        }
        if binding is not None:
            metadata["command_binding_digest"] = binding.command_binding_digest
            metadata["config_sha256"] = binding.config_sha256
            metadata["argv_redacted_preview"] = binding.argv_redacted_preview
            metadata["scopes"] = list(binding.scopes)
        self._audit(
            actor_type="system",
            actor_id=approval.approved_by if approval is not None else None,
            action="verification_command_executed",
            resource_id=resource_id,
            result=status.lower(),
            metadata=metadata,
        )
        self.db.commit()


def display_native_privilege_warning() -> None:
    """Write the exact native-privilege warning directly to checked sys.stdout."""
    sys.stdout.write(f"WARNING: {NATIVE_PRIVILEGE_WARNING}\n")
    sys.stdout.flush()


def _ask_about_program(approval: VerificationCommandApproval) -> bool:
    """Yes, no, or first a look at the script. Nothing but a clear yes starts it."""
    from app.orchestration.outcome import script_of
    from app.services.outcomes import changed_since_commit, shown_with
    from app.tui.menu import Choice, choose

    folder = Path(approval.canonical_working_dir)
    try:
        script = script_of(shlex.split(approval.argv_redacted_preview))
    except ValueError:
        script = None
    files = shown_with(folder, script) if script and _is_plain_file(folder, script) else []
    since = [str(item) for item in approval.scopes_json or [] if "changed-since-" in str(item)]
    if since:  # Tests run whatever was changed, so that is what has to be seen.
        files = changed_since_commit(folder, since[0].removeprefix("changed-since-"))
    choices = [Choice("no", "No"), Choice("yes", "Yes, run it")]
    if files:
        more = f" and {len(files) - 3} more" if len(files) > 3 else ""
        choices.append(Choice("show", f"Show {' and '.join(files[:3])}{more} first"))
    while True:
        answer = choose("May this program run?", choices)
        if answer != "show" or not files:
            return answer == "yes"
        for name in files:
            sys.stdout.write(f"\n{visible(name)}:\n")
            text = (folder / name).read_text(encoding="utf-8", errors="replace")
            for line in text.split("\n"):
                sys.stdout.write(f"  {visible(line)}\n")
        sys.stdout.flush()


def _is_plain_file(folder: Path, name: str) -> bool:
    path = folder
    for part in Path(name).parts:
        path = path / part
        if part == ".." or path.is_symlink():
            return False
    return not Path(name).is_absolute() and path.is_file()


def prompt_verification_approval(
    approval: VerificationCommandApproval,
) -> HumanApprovalConfirmation | None:
    """Interactive TTY confirmation prompt using checked real sys.stdin and sys.stdout.

    Accepts no caller-supplied input, output, or TTY override parameters. Displays the
    native-privilege warning and redacted approval details directly on ``sys.stdout``,
    flushes before reading, and reads the human response directly from ``sys.stdin``.
    """
    if not _has_interactive_terminal():
        return None

    try:
        if "program" in (approval.scopes_json or []) and has_sandbox():
            sys.stdout.write(
                "It runs in the sandbox of macOS: without network. It can read and write only in "
                "the separate copy, not in your other files.\n"
            )
        else:
            display_native_privilege_warning()
        ends = f"{_as_utc(approval.expires_at).astimezone():%d %b %Y %H:%M}"
        program = "program" in (approval.scopes_json or [])
        lines = (
            ("  Command:       " + approval.argv_redacted_preview, "  Valid until:   " + ends)
            if program
            else (
                "Verification Command Execution Approval Required",
                f"  Approval ID:   {approval.id}",
                f"  Repository:    {approval.canonical_repo_root}",
                f"  Working dir:   {approval.canonical_working_dir}",
                f"  Executable:    {approval.executable_path}",
                f"  Command:       {approval.argv_redacted_preview}",
                f"  Config SHA256: {approval.config_sha256}",
                f"  Scopes:        {', '.join(approval.scopes_json or [])}",
                f"  Expires at:    {ends}",
            )
        )
        for line in lines:
            # An argument could otherwise move the cursor and hide what will run.
            sys.stdout.write(f"{visible(line)}\n")
        sys.stdout.flush()
    except Exception:
        return None

    try:
        from app.tui.prompt import TerminalPromptDriver

        driver = TerminalPromptDriver()
        if driver.can_show_menu():
            # Drops keys that were typed before the question, and Ctrl+C means no at once.
            if program:
                granted = _ask_about_program(approval)
            else:
                granted = driver.confirm_ask("Approve this exact command for execution?")
            return _issue_human_confirmation(approval.id) if granted else None
        sys.stdout.write("Approve this exact command for execution? [y/N]: ")
        sys.stdout.flush()
        raw_answer = sys.stdin.readline()
    except (EOFError, KeyboardInterrupt, OSError, ValueError):
        return None
    except Exception:
        return None

    if not isinstance(raw_answer, str) or raw_answer == "":
        return None
    if raw_answer.strip().lower() not in {"y", "yes"}:
        return None
    return _issue_human_confirmation(approval.id)
