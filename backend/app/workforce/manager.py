"""First-class WorkforceManager backed by real SQLite tasks, sessions, workspaces, and messages."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.liveness import is_owner_alive
from app.core.task_state import transition_task
from app.database.models import (
    Agent,
    Artifact,
    AuditLog,
    Message,
    Project,
    Provider,
    Task,
    TaskCheckpoint,
    TaskDependency,
    TaskStatus,
    WorkerRun,
    Workspace,
)
from app.database.models import Session as SessionRow
from app.delegation.quality import QualityCheckResult, WorkerOutputValidator
from app.paths import resolve_project_state_dir
from app.services.message_service import MessageService
from app.workforce.permissions import PermissionGuard, PermissionMode
from app.workspaces.ownership import FileOwnershipManager


def _utc_now() -> datetime:
    return datetime.now(UTC)


class WorkforceRole(StrEnum):
    SENIOR_ARCHITECT = "senior_architect"
    BACKEND_DEVELOPER = "backend_developer"
    FRONTEND_DEVELOPER = "frontend_developer"
    DATABASE_ENGINEER = "database_engineer"
    DEVOPS_ENGINEER = "devops_engineer"
    TEST_ENGINEER = "test_engineer"
    SECURITY_REVIEWER = "security_reviewer"
    CODE_REVIEWER = "code_reviewer"
    RESEARCH_ANALYST = "research_analyst"
    DOCUMENTATION_WRITER = "documentation_writer"
    CODE_ANALYSIS_WORKER = "code_analysis_worker"
    GENERAL_INFERENCE_WORKER = "general_inference_worker"
    # Makes any other result than program code: a text, a table, a video.
    MAKER = "maker"


ROLE_TIER: dict[WorkforceRole, str] = {
    WorkforceRole.SENIOR_ARCHITECT: "senior_coding_agent",
    WorkforceRole.BACKEND_DEVELOPER: "senior_coding_agent",
    WorkforceRole.FRONTEND_DEVELOPER: "senior_coding_agent",
    WorkforceRole.DATABASE_ENGINEER: "senior_coding_agent",
    WorkforceRole.DEVOPS_ENGINEER: "senior_coding_agent",
    WorkforceRole.SECURITY_REVIEWER: "senior_coding_agent",
    WorkforceRole.CODE_REVIEWER: "senior_coding_agent",
    WorkforceRole.MAKER: "senior_coding_agent",
    WorkforceRole.TEST_ENGINEER: "inference_worker",
    WorkforceRole.RESEARCH_ANALYST: "inference_worker",
    WorkforceRole.DOCUMENTATION_WRITER: "inference_worker",
    WorkforceRole.CODE_ANALYSIS_WORKER: "inference_worker",
    WorkforceRole.GENERAL_INFERENCE_WORKER: "inference_worker",
}


def _advance_task(task: Task, target: TaskStatus) -> None:
    if task.status == target.value:
        return
    if target == TaskStatus.CANCELLED:
        transition_task(task.status, TaskStatus.CANCELLED)
        task.status = TaskStatus.CANCELLED.value
        return
    if target == TaskStatus.PAUSED and task.status == TaskStatus.RUNNING.value:
        transition_task(task.status, TaskStatus.PAUSED)
        task.status = TaskStatus.PAUSED.value
        return
    transition_task(task.status, target)
    task.status = target.value


class WorkerRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    worker_id: str
    role: WorkforceRole
    tier: str
    provider_type: str
    model_id: str | None = None
    project_id: str
    parent_task_id: str | None = None
    task_id: str | None = None
    session_id: str | None = None
    workspace_id: str | None = None
    branch: str | None = None
    write_paths: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    status: str = "idle"
    started_at: datetime | None = None
    completed_at: datetime | None = None
    usage: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[str] = Field(default_factory=list)
    history: list[str] = Field(default_factory=list)


class WorkforceManager:
    """Supervises specialised workers backed by real persisted AgentOS database records."""

    def __init__(
        self,
        db: Session,
        *,
        permission_guard: PermissionGuard | None = None,
        message_service: MessageService | None = None,
        validator: WorkerOutputValidator | None = None,
    ) -> None:
        self.db = db
        self.permission_guard = permission_guard or PermissionGuard(PermissionMode.ASK)
        self.messages = message_service or MessageService(db)
        self.validator = validator or WorkerOutputValidator()
        self.ownership = FileOwnershipManager(db)
        self._workers: dict[str, WorkerRecord] = {}

    def _ensure_agent(self, role: WorkforceRole, provider_type: str) -> Agent:
        agent = (
            self.db.query(Agent)
            .filter(Agent.logical_role == role.value)
            .first()
        )
        if agent is None:
            agent = Agent(
                logical_role=role.value,
                display_name=role.value.replace("_", " ").title(),
                provider_preference=provider_type,
                capability_profile=ROLE_TIER[role],
                enabled=True,
            )
            self.db.add(agent)
            self.db.commit()
            self.db.refresh(agent)
        return agent

    def _ensure_provider(self, provider_type: str) -> Provider:
        prov = (
            self.db.query(Provider)
            .filter(Provider.provider_type == provider_type)
            .first()
        )
        if prov is None:
            prov = Provider(
                provider_type=provider_type,
                display_name=provider_type.replace("_", " ").title(),
                health_status="UNKNOWN",
                authentication_status="UNKNOWN",
                enabled=True,
            )
            self.db.add(prov)
            self.db.commit()
            self.db.refresh(prov)
        return prov

    def _audit(self, action: str, worker_id: str, metadata: dict[str, object]) -> None:
        self.db.add(
            AuditLog(
                actor_type="orchestrator",
                actor_id="workforce_manager",
                action=action,
                resource_type="worker",
                resource_id=worker_id,
                result="ok",
                metadata_json=metadata,
            )
        )

    def create_worker(
        self,
        *,
        project_id: str,
        role: WorkforceRole,
        provider_type: str,
        model_id: str | None = None,
        task_id: str | None = None,
        parent_task_id: str | None = None,
        workspace_id: str | None = None,
        branch: str | None = None,
        write_paths: list[str] | None = None,
    ) -> WorkerRecord:
        agent = self._ensure_agent(role, provider_type)
        provider = self._ensure_provider(provider_type)
        session_row = SessionRow(
            agent_id=agent.id,
            provider_id=provider.id,
            project_id=project_id,
            task_id=task_id,
            workspace_id=workspace_id,
            status="created",
        )
        self.db.add(session_row)
        self.db.flush()

        tier = ROLE_TIER[role]
        perms = (
            ["read", "propose_patch", "research"]
            if tier == "inference_worker"
            else ["read", "scoped_write", "review"]
        )
        worker_id = f"W-{uuid.uuid4().hex[:8]}"
        record = WorkerRecord(
            worker_id=worker_id,
            role=role,
            tier=tier,
            provider_type=provider_type,
            model_id=model_id,
            project_id=project_id,
            parent_task_id=parent_task_id,
            task_id=task_id,
            session_id=session_row.id,
            workspace_id=workspace_id,
            branch=branch,
            write_paths=list(write_paths or []),
            permissions=perms,
            status="created",
            started_at=_utc_now(),
            history=[
                f"created role={role.value} provider={provider_type} model={model_id or 'auto'}"
            ],
        )
        self._workers[worker_id] = record
        provider_category = (
            "coding_agent"
            if provider_type.lower() in {"antigravity", "codex", "copilot", "claude"}
            else "inference"
        )
        self._audit(
            "worker_created",
            worker_id,
            {
                "worker_id": worker_id,
                "role": role.value,
                "provider_type": provider_type,
                "provider_category": provider_category,
                "task_id": task_id,
                "session_id": session_row.id,
            },
        )
        self.db.commit()
        return record

    def _detect_path_overlap(self, paths_a: list[str], paths_b: list[str]) -> bool:
        for a in paths_a:
            na = a.strip("/").lower()
            for b in paths_b:
                nb = b.strip("/").lower()
                if na == nb or na.startswith(nb + "/") or nb.startswith(na + "/"):
                    return True
        return False

    def sequence_overlapping_tasks(
        self,
        task_write_paths: dict[str, list[str]],
    ) -> list[tuple[str, str]]:
        """Sequence tasks with overlapping write paths by adding real TaskDependency edges."""
        ordered_ids = list(task_write_paths.keys())
        added_edges: list[tuple[str, str]] = []
        for idx, tid_a in enumerate(ordered_ids):
            for tid_b in ordered_ids[idx + 1 :]:
                if self._detect_path_overlap(task_write_paths[tid_a], task_write_paths[tid_b]):
                    exists = (
                        self.db.query(TaskDependency)
                        .filter(
                            TaskDependency.task_id == tid_b,
                            TaskDependency.depends_on_task_id == tid_a,
                        )
                        .first()
                    )
                    if exists is None:
                        self.db.add(
                            TaskDependency(
                                task_id=tid_b,
                                depends_on_task_id=tid_a,
                                dependency_type="file_ownership_sequence",
                            )
                        )
                        added_edges.append((tid_a, tid_b))
        if added_edges:
            self.db.commit()
        return added_edges

    def assign_task(
        self,
        worker_id: str,
        task_id: str,
        *,
        workspace_id: str | None = None,
        branch: str | None = None,
        write_paths: list[str] | None = None,
    ) -> WorkerRecord:
        record = self.inspect_worker(worker_id)
        task = self.db.get(Task, task_id)
        if task is None:
            raise ValueError(f"Task not found: {task_id}")

        # Refuse overlapping concurrent write scopes with another active worker.
        effective_paths = list(write_paths or record.write_paths)
        if effective_paths:
            for other in self._workers.values():
                if (
                    other.worker_id != worker_id
                    and other.status in {"assigned", "running"}
                    and other.project_id == record.project_id
                    and self._detect_path_overlap(effective_paths, other.write_paths)
                ):
                    raise RuntimeError(
                        f"Overlapping write path conflict between {worker_id} and "
                        f"{other.worker_id}; sequence tasks before assigning."
                    )

        record.task_id = task_id
        record.parent_task_id = task.parent_task_id
        record.workspace_id = workspace_id or record.workspace_id
        record.branch = branch or record.branch
        record.write_paths = effective_paths
        record.status = "assigned"
        record.history.append(f"assigned task={task_id}")

        if record.session_id:
            srow = self.db.get(SessionRow, record.session_id)
            if srow is not None:
                srow.task_id = task_id
                srow.workspace_id = record.workspace_id
                srow.status = "active"
        self._audit("worker_assigned", worker_id, {"task_id": task_id})
        self.db.commit()
        return record

    def reassign_worker(
        self,
        worker_id: str,
        *,
        new_provider_type: str,
        new_model_id: str | None = None,
    ) -> WorkerRecord:
        record = self.inspect_worker(worker_id)
        old_prov = record.provider_type
        record.provider_type = new_provider_type
        record.model_id = new_model_id
        record.history.append(
            f"reassigned provider={old_prov}->{new_provider_type} model={new_model_id or 'auto'}"
        )
        self._audit(
            "worker_reassigned",
            worker_id,
            {"from": old_prov, "to": new_provider_type, "model_id": new_model_id},
        )
        self.db.commit()
        return record

    def inspect_worker(self, worker_id: str) -> WorkerRecord:
        if worker_id in self._workers:
            return self._workers[worker_id]
        raise KeyError(f"Worker not found: {worker_id}")

    def rehydrate_from_db(self, project_id: str) -> list[WorkerRecord]:
        """Restore worker records from persisted SQLite sessions after process restart."""
        sessions = (
            self.db.query(SessionRow)
            .filter(SessionRow.project_id == project_id)
            .order_by(SessionRow.created_at.asc())
            .all()
        )
        restored: list[WorkerRecord] = []
        known_session_ids = {w.session_id for w in self._workers.values()}
        for srow in sessions:
            if srow.id in known_session_ids:
                continue
            agent = self.db.get(Agent, srow.agent_id)
            provider = self.db.get(Provider, srow.provider_id)
            workspace = (
                self.db.get(Workspace, srow.workspace_id) if srow.workspace_id else None
            )
            task = self.db.get(Task, srow.task_id) if srow.task_id else None
            role_val = agent.logical_role if agent else WorkforceRole.GENERAL_INFERENCE_WORKER.value
            try:
                role = WorkforceRole(role_val)
            except ValueError:
                role = WorkforceRole.GENERAL_INFERENCE_WORKER
            artifacts = (
                [
                    a.id
                    for a in self.db.query(Artifact)
                    .filter(Artifact.session_id == srow.id)
                    .all()
                ]
            )
            # Recover exact persisted worker_id and provider_category from audit history.
            created_audits = (
                self.db.query(AuditLog)
                .filter(AuditLog.action == "worker_created")
                .order_by(AuditLog.created_at.desc())
                .all()
            )
            persisted_wid: str | None = None
            persisted_cat: str | None = None
            for audit in created_audits:
                meta = audit.metadata_json if isinstance(audit.metadata_json, dict) else {}
                if meta.get("session_id") == srow.id:
                    persisted_wid = str(meta.get("worker_id") or audit.resource_id)
                    raw_cat = meta.get("provider_category")
                    if isinstance(raw_cat, str) and raw_cat:
                        persisted_cat = raw_cat
                    break
            wid = persisted_wid or f"W-{srow.id[:8]}"
            ptype = provider.provider_type if provider else "unknown"
            inferred_cat = (
                "coding_agent"
                if ptype.lower() in {"antigravity", "codex", "copilot", "claude"}
                else "inference"
            )
            provider_category = persisted_cat or inferred_cat
            rec = WorkerRecord(
                worker_id=wid,
                role=role,
                tier=ROLE_TIER[role],
                provider_type=ptype,
                project_id=project_id,
                parent_task_id=task.parent_task_id if task else None,
                task_id=srow.task_id,
                session_id=srow.id,
                workspace_id=srow.workspace_id,
                branch=workspace.branch_name if workspace else None,
                status=srow.status,
                started_at=srow.created_at,
                completed_at=srow.closed_at,
                artifacts=artifacts,
                history=[
                    f"rehydrated session={srow.id} status={srow.status} "
                    f"category={provider_category}"
                ],
            )
            self._workers[wid] = rec
            restored.append(rec)
        return restored

    def get_provider_category(self, worker_id: str) -> str:
        """Return persisted provider category (``coding_agent`` vs ``inference``)."""
        record = self.inspect_worker(worker_id)
        for entry in reversed(record.history):
            if "category=" in entry:
                return entry.split("category=", 1)[1].split()[0]
        return (
            "coding_agent"
            if record.provider_type.lower() in {"antigravity", "codex", "copilot", "claude"}
            else "inference"
        )

    def recover_orphaned_running_tasks(
        self, project_id: str | None = None
    ) -> list[Task]:
        """Mark orphaned ``RUNNING`` / ``STARTING`` tasks ``INTERRUPTED`` after restart."""
        query = self.db.query(Task).filter(
            Task.status.in_([TaskStatus.RUNNING.value, TaskStatus.STARTING.value])
        )
        if project_id is not None:
            query = query.filter(Task.project_id == project_id)
        orphans = [task for task in query.all() if not self._has_live_owner(task)]
        for task in orphans:
            prev = task.status
            transition_task(prev, TaskStatus.INTERRUPTED)
            task.status = TaskStatus.INTERRUPTED.value
            task.error_message = f"Orphaned in {prev} state on process restart"
            self.db.add(task)
            self.db.add(
                TaskCheckpoint(
                    task_id=task.id,
                    checkpoint_type="interrupted_on_restart",
                    payload_json={"previous_status": prev},
                )
            )
            for session in (
                self.db.query(SessionRow)
                .filter(
                    SessionRow.task_id == task.id,
                    SessionRow.status.in_(("created", "running", "active")),
                )
                .all()
            ):
                session.status = "interrupted"
                session.closed_at = _utc_now()
        if orphans:
            self.db.commit()
        return orphans

    def _has_live_owner(self, task: Task) -> bool:
        """Another AgentOS window may be running this task right now; leave that one alone."""
        started = (
            self.db.query(TaskCheckpoint)
            .filter(
                TaskCheckpoint.task_id == task.id,
                TaskCheckpoint.checkpoint_type.in_(("started", "coding_run_started")),
            )
            .order_by(TaskCheckpoint.created_at.desc())
            .first()
        )
        return started is not None and is_owner_alive((started.payload_json or {}).get("owner"))

    def list_workers(self, *, project_id: str | None = None) -> list[WorkerRecord]:
        items = list(self._workers.values())
        if project_id is not None:
            items = [w for w in items if w.project_id == project_id]
        return sorted(items, key=lambda w: w.worker_id)

    def pause_worker(self, worker_id: str) -> WorkerRecord:
        record = self.inspect_worker(worker_id)
        record.status = "paused"
        record.history.append("paused")
        if record.task_id:
            task = self.db.get(Task, record.task_id)
            if task and task.status == TaskStatus.RUNNING.value:
                _advance_task(task, TaskStatus.PAUSED)
        self._audit("worker_paused", worker_id, {})
        self.db.commit()
        return record

    def resume_worker(self, worker_id: str) -> WorkerRecord:
        record = self.inspect_worker(worker_id)
        record.status = "running" if record.task_id else "idle"
        record.history.append("resumed")
        if record.task_id:
            task = self.db.get(Task, record.task_id)
            if task and task.status == TaskStatus.PAUSED.value:
                _advance_task(task, TaskStatus.READY)
        self._audit("worker_resumed", worker_id, {})
        self.db.commit()
        return record

    def cancel_worker(self, worker_id: str, *, reason: str = "Cancelled by user") -> WorkerRecord:
        record = self.inspect_worker(worker_id)
        record.status = "cancelled"
        record.completed_at = _utc_now()
        record.history.append(f"cancelled: {reason}")
        if record.task_id:
            task = self.db.get(Task, record.task_id)
            if task and task.status not in {
                TaskStatus.COMPLETED.value,
                TaskStatus.CANCELLED.value,
                TaskStatus.FAILED.value,
            }:
                _advance_task(task, TaskStatus.CANCELLED)
        self._audit("worker_cancelled", worker_id, {"reason": reason})
        self.db.commit()
        return record

    def terminate_worker(self, worker_id: str) -> WorkerRecord:
        record = self.cancel_worker(worker_id, reason="Terminated by WorkforceManager")
        record.status = "terminated"
        if record.session_id:
            srow = self.db.get(SessionRow, record.session_id)
            if srow is not None:
                srow.status = "closed"
        self.db.commit()
        return record

    def validate_and_accept_result(
        self,
        worker_id: str,
        output_text: str,
        *,
        acceptance_criteria: list[str] | None = None,
        required_terms: list[str] | None = None,
        usage: dict[str, Any] | None = None,
    ) -> QualityCheckResult:
        record = self.inspect_worker(worker_id)
        check = self.validator.validate(
            output_text,
            acceptance_criteria=acceptance_criteria or [],
            required_terms=required_terms or [],
        )
        if usage:
            record.usage.update(usage)
        if check.passed:
            record.status = "completed"
            record.completed_at = _utc_now()
            record.history.append("result_accepted")
            if record.task_id:
                import hashlib

                # Worker output is AgentOS state. Written into the repository, it would make the
                # tree dirty and block the very merge it belongs to.
                art_dir = resolve_project_state_dir(record.project_id, create=True) / "artifacts"
                art_dir.mkdir(mode=0o700, exist_ok=True)
                art_path = art_dir / f"{worker_id}.txt"
                fd = os.open(art_path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    stream.write(output_text[:16000])
                checksum = hashlib.sha256(output_text[:16000].encode("utf-8")).hexdigest()
                art = Artifact(
                    project_id=record.project_id,
                    task_id=record.task_id,
                    session_id=record.session_id,
                    artifact_type="worker_result",
                    file_path=str(art_path),
                    checksum=checksum,
                    metadata_json={
                        "worker_id": worker_id,
                        "requires_escalation": check.requires_escalation,
                    },
                )
                self.db.add(art)
                self.db.flush()
                record.artifacts.append(art.id)
        else:
            record.status = "failed"
            record.history.append(f"quality_rejected: {'; '.join(check.issues)}")
        self._audit(
            "worker_result_checked",
            worker_id,
            {"passed": check.passed, "requires_escalation": check.requires_escalation},
        )
        self.db.commit()
        return check

    def send_message(
        self,
        *,
        from_worker_id: str,
        to_worker_id: str,
        message_type: str,
        payload: dict[str, object],
        task_id: str | None = None,
    ) -> Message:
        sender = self.inspect_worker(from_worker_id)
        recipient = self.inspect_worker(to_worker_id)
        assert sender.session_id and recipient.session_id
        msg = self.messages.send(
            project_id=sender.project_id,
            task_id=task_id or sender.task_id,
            from_session_id=sender.session_id,
            to_session_id=recipient.session_id,
            message_type=message_type,
            payload={
                "from_worker": from_worker_id,
                "to_worker": to_worker_id,
                "parent_task_id": sender.parent_task_id,
                **payload,
            },
        )
        return msg

    def list_messages(self, project_id: str) -> list[Message]:
        return (
            self.db.query(Message)
            .filter(Message.project_id == project_id)
            .order_by(Message.created_at.desc())
            .all()
        )

    def collect_results(self, project_id: str) -> dict[str, list[dict[str, object]]]:
        """Collect persisted worker runs and artifacts (honest DB view, never fabricated)."""
        runs = (
            self.db.query(WorkerRun)
            .join(Task, WorkerRun.task_id == Task.id)
            .filter(Task.project_id == project_id)
            .all()
        )
        artifacts = (
            self.db.query(Artifact)
            .filter(Artifact.project_id == project_id)
            .all()
        )
        workspaces = (
            self.db.query(Workspace)
            .filter(Workspace.project_id == project_id)
            .all()
        )
        project = self.db.get(Project, project_id)
        return {
            "project": [{"id": project.id, "name": project.name}] if project else [],
            "workers": [
                w.model_dump(mode="json") for w in self.list_workers(project_id=project_id)
            ],
            "worker_runs": [
                {
                    "id": r.id,
                    "task_id": r.task_id,
                    "provider_type": r.provider_type,
                    "model_id": r.model_id,
                    "status": r.execution_status,
                    "total_tokens": r.total_tokens,
                }
                for r in runs
            ],
            "artifacts": [
                {
                    "id": a.id,
                    "task_id": a.task_id,
                    "file_path": a.file_path,
                    "type": a.artifact_type,
                }
                for a in artifacts
            ],
            "workspaces": [
                {
                    "id": ws.id,
                    "task_id": ws.task_id,
                    "branch": ws.branch_name,
                    "path": ws.worktree_path,
                }
                for ws in workspaces
            ],
        }
