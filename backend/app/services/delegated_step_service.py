"""Give a workflow step to the free model layer first; escalate to a senior agent if needed.

Senior coding agents run on limited subscriptions, and they are the strongest models here. So
they plan, review, correct and apply, while free and local models do the first pass: whole steps
that only read and summarize, and drafts of code, tests and docs.

Drafts are written only by models that are large enough to be worth reading, and follow the
senior's plan. A draft is never written to a file from here: a senior agent checks it and applies
it inside its declared scope. Security work stays with senior agents from start to finish.
"""

from __future__ import annotations

import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.liveness import process_token
from app.core.task_state import complete_through_all_states, transition_task
from app.database.models import (
    Artifact,
    Project,
    Task,
    TaskCheckpoint,
    TaskDependency,
    TaskStatus,
)
from app.delegation.quality import (
    DRAFT_CRITERION,
    TEXT_CRITERION,
)
from app.delegation.service import DelegationError, DelegationRequest, DelegationService
from app.inference.free_models import can_be_approved
from app.inference.router import estimated_local_memory_bytes, is_chat_model
from app.inference.schemas.capability import (
    BudgetPolicy,
    CostClassification,
    PrivacyPolicy,
    RoutingMode,
)
from app.inference.worker_pool import InferenceWorkerPool
from app.observability.logger import log_event
from app.orchestration.contract import Plane, contract_of
from app.paths import resolve_project_state_dir
from app.research.access import ResearchAccess, Sources
from app.security.plain_error import nobody_can, plain_error
from app.services.companion_steps import change_under_review
from app.services.project_service import find_relevant_files

MAX_OUTPUT_TOKENS = 1024
MAX_INPUT_TOKENS = 12_000
FREE_COSTS = frozenset({CostClassification.FREE_LOCAL, CostClassification.FREE_TIER_VERIFIED})

_READING_ROLES = frozenset(
    {"code_analysis_worker", "research_analyst", "general_inference_worker"}
)


class DelegatedStepResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["completed", "drafted", "escalated"]
    output: str = ""
    provider_type: str | None = None
    model_id: str | None = None
    total_tokens: int | None = None
    reason: str | None = None
    # A defect of AgentOS, not a model that could not do it.
    unexpected: bool = False
    # Addresses of the pages the answer is based on, and what could not be read.
    sources: list[str] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)


def suits_free_layer(task: Task) -> bool:
    """Whether an inference worker takes ``task``, or prepares it for a senior."""
    contract = contract_of(task)
    return contract.plane is not Plane.SENIOR or contract.draft_allowed


def is_draft_step(task: Task) -> bool:
    return contract_of(task).writes_files


DONE_BY_AGENTOS = frozenset({"read", "file_write", "reasoning"})
ASKED_AGAIN = "asks_again"
FOLDED_CHECKPOINT = "done_in_next_step"


def fold_into_next_steps(db: Session, task: Task) -> list[Task]:
    """Let the steps that wait for ``task`` do its reading themselves.

    When no free model can do a reading step, a separate senior turn would pay to read the
    code twice: once to describe it, and once to change it. Returns the steps that take it
    over, or nothing if this step has to run on its own.
    """
    if task.role_required not in _READING_ROLES:
        return []
    rows = db.query(TaskDependency).filter(TaskDependency.depends_on_task_id == task.id).all()
    steps = [step for step in (db.get(Task, row.task_id) for row in rows) if step is not None]
    waiting = {TaskStatus.PLANNED.value, TaskStatus.READY.value}
    if not steps or any(
        step.role_required in _READING_ROLES or step.status not in waiting for step in steps
    ):
        return []
    if task.status in {TaskStatus.BLOCKED.value, TaskStatus.INTERRUPTED.value}:
        transition_task(task.status, TaskStatus.READY)
        task.status = TaskStatus.READY.value
    first = task.description.partition("\nObjective:")[0]
    for step in steps:
        # Before the objective: only the words after it are used to find the relevant files.
        does, marker, objective = step.description.partition("\nObjective:")
        step.description = f"{does}\nDo this first, as part of the work: {first}{marker}{objective}"
    db.add(
        TaskCheckpoint(
            task_id=task.id,
            checkpoint_type=FOLDED_CHECKPOINT,
            payload_json={"task_ids": [step.id for step in steps]},
        )
    )
    task.status = complete_through_all_states(task.status)
    task.completed_at = datetime.now(UTC)
    db.commit()
    return steps


def ask_again(db: Session, task: Task) -> Task:
    """Copy a finished reading step, so that a senior agent can answer it instead.

    Later steps keep the first answer until the new one exists; see ``use_new_answer``.
    """
    copy = Task(
        project_id=task.project_id,
        parent_task_id=task.parent_task_id,
        name=task.name,
        description=task.description,
        role_required=task.role_required,
        priority=task.priority,
        status=TaskStatus.READY.value,
        acceptance_criteria=list(task.acceptance_criteria or []),
    )
    db.add(copy)
    db.flush()
    for row in db.query(TaskDependency).filter(TaskDependency.task_id == task.id).all():
        step = db.get(Task, row.depends_on_task_id)
        done = step is not None and (
            step.status == TaskStatus.COMPLETED.value or change_under_review(db, step) is not None
        )
        if not done:
            continue  # Asked for by a person, who means what is there now.
        db.add(
            TaskDependency(
                task_id=copy.id,
                depends_on_task_id=row.depends_on_task_id,
                dependency_type=row.dependency_type,
            )
        )
    db.add(
        TaskCheckpoint(
            task_id=copy.id, checkpoint_type=ASKED_AGAIN, payload_json={"task_id": task.id}
        )
    )
    db.commit()
    return copy


def use_new_answer(db: Session, task: Task) -> None:
    """Give a senior's new answer to the steps that would have used the first one."""
    asked = db.query(TaskCheckpoint).filter_by(task_id=task.id, checkpoint_type=ASKED_AGAIN).first()
    if asked is None:
        return
    first = str((asked.payload_json or {}).get("task_id"))
    for row in db.query(TaskDependency).filter(TaskDependency.depends_on_task_id == first).all():
        step = db.get(Task, row.task_id)
        if step is not None and step.status in {TaskStatus.PLANNED.value, TaskStatus.READY.value}:
            row.depends_on_task_id = task.id
    db.commit()


class DelegatedStepService:
    def __init__(
        self,
        db: Session,
        pool: InferenceWorkerPool,
        *,
        routing_mode: RoutingMode = RoutingMode.FREE_ONLY,
        research: ResearchAccess | None = None,
    ) -> None:
        self.research = research
        self.db = db
        self.pool = pool
        self.routing_mode = routing_mode

    async def run(self, project: Project, task: Task) -> DelegatedStepResult:
        """Try ``task`` on a free model. The task is only completed for a text step.

        Whatever goes wrong here, a senior can still do the step. Only Ctrl+C stops the work.
        """
        draft = is_draft_step(task)
        try:
            return await self._work(project, task, draft)
        except Exception as exc:
            self.db.rollback()
            log_event(
                "free_step_failed",
                level="ERROR",
                component="delegation",
                fields={
                    "task_id": task.id,
                    "error": f"{type(exc).__name__}: {exc}",
                    "traceback": traceback.format_exc()[-4000:],
                },
            )
            self._give_up_children(task)
            if task.status == TaskStatus.INTERRUPTED.value:
                self._move(task, TaskStatus.READY)
            reason = f"AgentOS had an unexpected problem ({type(exc).__name__}); see the log."
            begun = not draft and task.status == TaskStatus.RUNNING.value
            result = self._escalate(task, reason, draft=not begun)
            return result.model_copy(update={"unexpected": True})

    def _give_up_children(self, task: Task) -> None:
        """No subtask may look as if it still runs."""
        running = self.db.query(Task).filter_by(
            parent_task_id=task.id, status=TaskStatus.RUNNING.value
        )
        for child in running.all():
            self._move(child, TaskStatus.FAILED)

    async def _work(self, project: Project, task: Task, draft: bool) -> DelegatedStepResult:
        files = find_relevant_files(Path(project.root_path), task.description)
        sources = Sources()
        contract = contract_of(task)
        if contract.plane is Plane.RESEARCH:
            question = task.description.rsplit("Objective:", 1)[-1].strip()
            access = self.research or ResearchAccess(self.db, resources=self.pool.resources)
            sources = await access.gather(question, project_id=project.id)
        if not files and not sources.items:
            # Without a file to read, a small model can only invent an answer.
            return DelegatedStepResult(
                status="escalated", reason="No file in this project matches the task."
            )
        budget = self._input_budget()
        if budget is None:
            return DelegatedStepResult(
                status="escalated",
                reason="No free model that suits this step is set up." + self._unconfirmed(),
            )
        if contract.senior_oversight and not draft and not contract.judged_later:
            # The planner sends no such step here. If one comes, no model may finish it.
            return DelegatedStepResult(status="escalated", reason="A senior agent has to do this.")
        if not draft:
            self._start(task)
        try:
            outcome = await DelegationService(self.db, worker_pool=self.pool).delegate_and_execute(
                self._request(task, draft, files, budget, sources)
            )
        except DelegationError as exc:
            return self._escalate(task, plain_error(str(exc)), draft)
        except Exception:
            raise  # Handled in ``run``: a senior does the step.
        except BaseException:
            # Ctrl+C: never leave the step looking as if it still runs.
            self.db.rollback()
            if not draft and task.status == TaskStatus.RUNNING.value:
                self._move(task, TaskStatus.INTERRUPTED)
            raise
        if outcome["status"] != TaskStatus.COMPLETED.value:
            reason = str(outcome.get("escalation_reason") or outcome.get("error_message") or "")
            said = nobody_can(plain_error(reason)) or "The free model gave no usable answer."
            return self._escalate(task, said, draft)

        meta = outcome.get("result") or {}
        assert isinstance(meta, dict)
        structured = meta.get("structured_output")
        answer = structured.get("answer") if isinstance(structured, dict) else None
        output = str(answer or meta.get("content") or "")
        self._save(project, task, output, "worker_draft" if draft else "worker_result", meta)
        if not draft:
            self._move(task, TaskStatus.VERIFYING, TaskStatus.COMPLETED)
            task.completed_at = datetime.now(UTC)
            self.db.commit()
        usage = meta.get("usage")
        total = usage.get("total_tokens") if isinstance(usage, dict) else None
        result = DelegatedStepResult(
            status="drafted" if draft else "completed",
            output=output,
            provider_type=str(meta.get("provider_type")),
            model_id=str(meta.get("model_id")),
            total_tokens=total if isinstance(total, int) else None,
            sources=sources.urls(),
            problems=sources.problems,
        )
        self._log(task, result)
        return result

    @staticmethod
    def _question(task: Task) -> str:
        """What the answer has to respond to."""
        does, _, objective = task.description.rpartition("\nObjective:")
        only_a_question = task.name.startswith("[code_question:") or not does
        # In a larger plan the step has a question of its own, such as what could break.
        return objective.strip() if only_a_question else f"{does.strip()} (for: {objective})"

    def _request(
        self, task: Task, draft: bool, files: list[str], budget: int, sources: Sources
    ) -> DelegationRequest:
        contract = contract_of(task)
        criterion = DRAFT_CRITERION if draft else TEXT_CRITERION
        description = task.description
        if draft:
            description += "\nWrite only a draft as text. Someone else will check and apply it."
        attempts = self.db.query(Task).filter(Task.parent_task_id == task.id).count()
        suffix = f" (attempt {attempts + 1})" if attempts else ""
        return DelegationRequest(
            parent_task_id=task.id,
            title=f"{task.name}{suffix}",
            description=description,
            task_type=contract.task_type,
            complexity=contract.complexity,
            acceptance_criteria=[criterion],
            relevant_files=files,
            supplied_context=self._earlier_results(task),
            must_use_files=True,
            may_look_up=bool(contract.tools),
            tools=contract.tools,
            # Files are read and written by AgentOS, so no model needs those abilities.
            required_capabilities=[c for c in contract.capabilities if c not in DONE_BY_AGENTOS],
            sources=[item.model_dump(exclude={"found_by"}) for item in sources.items],
            known_files_only=not draft,
            is_draft=draft,
            question=None if draft else self._question(task),
            max_input_tokens=min(budget, contract.context_budget_tokens),
            max_output_tokens=MAX_OUTPUT_TOKENS,
            privacy=PrivacyPolicy.LOCAL_PREFERRED,
            budget_policy=BudgetPolicy.FREE_ONLY,
            routing_mode=self.routing_mode,
        )

    def _unconfirmed(self) -> str:
        """Name connected providers whose models wait only for a person to allow them."""
        waiting = sorted(
            {
                model.provider_type
                for model in self.pool.registry.list_models()
                if model.cost_classification not in FREE_COSTS
                and can_be_approved(model)
            }
        )
        if not waiting:
            return ""
        return (
            f" The models of {', '.join(waiting)} are blocked until you allow them one by one: "
            f"agentos models allow {waiting[0]}"
        )

    def _input_budget(self) -> int | None:
        """Fit the prompt to the roomiest suitable model; ``None`` if there is no such model."""
        rooms: list[int] = []
        for model in self.pool.registry.list_models():
            if model.cost_classification not in FREE_COSTS or not model.context_limit:
                continue
            if not is_chat_model(model):
                continue
            window = model.context_limit
            if model.execution_location == "local":
                config = self.pool.config.ollama
                window = min(window, config.max_context_tokens)
                size = estimated_local_memory_bytes(model, window)
                if size is None or size > config.max_model_bytes:
                    continue
            reserve = max(MAX_OUTPUT_TOKENS, min(2048, max(512, (window + 4) // 5)))
            # A prompt over the per-request limit would be refused for every model.
            window = min(window, self.pool.config.paid_api_usage.per_request_max_tokens)
            rooms.append(window - reserve)
        return min(MAX_INPUT_TOKENS, max(rooms)) if rooms and max(rooms) >= 1024 else None

    def _earlier_results(self, task: Task) -> str | None:
        """What the steps before this one found, such as the senior's plan."""
        texts: list[str] = []
        for row in self.db.query(TaskDependency).filter(TaskDependency.task_id == task.id):
            artifact = (
                self.db.query(Artifact)
                .filter(
                    Artifact.task_id == row.depends_on_task_id,
                    Artifact.artifact_type == "worker_result",
                )
                .order_by(Artifact.created_at.desc())
                .first()
            )
            if artifact is not None and artifact.file_path:
                try:
                    texts.append(Path(artifact.file_path).read_text(encoding="utf-8")[:4000])
                except OSError:
                    continue
        return "\n\n".join(texts) or None

    def has_draft(self, task: Task) -> bool:
        return (
            self.db.query(Artifact)
            .filter(Artifact.task_id == task.id, Artifact.artifact_type == "worker_draft")
            .count()
            > 0
        )

    def _start(self, task: Task) -> None:
        self.db.add(
            TaskCheckpoint(
                task_id=task.id, checkpoint_type="started", payload_json={"owner": process_token()}
            )
        )
        task.started_at = task.started_at or datetime.now(UTC)
        ladder = [
            TaskStatus.PLANNED,
            TaskStatus.READY,
            TaskStatus.QUEUED,
            TaskStatus.ASSIGNED,
            TaskStatus.STARTING,
            TaskStatus.RUNNING,
        ]
        position = next((i + 1 for i, s in enumerate(ladder) if s.value == task.status), 0)
        self._move(task, *ladder[position:])

    def _move(self, task: Task, *targets: TaskStatus) -> None:
        for target in targets:
            transition_task(task.status, target)
            task.status = target.value
        self.db.commit()

    def _escalate(self, task: Task, reason: str, draft: bool) -> DelegatedStepResult:
        if not draft:
            self._move(task, TaskStatus.BLOCKED)
        self.db.add(
            TaskCheckpoint(
                task_id=task.id,
                checkpoint_type="needs_senior_escalation",
                payload_json={"needs_senior_escalation": True, "reason": reason},
            )
        )
        self.db.commit()
        result = DelegatedStepResult(status="escalated", reason=reason)
        self._log(task, result)
        return result

    def _save(
        self,
        project: Project,
        task: Task,
        output: str,
        artifact_type: str,
        meta: dict[str, object],
    ) -> None:
        folder = resolve_project_state_dir(project.id, create=True) / "artifacts"
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / f"{artifact_type}-{task.id}.txt"
        path.touch(mode=0o600)
        path.write_text(output, encoding="utf-8")
        self.db.add(
            Artifact(
                project_id=project.id,
                task_id=task.id,
                artifact_type=artifact_type,
                file_path=str(path),
                metadata_json={
                    "source": "free_model_layer",
                    "provider_type": meta.get("provider_type"),
                    "model_id": meta.get("model_id"),
                    "task_type": contract_of(task).task_type,
                },
            )
        )
        self.db.commit()

    def _log(self, task: Task, result: DelegatedStepResult) -> None:
        log_event(
            "step_delegated",
            component="delegation",
            fields={"task_id": task.id, **result.model_dump(exclude={"output"})},
        )
