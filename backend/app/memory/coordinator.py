"""Serialized MemoryCoordinator with proposal validation, hash conflicts, and SQLite outbox."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.events import MEMORY_MERGED, make_event
from app.database.models import (
    AuditLog,
    MemoryProposal,
    Project,
    Task,
    Workspace,
)
from app.memory.markdown_store import MarkdownMemoryStore, sha256_text
from app.paths import resolve_project_state_dir
from app.security.file_policy import (
    DEFAULT_ARTIFACT_PATTERNS,
    FileOperation,
    FilePolicyConfig,
    SafeFilePolicy,
)
from app.security.redaction import SecretRedactor
from app.workspaces.locks import WorkspaceLockManager

# Approved logical memory-directory boundary backed by external AppPaths project state.
APPROVED_MEMORY_PREFIX = ".agentos/memory/"
_MEMORY_WRITE_POLICY = FilePolicyConfig(allowed_write_patterns=("memory/**",))
_MEMORY_FILE_POLICY = SafeFilePolicy(
    artifact_patterns=tuple(p for p in DEFAULT_ARTIFACT_PATTERNS if not p.startswith(".agentos"))
)

SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgsk_[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bnvapi-[A-Za-z0-9_-]{16,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


class MemoryConflictError(RuntimeError):
    """Raised when a memory proposal's expected content hash no longer matches the target file."""


class MemorySecurityError(ValueError):
    """Raised when a memory proposal contains secret-like material or escapes project root."""


class MemoryUpdateProposalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    target_file: str
    proposed_content: str
    task_id: str | None = None
    session_id: str | None = None
    worker_run_id: str | None = None
    base_revision: int = 0
    expected_hash: str | None = None
    evidence: str = ""
    confidence: str = "OBSERVED"
    metadata: dict[str, object] = Field(default_factory=dict)


class MemoryCoordinator:
    """Central coordinator preventing concurrent overwrites and syncing SQLite -> graph/Markdown."""

    def __init__(
        self,
        db: Session,
        *,
        lock_manager: WorkspaceLockManager | None = None,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self.db = db
        self.lock_manager = lock_manager or WorkspaceLockManager(db)
        self.redactor = redactor or SecretRedactor()

    def _check_no_secrets(self, content: str) -> None:
        if self.redactor.contains_secret(content):
            raise MemorySecurityError("Memory proposal rejected: contains secret-like token.")
        for pattern in SECRET_PATTERNS:
            if pattern.search(content):
                raise MemorySecurityError("Memory proposal rejected: contains secret-like token.")

    def _validate_memory_target(self, project: Project, target_file: str) -> str:
        """Restrict memory writes strictly to external project state ``memory/`` directory."""
        if not isinstance(target_file, str) or not target_file or "\x00" in target_file:
            raise MemorySecurityError("Memory target must be a non-empty valid path.")
        raw = target_file.replace("\\", "/")
        if not raw.startswith(APPROVED_MEMORY_PREFIX):
            raise MemorySecurityError(
                f"Memory writes are restricted strictly to '{APPROVED_MEMORY_PREFIX}'."
            )
        mapped = raw[len(".agentos/") :]
        state_dir = resolve_project_state_dir(project.id, create=True)
        decision = _MEMORY_FILE_POLICY.evaluate(
            state_dir,
            mapped,
            FileOperation.WRITE,
            _MEMORY_WRITE_POLICY,
        )
        if not decision.allowed or not decision.relative_path:
            raise MemorySecurityError(
                f"Memory target rejected ({decision.reason_code}): {decision.reason}"
            )
        norm_mapped = decision.relative_path.replace("\\", "/")
        if not norm_mapped.startswith("memory/"):
            raise MemorySecurityError(
                f"Memory writes are restricted strictly to '{APPROVED_MEMORY_PREFIX}'."
            )
        # Disallow overwriting proposal metadata files under proposals/ directly.
        if norm_mapped.startswith("memory/proposals/"):
            raise MemorySecurityError("Cannot target internal memory proposal archive directory.")
        mem_root = (state_dir / "memory").resolve(strict=False)
        if decision.resolved_path is None or not Path(decision.resolved_path).is_relative_to(
            mem_root
        ):
            raise MemorySecurityError("Memory target resolves outside approved memory directory.")
        return f".agentos/{norm_mapped}"

    def _store(self, project: Project) -> MarkdownMemoryStore:
        store = MarkdownMemoryStore(project.root_path, project_id=project.id)
        store.initialize()
        return store

    def submit_proposal(self, data: MemoryUpdateProposalInput) -> MemoryProposal:
        project = self.db.get(Project, data.project_id)
        if project is None:
            raise ValueError(f"Project not found: {data.project_id}")
        self._check_no_secrets(data.proposed_content)
        self._check_no_secrets(data.evidence)

        store = self._store(project)
        safe_target = self._validate_memory_target(project, data.target_file)

        run_tag = data.worker_run_id or data.session_id or "manual"
        task_tag = data.task_id or "project"
        prop_rel = f".agentos/memory/proposals/{task_tag}/{run_tag}.md"
        prop_path = store.resolve_safe_path(prop_rel)
        safe_evidence = self.redactor.redact_text(data.evidence)
        store.atomic_write(
            prop_path,
            (
                f"<!-- target: {safe_target} | base_hash: {data.expected_hash or 'none'} "
                f"| evidence: {safe_evidence} -->\n\n{data.proposed_content}"
            ),
        )

        row = MemoryProposal(
            project_id=project.id,
            task_id=data.task_id,
            session_id=data.session_id,
            worker_run_id=data.worker_run_id,
            target_file=safe_target,
            proposal_file=prop_rel,
            base_revision=data.base_revision,
            expected_hash=data.expected_hash,
            proposed_content=data.proposed_content,
            evidence=safe_evidence,
            confidence=data.confidence,
            status="pending",
        )
        self.db.add(row)
        self.db.flush()
        self.db.add(
            AuditLog(
                actor_type="session" if data.session_id else "system",
                actor_id=data.session_id,
                action="memory_proposal_submitted",
                resource_type="memory_proposal",
                resource_id=row.id,
                result="pending",
                metadata_json=self.redactor.redact_mapping(
                    {"target_file": safe_target, "proposal_file": prop_rel}
                ),
            )
        )
        self.db.commit()
        self.db.refresh(row)
        return row

    def merge_proposal(self, proposal_id: str) -> MemoryProposal:
        row = self.db.get(MemoryProposal, proposal_id)
        project = self.db.get(Project, row.project_id) if row is not None else None
        if project is None:
            return self._merge_proposal(proposal_id)  # It names what is missing.
        with self._store(project).exclusive():
            self.db.refresh(row)
            return self._merge_proposal(proposal_id)

    def _merge_proposal(self, proposal_id: str) -> MemoryProposal:
        row = self.db.get(MemoryProposal, proposal_id)
        if row is None:
            raise ValueError(f"Memory proposal not found: {proposal_id}")
        if row.status == "merged":
            return row
        project = self.db.get(Project, row.project_id)
        if project is None:
            raise ValueError(f"Project not found: {row.project_id}")

        self._check_no_secrets(row.proposed_content)
        self._check_no_secrets(row.evidence)
        safe_target = self._validate_memory_target(project, row.target_file)
        store = self._store(project)

        # Acquire M5 WorkspaceLockManager lock when task+workspace context exists
        lock = None
        if row.task_id:
            task = self.db.get(Task, row.task_id)
            if task and task.workspace_id:
                ws = self.db.get(Workspace, task.workspace_id)
                if ws is not None:
                    lock = self.lock_manager.acquire(
                        project_id=project.id,
                        workspace_id=ws.id,
                        task_id=task.id,
                        resource_path=safe_target,
                        lock_type="write",
                    )

        try:
            current_content, current_hash = store.read_with_hash(safe_target)
            # The file is replaced before the record is saved. After a crash in between, the text
            # is there already, and adding it again would double it.
            applied = current_content.rstrip().endswith(row.proposed_content.strip())
            # Fail closed when replacing an existing file without an expected hash.
            if current_hash is not None and not applied:
                if row.expected_hash is None:
                    row.status = "conflict"
                    row.rejection_reason = (
                        "Missing expected_hash for existing memory target (fail closed)."
                    )
                    self.db.add(row)
                    self.db.commit()
                    raise MemoryConflictError(row.rejection_reason)
                if row.expected_hash != current_hash:
                    row.status = "conflict"
                    row.rejection_reason = (
                        f"Revision hash mismatch: expected {row.expected_hash[:12]}, "
                        f"found {current_hash[:12]}"
                    )
                    self.db.add(row)
                    self.db.commit()
                    raise MemoryConflictError(row.rejection_reason)

            target_path = store.resolve_safe_path(safe_target)
            new_content = (
                f"{current_content.rstrip()}\n\n{row.proposed_content.strip()}\n"
                if current_content.strip()
                else row.proposed_content.strip() + "\n"
            )
            if applied and current_hash is not None:
                new_hash = current_hash
            else:
                new_hash = store.atomic_write(target_path, new_content, archive_previous=True)
            row.status = "merged"
            row.resolved_at = datetime.now(UTC)
            self.db.add(row)
            self.db.add(
                make_event(
                    project.id,
                    MEMORY_MERGED,
                    "memory_proposal",
                    row.id,
                    f"memory:{row.id}",
                    target_file=safe_target,
                    content_hash=new_hash,
                    task_id=row.task_id,
                )
            )
            self.db.add(
                AuditLog(
                    actor_type="system",
                    action="memory_proposal_merged",
                    resource_type="memory_proposal",
                    resource_id=row.id,
                    result="merged",
                    metadata_json=self.redactor.redact_mapping(
                        {
                            "target_file": safe_target,
                            "new_hash": new_hash,
                            "proposal_hash": sha256_text(row.proposed_content),
                        }
                    ),
                )
            )
            self.db.commit()
            self.db.refresh(row)
            return row
        except Exception:
            self.db.rollback()
            raise
        finally:
            if lock is not None:
                self.lock_manager.release(lock.id, task_id=lock.task_id)
                self.db.commit()
