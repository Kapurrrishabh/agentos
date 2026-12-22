"""Provider-neutral session identity registry and honest continuation/reconstruction."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.models import AuditLog, ProviderTurn, Task, TaskCheckpoint
from app.database.models import Session as SessionRow
from app.memory.session_bootstrap import SessionBootstrapEngine
from app.providers.base import AgentProvider


class SessionContinuationRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agentos_session_id: str
    provider_session_id: str | None = None
    provider_turn_id: str | None = None
    parent_task_id: str | None = None
    child_task_ids: list[str] = Field(default_factory=list)
    workspace_id: str | None = None
    last_checkpoint: str | None = None
    continuation_mode: str = "initial"  # "native_resume" | "context_reconstructed" | "initial"
    bundle_checksum: str | None = None


class SessionService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(
        self,
        *,
        agent_id: str,
        provider_id: str,
        project_id: str,
        task_id: str | None = None,
        provider_session_id: str | None = None,
        workspace_id: str | None = None,
    ) -> SessionRow:
        session = SessionRow(
            agent_id=agent_id,
            provider_id=provider_id,
            provider_session_id=provider_session_id,
            project_id=project_id,
            task_id=task_id,
            workspace_id=workspace_id,
        )
        self.db.add(session)
        self.db.commit()
        self.db.refresh(session)
        return session

    def get(self, session_id: str) -> SessionRow | None:
        return self.db.get(SessionRow, session_id)

    def inspect_identity(self, session_id: str) -> SessionContinuationRecord:
        row = self.db.get(SessionRow, session_id)
        if row is None:
            raise ValueError(f"Session not found: {session_id}")
        latest_turn = (
            self.db.query(ProviderTurn)
            .filter(ProviderTurn.session_id == row.id)
            .order_by(ProviderTurn.started_at.desc())
            .first()
        )
        task = self.db.get(Task, row.task_id) if row.task_id else None
        child_ids = (
            [
                cid
                for (cid,) in self.db.query(Task.id)
                .filter(Task.parent_task_id == task.id)
                .order_by(Task.created_at.asc())
                .all()
            ]
            if task is not None
            else []
        )
        latest_cp = (
            self.db.query(TaskCheckpoint)
            .filter(TaskCheckpoint.task_id == task.id)
            .order_by(TaskCheckpoint.created_at.desc())
            .first()
            if task is not None
            else None
        )
        return SessionContinuationRecord(
            agentos_session_id=row.id,
            provider_session_id=row.provider_session_id,
            provider_turn_id=latest_turn.provider_turn_id if latest_turn else None,
            parent_task_id=task.parent_task_id if task else None,
            child_task_ids=child_ids,
            workspace_id=row.workspace_id or (task.workspace_id if task else None),
            last_checkpoint=latest_cp.checkpoint_type if latest_cp else None,
        )

    async def continue_session(
        self,
        session_id: str,
        *,
        backend: AgentProvider,
        cwd: str,
        config: dict[str, Any] | None = None,
        into: SessionRow | None = None,
    ) -> SessionContinuationRecord:
        """Resume natively if supported; otherwise start a fresh session and rebuild context.

        ``into`` is a session row the caller already created for the continued work. The record
        then describes that row, and its ID is the one the provider session is attached to.
        """
        row = self.db.get(SessionRow, session_id)
        if row is None:
            raise ValueError(f"Session not found: {session_id}")

        caps = await backend.get_capabilities()
        if row.provider_session_id and caps.supports_cold_resume:
            try:
                resumed = await backend.resume_session(row.provider_session_id)
                target = into or row
                if target is not row:
                    # One provider conversation belongs to one session row, so it moves over.
                    row.provider_session_id = None
                    self.db.add(
                        AuditLog(
                            actor_type="orchestrator",
                            actor_id="session_continuation",
                            action="session_resumed",
                            resource_type="session",
                            resource_id=target.id,
                            result="native_resume",
                            metadata_json={
                                "previous_session_id": row.id,
                                "provider_session_id": resumed.provider_session_id,
                            },
                        )
                    )
                    self.db.flush()
                target.provider_session_id = resumed.provider_session_id
                target.status = resumed.status
                self.db.add(target)
                self.db.commit()
                rec = self.inspect_identity(target.id)
                rec.continuation_mode = "native_resume"
                return rec
            except Exception:
                self.db.rollback()

        # Honest fallback: new provider session + SessionBootstrapEngine context reconstruction.
        bundle = SessionBootstrapEngine(self.db).build_bundle(
            project_id=row.project_id,
            task_id=row.task_id,
            session_id=row.id,
            persist_artifacts=False,
        )
        new_row = into or SessionRow(
            agent_id=row.agent_id,
            provider_id=row.provider_id,
            project_id=row.project_id,
            task_id=row.task_id,
            workspace_id=row.workspace_id,
            status="created",
        )
        self.db.add(new_row)
        self.db.flush()

        cfg = dict(config or {})
        cfg.setdefault("agentos_session_id", new_row.id)
        cfg.setdefault("cwd", cwd)
        created = await backend.create_session(cfg)
        new_row.provider_session_id = created.provider_session_id
        new_row.status = created.status
        self.db.add(new_row)

        if row.task_id:
            self.db.add(
                TaskCheckpoint(
                    task_id=row.task_id,
                    checkpoint_type="session_reconstructed",
                    payload_json={
                        "previous_session_id": row.id,
                        "new_session_id": new_row.id,
                        "previous_provider_session_id": row.provider_session_id,
                        "new_provider_session_id": created.provider_session_id,
                        "bundle_checksum": bundle.bundle_checksum,
                        "estimated_tokens": bundle.estimated_tokens,
                    },
                )
            )
        self.db.add(
            AuditLog(
                actor_type="orchestrator",
                actor_id="session_continuation",
                action="session_context_reconstructed",
                resource_type="session",
                resource_id=new_row.id,
                result="context_reconstructed",
                metadata_json={
                    "previous_session_id": row.id,
                    "bundle_checksum": bundle.bundle_checksum,
                    "reason": "native_cold_resume_unavailable_or_failed",
                },
            )
        )
        self.db.commit()
        self.db.refresh(new_row)

        rec = self.inspect_identity(new_row.id)
        rec.continuation_mode = "context_reconstructed"
        rec.bundle_checksum = bundle.bundle_checksum
        return rec
