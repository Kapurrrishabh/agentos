"""Hierarchical parent-child delegation connecting senior agents to inference workers."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.task_state import transition_task
from app.database.models import (
    Artifact,
    AuditLog,
    Project,
    Task,
    TaskCheckpoint,
    TaskStatus,
    WorkerRun,
)
from app.database.models import Session as SessionRow
from app.delegation.quality import QualityCheckResult, WorkerOutputValidator
from app.inference.context_manager import ContextManager
from app.inference.schemas.capability import BudgetPolicy, PrivacyPolicy, RoutingMode
from app.inference.schemas.request import ChatMessage, RoutingRequirement
from app.inference.worker_pool import InferenceWorkerPool
from app.memory.graph_store import ProjectGraphStore
from app.memory.session_bootstrap import SessionBootstrapEngine
from app.services.message_service import MessageService


class DelegationError(RuntimeError):
    """Base error for delegation validation and lifecycle failures."""


class DelegationLimitError(DelegationError):
    """Raised when max depth, max child count, duplicate, or cycle guards trigger."""


class DelegationIdentityError(PermissionError):
    """Raised when a caller attempts to forge another session's or project's identity."""


class DelegationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_task_id: str
    title: str
    description: str
    task_type: str = "test_generation"
    complexity: str = "low"
    required_capabilities: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    relevant_files: list[str] = Field(default_factory=list)
    max_output_tokens: int = Field(default=512, ge=16, le=8192)
    privacy: PrivacyPolicy = PrivacyPolicy.LOCAL_PREFERRED
    budget_policy: BudgetPolicy = BudgetPolicy.FREE_FIRST
    routing_mode: RoutingMode | None = None
    caller_session_id: str | None = None
    required_for_parent: bool = True
    supplied_context: str | None = None
    expected_output_schema: dict[str, object] | None = None
    required_terms: list[str] = Field(default_factory=list)
    max_input_tokens: int = Field(default=1500, ge=256, le=8192)
    max_quality_retries: int = Field(default=1, ge=0, le=2)


TERMINAL_CHILD_STATES = frozenset(
    {
        TaskStatus.COMPLETED.value,
        TaskStatus.CANCELLED.value,
    }
)


class DelegationService:
    def __init__(
        self,
        db: Session,
        *,
        worker_pool: InferenceWorkerPool | None = None,
        context_manager: ContextManager | None = None,
        message_service: MessageService | None = None,
        bootstrap_engine: SessionBootstrapEngine | None = None,
        validator: WorkerOutputValidator | None = None,
        max_depth: int = 3,
        max_children_per_task: int = 8,
    ) -> None:
        self.db = db
        self.worker_pool = worker_pool
        self.context_manager = context_manager or ContextManager()
        self.message_service = message_service or MessageService(db)
        self.bootstrap_engine = bootstrap_engine or SessionBootstrapEngine(
            db, context_manager=self.context_manager
        )
        self.validator = validator or WorkerOutputValidator()
        self.max_depth = max(1, max_depth)
        self.max_children_per_task = max(1, max_children_per_task)

    def _signature(self, parent_task_id: str, title: str, task_type: str) -> str:
        raw = f"{parent_task_id}:{title.strip().lower()}:{task_type.strip().lower()}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    def _depth(self, task: Task) -> int:
        seen: set[str] = set()
        depth = 0
        current: Task | None = task
        while current is not None and current.parent_task_id is not None:
            if current.id in seen:
                raise DelegationLimitError("Circular parent-child delegation detected")
            seen.add(current.id)
            depth += 1
            if depth > self.max_depth + 2:
                raise DelegationLimitError("Excessive delegation depth detected")
            current = self.db.get(Task, current.parent_task_id)
        return depth

    def _validate_caller(self, parent: Task, caller_session_id: str | None) -> SessionRow | None:
        if caller_session_id is None:
            return None
        session = self.db.get(SessionRow, caller_session_id)
        if session is None:
            raise DelegationIdentityError(f"Caller session not found: {caller_session_id}")
        if session.project_id != parent.project_id:
            raise DelegationIdentityError("Caller session belongs to a different project")
        if session.task_id is not None and session.task_id != parent.id:
            raise DelegationIdentityError(
                f"Caller session {caller_session_id} cannot delegate under task {parent.id}"
            )
        return session

    def create_delegated_task(self, request: DelegationRequest) -> Task:
        parent = self.db.get(Task, request.parent_task_id)
        if parent is None:
            raise ValueError(f"Parent task not found: {request.parent_task_id}")
        if parent.status in {TaskStatus.CANCELLED.value}:
            raise DelegationError(f"Cannot delegate from cancelled task {parent.id}")

        self._validate_caller(parent, request.caller_session_id)

        depth = self._depth(parent) + 1
        if depth > self.max_depth:
            raise DelegationLimitError(
                f"Delegation depth {depth} exceeds max_depth={self.max_depth}"
            )

        existing_children = self.db.query(Task).filter(Task.parent_task_id == parent.id).all()
        active_children = [c for c in existing_children if c.status != TaskStatus.CANCELLED.value]
        if len(active_children) >= self.max_children_per_task:
            raise DelegationLimitError(
                f"Task {parent.id} already has {len(active_children)} active children "
                f"(limit={self.max_children_per_task})"
            )

        sig = self._signature(parent.id, request.title, request.task_type)
        for child in active_children:
            child_sig = self._signature(parent.id, child.name, child.role_required)
            if child_sig == sig:
                raise DelegationLimitError(
                    f"Duplicate delegation detected for '{request.title}' under {parent.id}"
                )

        # Prevent cycles: reject if any ancestor shares the exact same name+task_type loop
        ancestor_cursor: Task | None = parent
        seen_ids: set[str] = set()
        while ancestor_cursor is not None:
            if ancestor_cursor.id in seen_ids:
                raise DelegationLimitError("Circular delegation detected in ancestor chain")
            seen_ids.add(ancestor_cursor.id)
            if (
                ancestor_cursor.name.strip().lower() == request.title.strip().lower()
                and ancestor_cursor.role_required.strip().lower()
                == request.task_type.strip().lower()
            ):
                raise DelegationLimitError("Delegation loop detected matching ancestor task")
            ancestor_cursor = (
                self.db.get(Task, ancestor_cursor.parent_task_id)
                if ancestor_cursor.parent_task_id
                else None
            )

        child = Task(
            project_id=parent.project_id,
            parent_task_id=parent.id,
            name=request.title,
            description=request.description,
            role_required=request.task_type,
            priority=parent.priority,
            complexity=request.complexity,
            status=TaskStatus.READY.value,
            acceptance_criteria=list(request.acceptance_criteria),
        )
        self.db.add(child)
        self.db.flush()

        self.db.add(
            TaskCheckpoint(
                task_id=child.id,
                checkpoint_type="delegation_created",
                payload_json={
                    "parent_task_id": parent.id,
                    "caller_session_id": request.caller_session_id,
                    "signature": sig,
                    "depth": depth,
                    "required_for_parent": request.required_for_parent,
                    "relevant_files": list(request.relevant_files),
                    "required_capabilities": list(request.required_capabilities),
                    "max_output_tokens": request.max_output_tokens,
                    "privacy": request.privacy.value,
                    "budget_policy": request.budget_policy.value,
                },
            )
        )
        self.db.add(
            AuditLog(
                actor_type="session" if request.caller_session_id else "orchestrator",
                actor_id=request.caller_session_id,
                action="subtask_delegated",
                resource_type="task",
                resource_id=child.id,
                result="created",
                metadata_json={
                    "parent_task_id": parent.id,
                    "task_type": request.task_type,
                    "depth": depth,
                },
            )
        )
        self.db.commit()
        self.db.refresh(child)
        return child

    def _build_worker_context(
        self,
        *,
        project: Project | None,
        parent: Task | None,
        child: Task,
        request: DelegationRequest,
    ) -> tuple[dict[str, object], str, int]:
        """Build a bounded ContextBundle-backed prompt payload without dumping the whole repo."""
        import json
        from pathlib import Path

        bundle = None
        if project is not None and Path(project.root_path).is_dir():
            graph_store: ProjectGraphStore | None = None
            graph_file = Path(project.root_path).resolve() / ".agentos" / "graph" / "project.lbdb"
            if graph_file.exists():
                try:
                    graph_store = ProjectGraphStore(project.root_path)
                except Exception:
                    graph_store = None
            try:
                bundle = self.bootstrap_engine.build_bundle(
                    project_id=project.id,
                    task_id=child.id,
                    session_id=request.caller_session_id,
                    max_input_tokens=request.max_input_tokens,
                    graph_store=graph_store,
                    relevant_file_paths=request.relevant_files,
                    persist_artifacts=False,
                )
            finally:
                if graph_store is not None:
                    graph_store.close()

        char_budget = max(1024, request.max_input_tokens * 4)
        supplied = (request.supplied_context or "").strip()

        packet = self.context_manager.build_packet(
            task_description=request.description,
            acceptance_criteria=request.acceptance_criteria,
            project_root=project.root_path if project else None,
            relevant_file_paths=request.relevant_files,
        )

        # Keep critical rules, parent/child objectives, criteria, and privacy first.
        payload: dict[str, object] = {
            "privacy_policy": request.privacy.value,
            "parent_task": {
                "task_id": parent.id,
                "name": parent.name,
                "description": parent.description[:500],
                "acceptance_criteria": list(parent.acceptance_criteria or []),
            }
            if parent is not None
            else None,
            "child_task": {
                "task_id": child.id,
                "title": request.title,
                "objective": request.description,
                "task_type": request.task_type,
                "complexity": request.complexity,
                "acceptance_criteria": list(request.acceptance_criteria),
            },
            "rules": {
                "global": bundle.global_rules if bundle else "",
                "security": bundle.security_constraints if bundle else "",
            },
            "project_summary": bundle.project_summary if bundle else "",
            "decisions_excerpt": bundle.decisions_excerpt if bundle else "",
            "graph_context": list(bundle.graph_context) if bundle else [],
            "relevant_files": list(bundle.relevant_files)
            if bundle and bundle.relevant_files
            else list(packet.relevant_files),
            "supplied_context": "",
            "required_terms": list(request.required_terms),
            "expected_output_schema": request.expected_output_schema,
            "context_budget_tokens": request.max_input_tokens,
        }

        if supplied:
            base_len = len(json.dumps(payload, default=str))
            remaining = max(0, char_budget - base_len)
            payload["supplied_context"] = supplied[:remaining]

        serialized = json.dumps(payload, sort_keys=True, default=str)
        checksum = bundle.bundle_checksum if bundle else packet.packet_hash
        est_tokens = max(
            bundle.estimated_tokens if bundle else 1,
            self.context_manager.estimate_tokens(serialized),
        )
        return payload, checksum, est_tokens

    def _escalate_child(
        self,
        *,
        child: Task,
        request: DelegationRequest,
        reason: str,
        bundle_checksum: str | None = None,
        quality_report: QualityCheckResult | None = None,
        attempts: int = 0,
    ) -> dict[str, object]:
        transition_task(child.status, TaskStatus.BLOCKED)
        child.status = TaskStatus.BLOCKED.value
        child.error_message = reason
        self.db.add(child)
        self.db.add(
            TaskCheckpoint(
                task_id=child.id,
                checkpoint_type="delegation_escalated",
                payload_json={
                    "parent_task_id": request.parent_task_id,
                    "escalation_reason": reason,
                    "bundle_checksum": bundle_checksum,
                    "attempts": attempts,
                    "quality_report": quality_report.model_dump(mode="json")
                    if quality_report
                    else None,
                },
            )
        )
        self.db.add(
            AuditLog(
                actor_type="orchestrator",
                actor_id="delegation_quality_gate",
                action="delegation_escalated_to_senior",
                resource_type="task",
                resource_id=child.id,
                result="blocked",
                metadata_json={
                    "parent_task_id": request.parent_task_id,
                    "reason": reason,
                    "attempts": attempts,
                },
            )
        )
        self.db.commit()
        status = self.get_result(child.id)
        status["needs_senior_escalation"] = True
        status["escalation_reason"] = reason
        status["quality_report"] = (
            quality_report.model_dump(mode="json") if quality_report else None
        )
        status["attempts"] = attempts
        status["bundle_checksum"] = bundle_checksum
        return status

    async def delegate_and_execute(
        self,
        request: DelegationRequest,
        *,
        worker_pool: InferenceWorkerPool | None = None,
    ) -> dict[str, object]:
        import json

        pool = worker_pool or self.worker_pool
        child = self.create_delegated_task(request)
        if pool is None:
            return self.get_status(child.id)

        project = self.db.get(Project, child.project_id)
        parent = self.db.get(Task, request.parent_task_id)

        # Transition child cleanly to RUNNING
        transition_task(child.status, TaskStatus.QUEUED)
        child.status = TaskStatus.QUEUED.value
        transition_task(child.status, TaskStatus.ASSIGNED)
        child.status = TaskStatus.ASSIGNED.value
        transition_task(child.status, TaskStatus.STARTING)
        child.status = TaskStatus.STARTING.value
        transition_task(child.status, TaskStatus.RUNNING)
        child.status = TaskStatus.RUNNING.value
        child.started_at = datetime.now(UTC)
        self.db.commit()

        # Pre-execution guard: never ask small inference workers to do high-risk/autonomous coding
        should_escalate, escalation_reason = self.validator.should_escalate_before_execution(
            task_type=request.task_type,
            complexity=request.complexity,
            required_capabilities=request.required_capabilities,
        )
        if should_escalate and escalation_reason:
            return self._escalate_child(
                child=child,
                request=request,
                reason=escalation_reason,
                attempts=0,
            )

        context_payload, bundle_checksum, est_input_tokens = self._build_worker_context(
            project=project,
            parent=parent,
            child=child,
            request=request,
        )
        context_provided = bool(
            request.supplied_context
            or context_payload.get("relevant_files")
            or context_payload.get("graph_context")
        )

        requirement = RoutingRequirement(
            task_id=child.id,
            parent_task_id=request.parent_task_id,
            task_type=request.task_type,
            complexity=request.complexity,  # type: ignore[arg-type]
            required_capabilities=request.required_capabilities,
            input_tokens_estimate=est_input_tokens,
            max_output_tokens=request.max_output_tokens,
            privacy=request.privacy,
            budget_policy=request.budget_policy,
            mode=request.routing_mode,
        )

        max_attempts = 1 + request.max_quality_retries
        last_response = None
        last_plan = None
        last_quality: QualityCheckResult | None = None
        feedback = ""

        for attempt in range(1, max_attempts + 1):
            user_content = json.dumps(context_payload, default=str)
            if feedback:
                user_content += (
                    "\n\nPREVIOUS ATTEMPT QUALITY FEEDBACK (fix all issues):\n" + feedback
                )
            messages = [
                ChatMessage(
                    role="system",
                    content=(
                        "You are a bounded AgentOS inference worker. "
                        "Use only the provided context packet, complete only the delegated "
                        "subtask, and satisfy every acceptance criterion."
                    ),
                ),
                ChatMessage(role="user", content=user_content),
            ]
            req_id = f"del-{child.id[:12]}" if attempt == 1 else f"del-{child.id[:12]}-q{attempt}"
            try:
                response, plan = await pool.execute_routed(
                    requirement=requirement,
                    messages=messages,
                    request_id=req_id,
                )
            except Exception as exc:
                transition_task(child.status, TaskStatus.FAILED)
                child.status = TaskStatus.FAILED.value
                child.error_message = str(exc)
                self.db.add(child)
                self.db.add(
                    TaskCheckpoint(
                        task_id=child.id,
                        checkpoint_type="delegation_failed",
                        payload_json={"error": str(exc), "bundle_checksum": bundle_checksum},
                    )
                )
                self.db.commit()
                return self.get_status(child.id)

            last_response = response
            last_plan = plan
            last_quality = self.validator.validate(
                response.content,
                acceptance_criteria=request.acceptance_criteria,
                expected_output_schema=request.expected_output_schema,
                required_terms=request.required_terms,
                structured_output=response.structured_output,
                context_provided=context_provided,
            )
            if last_quality.passed:
                break
            feedback = "\n".join(f"- {issue}" for issue in last_quality.issues)

        assert last_response is not None and last_plan is not None and last_quality is not None

        artifact = Artifact(
            project_id=child.project_id,
            task_id=child.id,
            artifact_type="delegation_result",
            checksum=bundle_checksum,
            metadata_json={
                "parent_task_id": request.parent_task_id,
                "request_id": last_response.request_id,
                "provider_type": last_response.provider_type,
                "model_id": last_response.model_id,
                "content": last_quality.normalized_content,
                "structured_output": last_quality.structured_output,
                "routing_decision_id": last_plan.decision_id,
                "bundle_checksum": bundle_checksum,
                "estimated_context_tokens": est_input_tokens,
                "quality_report": last_quality.model_dump(mode="json"),
                "attempts": attempt,
                "usage": last_response.usage.model_dump(mode="json"),
            },
        )
        self.db.add(artifact)
        self.db.commit()

        if not last_quality.passed:
            return self._escalate_child(
                child=child,
                request=request,
                reason=last_quality.escalation_reason
                or "Worker output failed quality validation after bounded retries.",
                bundle_checksum=bundle_checksum,
                quality_report=last_quality,
                attempts=attempt,
            )

        transition_task(child.status, TaskStatus.COMPLETED)
        child.status = TaskStatus.COMPLETED.value
        child.completed_at = datetime.now(UTC)
        self.db.add(child)
        self.db.add(
            TaskCheckpoint(
                task_id=child.id,
                checkpoint_type="delegation_completed",
                payload_json={
                    "request_id": last_response.request_id,
                    "provider_type": last_response.provider_type,
                    "model_id": last_response.model_id,
                    "routing_decision_id": last_plan.decision_id,
                    "bundle_checksum": bundle_checksum,
                    "estimated_context_tokens": est_input_tokens,
                    "attempts": attempt,
                    "quality_passed": True,
                },
            )
        )
        self.db.commit()

        # Notify parent senior-agent session via existing MessageService when available
        if request.caller_session_id:
            parent_session = self.db.get(SessionRow, request.caller_session_id)
            if parent_session is not None:
                self.message_service.send(
                    project_id=child.project_id,
                    task_id=child.id,
                    from_session_id=parent_session.id,
                    to_session_id=parent_session.id,
                    message_type="artifact_ready",
                    payload={
                        "delegated_task_id": child.id,
                        "parent_task_id": request.parent_task_id,
                        "provider_type": last_response.provider_type,
                        "model_id": last_response.model_id,
                        "request_id": last_response.request_id,
                        "bundle_checksum": bundle_checksum,
                        "quality_passed": True,
                    },
                )
        return self.get_result(child.id)

    def get_status(self, child_task_id: str) -> dict[str, object]:
        child = self.db.get(Task, child_task_id)
        if child is None:
            raise ValueError(f"Delegated task not found: {child_task_id}")
        latest_run = (
            self.db.query(WorkerRun)
            .filter(WorkerRun.task_id == child.id)
            .order_by(WorkerRun.created_at.desc())
            .first()
        )
        return {
            "task_id": child.id,
            "parent_task_id": child.parent_task_id,
            "status": child.status,
            "error_message": child.error_message,
            "worker_run_id": latest_run.id if latest_run else None,
            "provider_type": latest_run.provider_type if latest_run else None,
            "model_id": latest_run.model_id if latest_run else None,
            "request_id": latest_run.request_id if latest_run else None,
        }

    def get_result(self, child_task_id: str) -> dict[str, object]:
        status = self.get_status(child_task_id)
        artifact = (
            self.db.query(Artifact)
            .filter(
                Artifact.task_id == child_task_id,
                Artifact.artifact_type == "delegation_result",
            )
            .order_by(Artifact.created_at.desc())
            .first()
        )
        status["artifact_id"] = artifact.id if artifact else None
        status["result"] = artifact.metadata_json if artifact else None
        return status

    def cancel(
        self, child_task_id: str, *, caller_session_id: str | None = None
    ) -> dict[str, object]:
        child = self.db.get(Task, child_task_id)
        if child is None:
            raise ValueError(f"Delegated task not found: {child_task_id}")
        if child.parent_task_id:
            parent = self.db.get(Task, child.parent_task_id)
            if parent is not None:
                self._validate_caller(parent, caller_session_id)
        if child.status == TaskStatus.COMPLETED.value:
            raise DelegationError("Completed delegated task cannot be cancelled")
        if child.status != TaskStatus.CANCELLED.value:
            transition_task(child.status, TaskStatus.CANCELLED)
            child.status = TaskStatus.CANCELLED.value
            self.db.add(child)
            self.db.add(
                AuditLog(
                    actor_type="session" if caller_session_id else "orchestrator",
                    actor_id=caller_session_id,
                    action="delegation_cancelled",
                    resource_type="task",
                    resource_id=child.id,
                    result="cancelled",
                )
            )
            self.db.commit()
        return self.get_status(child.id)

    def can_complete_parent(self, parent_task_id: str) -> tuple[bool, list[str]]:
        """Return `(allowed, incomplete_child_ids)` so parents never complete with open children."""
        children = self.db.query(Task).filter(Task.parent_task_id == parent_task_id).all()
        incomplete = [c.id for c in children if c.status not in TERMINAL_CHILD_STATES]
        return (not incomplete, incomplete)

    def accept_or_reject(
        self,
        child_task_id: str,
        *,
        accepted: bool,
        reason: str = "",
        caller_session_id: str | None = None,
    ) -> dict[str, object]:
        child = self.db.get(Task, child_task_id)
        if child is None:
            raise ValueError(f"Delegated task not found: {child_task_id}")
        if child.parent_task_id:
            parent = self.db.get(Task, child.parent_task_id)
            if parent is not None:
                self._validate_caller(parent, caller_session_id)
        self.db.add(
            TaskCheckpoint(
                task_id=child.id,
                checkpoint_type="delegation_accepted" if accepted else "delegation_rejected",
                payload_json={"reason": reason, "caller_session_id": caller_session_id},
            )
        )
        self.db.add(
            AuditLog(
                actor_type="session" if caller_session_id else "orchestrator",
                actor_id=caller_session_id,
                action="delegation_decision",
                resource_type="task",
                resource_id=child.id,
                result="accepted" if accepted else "rejected",
                metadata_json={"reason": reason},
            )
        )
        self.db.commit()
        return {"task_id": child.id, "accepted": accepted, "reason": reason}

    def list_children(self, parent_task_id: str) -> list[Task]:
        return (
            self.db.query(Task)
            .filter(Task.parent_task_id == parent_task_id)
            .order_by(Task.created_at.asc())
            .all()
        )
