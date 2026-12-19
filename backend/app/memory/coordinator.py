"""Serialized MemoryCoordinator with proposal validation, hash conflicts, and SQLite outbox."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.models import (
    AuditLog,
    MemoryOutbox,
    MemoryProposal,
    Project,
    Task,
    Workspace,
)
from app.memory.graph_store import ProjectGraphStore
from app.memory.markdown_store import MarkdownMemoryStore, sha256_text
from app.workspaces.locks import WorkspaceLockManager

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
    ) -> None:
        self.db = db
        self.lock_manager = lock_manager or WorkspaceLockManager(db)

    def _check_no_secrets(self, content: str) -> None:
        for pattern in SECRET_PATTERNS:
            if pattern.search(content):
                raise MemorySecurityError("Memory proposal rejected: contains secret-like token.")

    def _store(self, project: Project) -> MarkdownMemoryStore:
        store = MarkdownMemoryStore(project.root_path)
        store.initialize()
        return store

    def submit_proposal(self, data: MemoryUpdateProposalInput) -> MemoryProposal:
        project = self.db.get(Project, data.project_id)
        if project is None:
            raise ValueError(f"Project not found: {data.project_id}")
        self._check_no_secrets(data.proposed_content)

        store = self._store(project)
        # Validate target path stays inside project root
        store.resolve_safe_path(data.target_file)

        run_tag = data.worker_run_id or data.session_id or "manual"
        task_tag = data.task_id or "project"
        prop_rel = f".agentos/memory/proposals/{task_tag}/{run_tag}.md"
        prop_path = store.resolve_safe_path(prop_rel)
        store.atomic_write(
            prop_path,
            (
                f"<!-- target: {data.target_file} | base_hash: {data.expected_hash or 'none'} "
                f"| evidence: {data.evidence} -->\n\n{data.proposed_content}"
            ),
        )

        row = MemoryProposal(
            project_id=project.id,
            task_id=data.task_id,
            session_id=data.session_id,
            worker_run_id=data.worker_run_id,
            target_file=data.target_file,
            proposal_file=prop_rel,
            base_revision=data.base_revision,
            expected_hash=data.expected_hash,
            proposed_content=data.proposed_content,
            evidence=data.evidence,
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
                metadata_json={"target_file": data.target_file, "proposal_file": prop_rel},
            )
        )
        self.db.commit()
        self.db.refresh(row)
        return row

    def merge_proposal(self, proposal_id: str) -> MemoryProposal:
        row = self.db.get(MemoryProposal, proposal_id)
        if row is None:
            raise ValueError(f"Memory proposal not found: {proposal_id}")
        if row.status == "merged":
            return row
        project = self.db.get(Project, row.project_id)
        if project is None:
            raise ValueError(f"Project not found: {row.project_id}")

        self._check_no_secrets(row.proposed_content)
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
                        resource_path=row.target_file,
                        lock_type="write",
                    )

        try:
            current_content, current_hash = store.read_with_hash(row.target_file)
            if row.expected_hash is not None and current_hash is not None:
                if row.expected_hash != current_hash:
                    row.status = "conflict"
                    row.rejection_reason = (
                        f"Revision hash mismatch: expected {row.expected_hash[:12]}, "
                        f"found {current_hash[:12]}"
                    )
                    self.db.add(row)
                    self.db.commit()
                    raise MemoryConflictError(row.rejection_reason)

            target_path = store.resolve_safe_path(row.target_file)
            new_content = (
                f"{current_content.rstrip()}\n\n{row.proposed_content.strip()}\n"
                if current_content.strip()
                else row.proposed_content.strip() + "\n"
            )
            new_hash = store.atomic_write(target_path, new_content, archive_previous=True)
            row.status = "merged"
            row.resolved_at = datetime.now(UTC)
            self.db.add(row)
            self.enqueue_outbox(
                project_id=project.id,
                event_type="memory_merged",
                source_record_type="memory_proposal",
                source_record_id=row.id,
                target_projection="graph",
                payload={
                    "target_file": row.target_file,
                    "content_hash": new_hash,
                    "task_id": row.task_id,
                    "evidence": row.evidence,
                },
            )
            self.db.add(
                AuditLog(
                    actor_type="system",
                    action="memory_proposal_merged",
                    resource_type="memory_proposal",
                    resource_id=row.id,
                    result="merged",
                    metadata_json={
                        "target_file": row.target_file,
                        "new_hash": new_hash,
                        "proposal_hash": sha256_text(row.proposed_content),
                    },
                )
            )
            self.db.commit()
            self.db.refresh(row)
            return row
        finally:
            if lock is not None:
                self.lock_manager.release(lock.id, task_id=lock.task_id)

    def enqueue_outbox(
        self,
        *,
        project_id: str,
        event_type: str,
        source_record_type: str,
        source_record_id: str,
        target_projection: str = "both",
        payload: dict[str, object] | None = None,
    ) -> MemoryOutbox:
        event = MemoryOutbox(
            project_id=project_id,
            event_type=event_type,
            source_record_type=source_record_type,
            source_record_id=source_record_id,
            target_projection=target_projection,
            payload_json=dict(payload or {}),
            projection_state="pending",
        )
        self.db.add(event)
        self.db.commit()
        self.db.refresh(event)
        return event

    def process_outbox(
        self,
        project_id: str,
        *,
        graph_store: ProjectGraphStore | None = None,
        max_retries: int = 3,
    ) -> dict[str, int]:
        project = self.db.get(Project, project_id)
        if project is None:
            raise ValueError(f"Project not found: {project_id}")
        pending = (
            self.db.query(MemoryOutbox)
            .filter(
                MemoryOutbox.project_id == project.id,
                MemoryOutbox.projection_state == "pending",
            )
            .order_by(MemoryOutbox.created_at.asc())
            .all()
        )
        processed = 0
        failed = 0
        for event in pending:
            try:
                if event.target_projection in {"graph", "both"} and graph_store is not None:
                    payload = dict(event.payload_json or {})
                    target_file = str(payload.get("target_file") or "")
                    if target_file:
                        dec_id = f"decision:{event.source_record_id}"
                        graph_store.upsert_node(
                            node_id=dec_id,
                            project_id=project.id,
                            node_type="Decision",
                            name=event.event_type,
                            path=target_file,
                            content_hash=str(payload.get("content_hash") or ""),
                            metadata=payload,
                        )
                        task_id = payload.get("task_id")
                        if isinstance(task_id, str) and task_id:
                            graph_store.upsert_node(
                                node_id=f"task:{task_id}",
                                project_id=project.id,
                                node_type="Task",
                                name=task_id,
                            )
                            graph_store.upsert_edge(
                                src_id=f"task:{task_id}",
                                dst_id=dec_id,
                                rel_type="DECIDED_BY",
                                evidence=str(payload.get("evidence") or event.source_record_id),
                                source="memory_outbox",
                            )
                event.projection_state = "completed"
                event.processed_at = datetime.now(UTC)
                event.last_error = None
                processed += 1
            except Exception as exc:
                event.retry_count += 1
                event.last_error = str(exc)
                if event.retry_count >= max_retries:
                    event.projection_state = "failed"
                failed += 1
            self.db.add(event)
        self.db.commit()
        return {"processed": processed, "failed": failed}
