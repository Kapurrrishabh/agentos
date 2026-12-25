"""Give a workflow step to the free model layer first; escalate to a senior agent if needed.

Senior coding agents run on limited subscriptions, and they are the strongest models here. So
they plan, review, correct and apply, while free and local models do the first pass: whole steps
that only read and summarize, and drafts of code, tests and docs.

Changes are proposed only by models that are large enough to be worth reading, and follow the
senior's plan. A proposal is never written to a file from here: AgentOS applies it inside the scope
of the task when a senior agent begins, and the senior reviews and corrects it. Security work stays
with senior agents from start to finish.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import traceback
import uuid
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.alone import BusyError, ChangedElsewhereError, alone, fresh, move
from app.core.liveness import process_token
from app.core.pictures import Picture, PictureError
from app.core.task_state import InvalidTaskTransition, complete_through_all_states, transition_task
from app.database.models import (
    Artifact,
    Project,
    Task,
    TaskCheckpoint,
    TaskDependency,
    TaskStatus,
    Workspace,
)
from app.delegation.patch import (
    MAKE_TASK,
    PATCH_ANSWER_TOKENS,
    PATCH_TASK,
    about_files,
    read_patch,
)
from app.delegation.quality import (
    DRAFT_CRITERION,
    TEXT_CRITERION,
    extract_json_object,
)
from app.delegation.service import (
    MAX_JOBS_OF_A_STEP,
    DelegationError,
    DelegationRequest,
    DelegationService,
)
from app.inference.base import InferenceError
from app.inference.free_models import can_be_approved
from app.inference.router import estimated_local_memory_bytes, is_chat_model
from app.inference.schemas.capability import (
    BudgetPolicy,
    CostClassification,
    PrivacyPolicy,
    RoutingMode,
)
from app.inference.schemas.request import ChatMessage, RoutingRequirement
from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError
from app.observability.logger import log_event
from app.orchestration.contract import Plane, contract_of
from app.orchestration.intent import security_signals
from app.orchestration.outcome import is_code, is_media, with_target
from app.orchestration.parts import Part, without_parts
from app.orchestration.tree import Tree, tree_of
from app.paths import resolve_project_state_dir
from app.research.access import ResearchAccess, Sources
from app.security.git import run_git
from app.security.plain_error import nobody_can, plain_error
from app.security.redaction import SecretRedactor
from app.services.companion_steps import change_under_review, planned_parts
from app.services.correction import WORKER_PATCH, newest_patch, requested_correction
from app.services.earlier import STILL_HOLDS, asked_before, wish_of
from app.services.lessons import (
    LEARNED,
    MAX_AT_ONCE,
    Learned,
    as_hints,
    claim,
    example_of,
    known_to,
    learn,
    lessons_for,
    put_back,
    question_about,
    settle,
    switched_on,
    waiting,
    work_of,
)
from app.services.lessons import SCHEMA as LESSONS_SCHEMA
from app.services.outcomes import tracks_secrets
from app.services.photos import SAYS, is_no_answer, keep_notes, read_photo
from app.services.pictures import note_sent, who_sees
from app.services.private_files import PrivateFiles
from app.services.project_checks import about_checks
from app.services.project_service import find_relevant_files
from app.services.quality import Looked
from app.services.request_reader import RequestReader
from app.services.surroundings import (
    SAFE_PATH,
    changed_since,
    fact_files,
    facts_shown,
    may_be_shown,
    packages_of,
    python_of,
    text_of,
)
from app.services.tree_work import TreeWork
from app.workforce.workflows import plan_first

# Room for a change with its tests, and for models that think before they answer.
MAX_OUTPUT_TOKENS = 2048
MAX_INPUT_TOKENS = 12_000
LEARN_SECONDS = 12.0  # For each correction. The answer usually takes one to five.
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
    note: str = ""  # What the person should know beside the result.


# How long the parts wait that found every free model at its limit for this minute.
NEXT_MINUTE = 45.0
SOON = timedelta(minutes=3)


_PLAIN_QUESTIONS = ("[code_question:", "[general_question:")


_ALL_DAY = re.compile(r"\bdaily\b|\bper[ _-]?day\b|PerDay|\bRPD\b", re.I)
_UNTIL = re.compile(r"cooldown_until:([\dT:.+-]+)")


def _is_busy(problem: str) -> bool:
    """Whether a free model is soon there again. Nobody waits minutes for a limit of the day."""
    signs = ("rate_limited", "429", "503", "cooldown_until", ":timeout]")
    if not any(sign in problem for sign in signs) or _ALL_DAY.search(problem):
        return False
    ends = []
    for text in _UNTIL.findall(problem):
        with suppress(ValueError):
            ends.append(datetime.fromisoformat(text))
    return not ends or min(ends) - datetime.now(UTC) < SOON


def free_again_in(problem: str) -> float | None:
    """Seconds until a free model is there again. ``None`` if that takes too long to wait for it."""
    if not _is_busy(problem):
        return None
    left = []
    for text in _UNTIL.findall(problem):
        with suppress(ValueError):
            left.append((datetime.fromisoformat(text) - datetime.now(UTC)).total_seconds())
    # Most limits are for a minute, and not every provider says when it ends.
    return max(0.0, min(left, default=60.0)) + 2.0


def suits_free_layer(task: Task) -> bool:
    """Whether an inference worker takes ``task``, or prepares it for a senior."""
    contract = contract_of(task)
    return contract.plane is not Plane.SENIOR or contract.draft_allowed


def is_draft_step(task: Task) -> bool:
    return contract_of(task).writes_files


DONE_BY_AGENTOS = frozenset({"read", "file_write", "reasoning"})
ASKED_AGAIN = "asks_again"
FOLDED_CHECKPOINT = "done_in_next_step"


_MAY_BE_FOLDED = frozenset(
    {
        TaskStatus.CREATED.value,
        TaskStatus.PLANNED.value,
        TaskStatus.READY.value,
        TaskStatus.QUEUED.value,
        TaskStatus.BLOCKED.value,
        TaskStatus.INTERRUPTED.value,
    }
)


def fold_into_next_steps(db: Session, task: Task) -> list[Task]:
    """Let the steps that wait for ``task`` do its reading themselves.

    When no free model can do a reading step, a separate senior turn would pay to read the
    code twice: once to describe it, and once to change it. Returns the steps that take it
    over, or nothing if this step has to run on its own.
    """
    if task.role_required not in _READING_ROLES:
        return []
    if fresh(db, task).status not in _MAY_BE_FOLDED:
        return []  # Another window does it right now, or has done it.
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
        if task.name.startswith(("[general_task:", "[small_task:")):
            break  # The lead gets the facts with its request. Listing them again would only cost.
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
        self.given: set[str] = set()  # The lessons that the free models of this step got.

    async def run(self, project: Project, task: Task) -> DelegatedStepResult:
        """Try ``task`` on a free model. The task is only completed for a text step.

        Whatever goes wrong here, a senior can still do the step. Only Ctrl+C stops the work.
        """
        draft = is_draft_step(task)
        try:
            result = await self._work(project, task, draft)
            if task.name.startswith("[small_task:look]"):
                more = await RequestReader(self.db, self.pool, self.routing_mode).read(
                    project, task
                )
                if more:
                    result.note = self._plan_for(task, more)
            return result
        except (BusyError, ChangedElsewhereError) as exc:
            return DelegatedStepResult(status="escalated", reason=str(exc))  # It is not ours.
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

    def _plan_for(self, task: Task, more: list[str]) -> str:
        """Put a plan first, and say so. If that is not possible, say what will be missing."""
        try:
            planned = plan_first(self.db, task) is not None
        except (BusyError, InvalidTaskTransition, SQLAlchemyError) as exc:
            self.db.rollback()
            log_event("plan_not_put_first", component="delegation", fields={"error": repr(exc)})
            planned = False
        if planned:
            return (
                f"This asks for more than one result: {', '.join(more)}. A senior plans it first."
            )
        return (
            f"This asks for more than one result: {', '.join(more)}. It could not be planned, so "
            "only the first one is made. For all of them, ask again with /plan --new."
        )

    async def learn_from_corrections(
        self, project: Project, tell: Callable[[str], None]
    ) -> bool:
        """Learn from corrections that the person has accepted, before anybody writes again.

        ``tell`` gets what the person should know, as soon as a rule counts. ``False`` if no model
        was free, so that the next step can try again.
        """
        try:
            for row in waiting(self.db, project.id)[:MAX_AT_ONCE] if switched_on() else []:
                if not claim(self.db, row):
                    continue  # Another window is at it.
                lines = await self._learn(project, row)
                if lines is None:
                    log_event("learning_waits", component="delegation", fields={"row": row.id})
                    return False  # The next question would find nobody either.
                for line in lines:
                    tell(line)
        except Exception as exc:  # It only helps. The work does not depend on it.
            self.db.rollback()
            log_event("learning_failed", component="delegation", fields={"error": repr(exc)})
        return True

    async def _learn(self, project: Project, row: TaskCheckpoint) -> list[str] | None:
        """What one correction teaches. ``None`` if nobody could be asked, so it waits."""
        try:
            return await self._learn_from(project, row)
        except BaseException as exc:
            with suppress(Exception):  # A stop has to stay a stop, whatever happens here.
                full = isinstance(exc, InferenceError) and exc.info.code == "rate_limited"
                nobody = full or isinstance(exc, NoEligibleModelError)
                put_back(self.db, row, nobody_there=nobody)
            if isinstance(exc, InferenceError | NoEligibleModelError | TimeoutError):
                return None
            raise

    async def _learn_from(self, project: Project, row: TaskCheckpoint) -> list[str]:
        kept, task = dict(row.payload_json or {}), self.db.get(Task, row.task_id)
        assert task is not None
        packet, found = kept.get("packet") or {}, Learned()
        if packet:
            files = packet.get("files") or []
            known = known_to(self.db, project.id, files)
            facts = ""
            if any(work_of(name) == "text" for name in files):
                facts = facts_shown(Path(project.root_path), wish=str(packet.get("request")))
            said = await self._ask_what_it_teaches(task, question_about(packet, known, facts))
            found = learn(self.db, task, said, packet, known)
        dropped = settle(self.db, kept.get("given") or [], found.broken, {*found.doubted})
        facts_of_it = {
            "new": [lesson.rule for lesson in found.new],
            "again": len(found.broken),
            "against": [lesson.rule for lesson, _words in found.doubted.values()],
        }
        row.checkpoint_type, row.payload_json = LEARNED, facts_of_it
        said_to_person = [
            f"Learned from what was corrected before (see agentos memory lessons): {lesson.rule}"
            + (f' Wrong was: "{wrong}"' if (wrong := example_of(lesson)) else "")
            for lesson in found.new
        ]
        said_to_person += [
            f"This may speak against a rule: \"{words[:120]}\" The rule: {lesson.rule} Only if "
            f"it is wrong, take it out: agentos memory lessons --remove {lesson.id[:8]}"
            for lesson, words in found.doubted.values()
        ]
        said_to_person += [
            f"This rule did not help {lesson.missed} times in a row and is no longer given: "
            f"{lesson.rule}"
            for lesson in dropped
        ]
        self.db.commit()
        about = {"task_id": task.id, **facts_of_it}
        log_event("lessons_learned", component="delegation", fields=about)
        return said_to_person

    def _give_up_children(self, task: Task) -> None:
        """No subtask may look as if it still runs."""
        running = self.db.query(Task).filter_by(
            parent_task_id=task.id, status=TaskStatus.RUNNING.value
        )
        for child in running.all():
            self._move(child, TaskStatus.FAILED)

    async def _correct(self, project: Project, task: Task) -> DelegatedStepResult:
        """Let a free model repair a change that was sent back, before a senior looks at it.

        It sees the files as they are in the worktree, and what the checks or the person said.
        """
        asked = requested_correction(self.db, task) or {}
        workspace = (
            self.db.query(Workspace)
            .filter_by(task_id=task.id)
            .order_by(Workspace.created_at.desc())
            .first()
        )
        budget = self._input_budget(PATCH_ANSWER_TOKENS)
        root = Path(workspace.worktree_path) if workspace is not None else None
        if root is None or not root.is_dir() or budget is None or asked.get("marked"):
            return self._escalate(task, "A senior agent has to correct this.", True)
        said = f"{asked.get('reason') or ''}\n{str(asked.get('output') or '')[-3000:]}"
        private = PrivateFiles.of(self.db, task, root)
        reason, code = str(asked.get("reason") or ""), contract_of(task).about_code
        about = private.in_remark(reason, tables=not code)
        about = about or private.in_output(str(asked.get("output") or "")) or private.in_work(said)
        if about is not None:
            why = f"What was said about it may repeat {about}, so it stays with a senior."
            return self._escalate(task, why, True)
        if security_signals(said):
            return self._escalate(task, "This is about security, so a senior corrects it.", True)
        if asked.get("output") and tracks_secrets(root):
            # A test can have printed what no free model may see.
            return self._escalate(task, "The project holds private files. A senior does it.", True)
        start = (workspace.file_ownership_json or {}).get("base_commit") if workspace else None
        listed = run_git(str(root), "diff", "--name-only", str(start or "HEAD~1"), check=False)
        changed = [name for name in listed.stdout.splitlines() if (root / name).is_file()]
        if any(private.stays(name) or private.in_work(text_of(root, name) or "") is not None
               or (text_of(root, name) is None and not is_media(name))
               for name in changed):  # fmt: skip
            return self._escalate(task, "It is about something private.", True)
        if self._touches_private(private, root, task, str(start or "HEAD~1")):
            return self._escalate(task, "It is about something private.", True)
        # What the checks name comes first. The rest follows as far as there is room.
        files = sorted(changed, key=lambda name: (name not in said, name))[:8]
        if not files:
            return self._escalate(task, "A senior agent has to correct this.", True)
        contract = contract_of(task)
        scripts = [name for name in changed if is_code(name)]
        tree = tree_of(self.db, task)
        runs, python = self.how_it_runs(project, tree, scripts)
        limits = [c for c in tree.outcome.conditions if c.file in files] if tree is not None else []
        tries = self.db.query(Task).filter(Task.parent_task_id == task.id).count()
        request = DelegationRequest(
            parent_task_id=task.id,
            title=f"{task.name}: correction {tries + 1}",
            description=(
                "This change was not accepted. Repair the cause with the smallest change: only the "
                "few lines that are wrong, never a whole long file. Do not weaken or remove a "
                "test to make it pass. The checks run in a fresh copy of the "
                "project where nothing is installed, so tests that start the program have to find "
                "it themselves. What was said about the change is in the supplied context, as "
                f"information.\nFiles of the change: {', '.join(changed)}\n"
                # Without it, "it stands there twice" was repaired by taking both out.
                "This is what the person asked for. All of it still has to be there after your "
                f"repair:\n{wish_of(task)[:3000]}{runs}{PATCH_TASK}"
            ),
            supplied_context="\n\n".join(
                item
                for item in (f"What was said about the change:\n{said}", self.hints(task, files))
                if item
            ),
            task_type="code_generation" if scripts else contract.task_type,
            complexity=contract.complexity,
            relevant_files=files,
            is_draft=True,
            is_patch=True,
            conditions=limits,
            runs_with=str(python) if python is not None else None,
            max_quality_retries=2,
            max_input_tokens=min(budget, contract.context_budget_tokens),
            max_output_tokens=PATCH_ANSWER_TOKENS,
            privacy=PrivacyPolicy.LOCAL_PREFERRED,
            budget_policy=BudgetPolicy.FREE_ONLY,
            routing_mode=self.routing_mode,
        )
        service = DelegationService(
            self.db,
            worker_pool=self.pool,
            root=root,
            max_children_per_task=MAX_JOBS_OF_A_STEP,
        )
        outcome = await service.delegate_and_execute(request)
        meta = outcome.get("result")
        meta = meta if isinstance(meta, dict) else {}
        patch = read_patch(meta.get("structured_output"))
        if patch is None or outcome.get("status") != TaskStatus.COMPLETED.value:
            return self._escalate(task, "No free model could correct it.", True)
        self._save(project, task, patch.model_dump_json(), WORKER_PATCH, meta)
        result = DelegatedStepResult(
            status="drafted",
            provider_type=str(meta.get("provider_type")),
            model_id=str(meta.get("model_id")),
        )
        self._log(task, result)
        return result

    def _touches_private(
        self, private: PrivateFiles, root: Path, task: Task, since: str
    ) -> bool:
        """Whether the change has to do with a file that stays here, also one that it deleted.

        What a free model has made itself is known to the free models already. What a senior or a
        program made, and what was there before, follows the rule as everywhere.
        """
        wish = wish_of(task)
        listed = run_git(str(root), "diff", "--name-status", "--no-renames", since, check=False)
        rows = [line.partition("\t") for line in listed.stdout.splitlines() if "\t" in line]
        if any(private.stays(name) for _state, _tab, name in rows):
            return True
        text = task.role_required in {"maker", "general_inference_worker"}  # As in ``_work``.
        text = text or not contract_of(task).about_code
        made = self._made_by_workers(task)
        others = [name for state, _tab, name in rows if state != "A" or name not in made]
        return text and any(not may_be_shown(name, wish) for name in others)

    def _made_by_workers(self, task: Task) -> set[str]:
        row = (
            self.db.query(Artifact)
            .filter_by(task_id=task.id, artifact_type=WORKER_PATCH)
            .order_by(Artifact.created_at.desc())
            .first()
        )
        try:
            text = Path(row.file_path or "").read_text(encoding="utf-8") if row else "{}"
            patch = read_patch(json.loads(text))
        except (OSError, ValueError):
            return set()
        return {edit.path for edit in patch.edits} if patch is not None else set()

    async def _work(self, project: Project, task: Task, draft: bool) -> DelegatedStepResult:
        if draft and requested_correction(self.db, task) is not None:
            return await self._correct(project, task)
        files = find_relevant_files(Path(project.root_path), task.description)
        sources = Sources()
        contract = contract_of(task)
        if contract.plane is Plane.RESEARCH:
            question = task.description.rsplit("Objective:", 1)[-1].strip()
            access = self.research or ResearchAccess(self.db, resources=self.pool.resources)
            sources = await access.gather(question, project_id=project.id)
        general = task.role_required in {"maker", "general_inference_worker"}
        if general or not contract.about_code:
            files = [name for name in files if may_be_shown(name, task.description)]
        if general and not draft:
            shown = fact_files(Path(project.root_path), wish=task.description, limit=8)
            files = list(dict.fromkeys([*files[:6], *shown]))[:8]
            if not files and ":look]" in task.name:
                return self._nothing_there(project, task)
        if not files and not sources.items and not general and not (draft and self._parts_of(task)):
            # Without a file to read, a small model can only invent an answer.
            return DelegatedStepResult(
                status="escalated", reason="No file in this project matches the task."
            )
        answer = PATCH_ANSWER_TOKENS if draft else MAX_OUTPUT_TOKENS
        budget = self._input_budget(answer)
        if budget is None:
            return DelegatedStepResult(
                status="escalated",
                reason="No free model that suits this step is set up." + self._unconfirmed(),
            )
        if contract.senior_oversight and not draft and not contract.judged_later:
            # The planner sends no such step here. If one comes, no model may finish it.
            return DelegatedStepResult(status="escalated", reason="A senior agent has to do this.")
        parts = self._parts_of(task) if draft else []
        if parts and (
            len(parts) > 1 or not contract.about_code or task.role_required == "maker"
        ):
            return await self._work_in_parts(project, task, parts, budget)
        # A senior that has read a private file can have written about it into its plan.
        plan = self._earlier_results(task)
        about = PrivateFiles.of(self.db, task).in_work(plan) if plan else None
        if about is not None:
            why = f"The plan may repeat {about}, which stays here."
            if draft:
                return self._escalate(task, why, True)
            return DelegatedStepResult(status="escalated", reason=why)
        if not draft:
            self._start(task)
        try:
            service = DelegationService(
                self.db, worker_pool=self.pool, max_children_per_task=MAX_JOBS_OF_A_STEP
            )
            outcome = await service.delegate_and_execute(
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
        if draft:
            output = json.dumps(structured, ensure_ascii=False)
        elif isinstance(structured, dict) and isinstance(structured.get("quotes"), list):
            output += "".join(f"\n{q['path']}: `{q['code']}`" for q in structured["quotes"])
        self._save(project, task, output, WORKER_PATCH if draft else "worker_result", meta)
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

    def _parts_of(self, task: Task) -> list[Part]:
        """What the lead divided, or the one result that a small task has."""
        # First the tree: it has what AgentOS added to the plan, such as a test for each rule.
        tree = tree_of(self.db, task) if task.role_required == "maker" else None
        if tree is not None and tree.parts:
            return tree.parts
        return planned_parts(self.db, task)

    def _nothing_there(self, project: Project, task: Task) -> DelegatedStepResult:
        """An empty folder is a fact. No model has to be asked about it."""
        said = "The folder holds no text that the result has to agree with."
        self._start(task)
        meta: dict[str, object] = {"provider_type": "agentos", "model_id": "no model"}
        self._save(project, task, said, "worker_result", meta)
        self._move(task, TaskStatus.VERIFYING, TaskStatus.COMPLETED)
        task.completed_at = datetime.now(UTC)
        self.db.commit()
        return DelegatedStepResult(
            status="completed", output=said, provider_type="agentos", model_id="no model"
        )

    async def _work_in_parts(
        self, project: Project, task: Task, parts: list[Part], budget: int
    ) -> DelegatedStepResult:
        """Give each part to a free model of its own, as many at once as may run."""
        tree = tree_of(self.db, task)
        made = await TreeWork(self, project, task, parts, budget, tree).run(NEXT_MINUTE)
        if not made.edits:
            return self._escalate(task, "No free model could do a part of it.", True)
        whole = {
            "summary": "",
            "edits": [edit.model_dump() for edit in made.edits],
            "parts": made.parts,
            "missing": made.missing,
            "why": made.why,
            "measured": made.measured,
            "open": made.open_points,
            "proven": made.proven,
            "others": made.others,
        }
        models = ", ".join(sorted({str(item["model_id"]) for item in made.parts}))
        meta: dict[str, object] = {"provider_type": "several", "model_id": models}
        self._save(project, task, json.dumps(whole, ensure_ascii=False), WORKER_PATCH, meta)
        titles = {part.title for part in parts}
        result = DelegatedStepResult(
            status="drafted",
            provider_type="several",
            model_id=models,
            total_tokens=made.tokens or None,
            problems=[
                f"Not done by a free model: {name}, {made.why.get(name, 'no usable answer')}"
                for name in made.missing
                if name in titles
            ],
        )
        self._log(task, result)
        return result

    async def mend(
        self, project: Project, task: Task, name: str, text: str, points: list[str]
    ) -> str | None:
        """One file of a step again, with what is wrong with it. ``None`` if nobody could."""
        budget = self._input_budget(PATCH_ANSWER_TOKENS)
        if budget is None:
            return None
        work = TreeWork(self, project, task, [], budget, tree_of(self.db, task))
        return await work.repair(name, text, points, avoid=self._repaired_by(task, name))

    async def see_photos(
        self, project: Project, task: Task, names: list[str],
        tell: Callable[[str], None] = lambda _text: None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        """What is in these photos of the person, and why some could not be seen.

        The caller has asked the person. One photo for each request: with several, a small model
        mixes them up.
        """
        found: dict[str, str] = {}
        left: dict[str, str] = {}
        root = Path(project.root_path)
        for number, name in enumerate(names, 1):
            tell(f"A free model looks at {name} ({number} of {len(names)}). Ctrl+C stops that.")
            try:
                photo = await asyncio.to_thread(read_photo, root, name)
            except (PictureError, OSError) as exc:
                left[name] = str(exc) if isinstance(exc, PictureError) else "it cannot be read"
                continue
            asked = self.pool.execute_routed(
                requirement=RoutingRequirement(
                    task_id=task.id, task_type="general_reasoning", max_output_tokens=1200,
                    think_little=True, timeout_seconds=45.0, budget_policy=BudgetPolicy.FREE_ONLY,
                    mode=self.routing_mode,
                ),
                messages=[ChatMessage(role="user", content=SAYS, pictures=[photo])],
                request_id=f"photo-{task.id[:12]}-{uuid.uuid4().hex[:8]}",
            )  # fmt: skip
            note_sent(self.db, task, {name: photo}, who_sees(self.db))  # Also without an answer.
            try:
                reply, _route = await asyncio.wait_for(asked, 60.0)
            except (NoEligibleModelError, InferenceError, TimeoutError):
                left[name] = "no free model that sees pictures has answered"
                continue
            if is_no_answer(reply.content):
                left[name] = "the free model said nothing about it"
                continue
            found[name] = reply.content.strip()
            keep_notes(self.db, task, {name: found[name]})  # At once: a stop does not lose it.
        return found, left

    async def last_look(
        self, project: Project, task: Task, contents: dict[str, str],
        pictures: dict[str, Picture] | None = None, by_scripts: dict[str, set[str]] | None = None,
    ) -> Looked:  # fmt: skip
        """What a free model misses in the result, after the lead. Nobody changes it for that."""
        tree = tree_of(self.db, task)
        if tree is None and not pictures:
            return Looked(heard=True)
        work = TreeWork(self, project, task, [], 0, tree)
        work.by_scripts = by_scripts or {}
        with suppress(OSError, ValueError, AttributeError):
            patch = newest_patch(self.db, task)
            parts = json.loads(Path(patch.file_path).read_text(encoding="utf-8")).get("parts")
            for part in parts or []:  # Who wrote it does not judge it.
                author = str(part.get("provider_type")), str(part.get("model_id"))
                work.authors |= dict.fromkeys(part.get("files") or [], author)
        if pictures or tree is None:
            return await work.look_at(tree, pictures or {})
        return await work.last_look(tree, contents)

    def _repaired_by(self, task: Task, name: str) -> list[tuple[str, str]]:
        """Who tried it before. Another model has other ideas."""
        rows = (
            self.db.query(Artifact.metadata_json)
            .join(Task, Task.id == Artifact.task_id)
            .filter(
                Task.parent_task_id == task.id,
                Task.name.startswith(f"{task.name}: repair {name} (", autoescape=True),
                Artifact.artifact_type == "delegation_result",
            )
        )
        found = [((facts or {}).get("provider_type"), facts.get("model_id")) for (facts,) in rows]
        return [(str(provider), str(model)) for provider, model in found if provider and model]

    def hints(self, task: Task, files: list[str], wish: str = "") -> str:
        """What free models did wrong before in such work, so that no senior pays for it again."""
        fitting = lessons_for(self.db, task.project_id, files, f"{task.description}\n{wish}")
        self.given |= {row.id for row in fitting}
        return as_hints(fitting)

    async def _ask_what_it_teaches(self, task: Task, question: dict[str, Any]) -> object:
        if PrivateFiles.of(self.db, task).in_packet(question) is not None:
            return {}  # As if nothing could be learned from it.
        asked = self.pool.execute_routed(
            requirement=RoutingRequirement(
                task_id=task.id,
                task_type="general_reasoning",
                max_output_tokens=1200,
                think_little=True,
                timeout_seconds=LEARN_SECONDS,
                privacy=PrivacyPolicy.LOCAL_PREFERRED,
                budget_policy=BudgetPolicy.FREE_ONLY,
                mode=self.routing_mode,
            ),
            messages=[
                ChatMessage(role="system", content="You learn from corrections. Reply with JSON."),
                ChatMessage(
                    role="user",
                    content=json.dumps(SecretRedactor().redact_value(question), ensure_ascii=False),
                ),
            ],
            response_format=LESSONS_SCHEMA,
            request_id=f"learn-{task.id[:12]}-{uuid.uuid4().hex[:8]}",
        )
        reply, _route = await asyncio.wait_for(asked, LEARN_SECONDS)
        return extract_json_object(reply.content, existing=reply.structured_output)

    MAKE = MAKE_TASK

    is_busy = staticmethod(_is_busy)

    def jobs_of(self, task: Task) -> int:
        self.db.commit()
        return self.db.query(Task).filter(Task.parent_task_id == task.id).count()

    def found_before(self, task: Task) -> str:
        """What the first step of the same objective found, such as facts from the web."""
        look = (
            self.db.query(Task)
            .filter(Task.parent_task_id == task.parent_task_id, Task.name.like("%:look]%"))
            .first()
        )
        row = (
            self.db.query(Artifact)
            .filter(Artifact.task_id == look.id, Artifact.artifact_type == "worker_result")
            .order_by(Artifact.created_at.desc())
            .first()
            if look is not None
            else None
        )
        try:
            return Path(row.file_path).read_text(encoding="utf-8") if row and row.file_path else ""
        except (OSError, UnicodeDecodeError):
            return ""

    @staticmethod
    def how_it_runs(
        project: Project | None, tree: Tree | None, files: list[str]
    ) -> tuple[str, Path | None]:
        """What someone who writes a script has to know about the Python that runs it."""
        runs, python = "", None
        for program in tree.outcome.programs if tree is not None else []:
            if any(name in program.argv for name in files):
                runs += f"\nIt is run in the project folder as: {program}"
                runs += f" (reads {', '.join(program.needs)})" if program.needs else ""
                assert tree is not None
                wanted = [c for c in tree.outcome.conditions if c.file in program.creates]
                if wanted:
                    # Whoever writes the script decides about this, so they have to know it.
                    listed = "\n".join(f"- {item}" for item in wanted)
                    runs += f"\nThis is measured about what it makes:\n{listed}"
                python = python_of(program.argv[0])
        if python is None or project is None:
            return runs, python
        has = packages_of(python)
        runs += f"\nOf other packages this Python has only: {', '.join(has) or 'none'}."
        if shutil.which("ffmpeg", path=SAFE_PATH) is None:
            runs += " The program ffmpeg is not installed"
            runs += (
                "; imageio_ffmpeg.get_ffmpeg_exe() gives the path of one."
                if any(item.startswith("imageio_ffmpeg") for item in has)
                else "."
            )
        runs += " It has no network and can write only in the project folder."
        return runs + changed_since(has), python

    def _part_request(
        self,
        task: Task,
        part: Part,
        parts: list[Part],
        written: dict[str, str],
        budget: int,
        *,
        tree: Tree | None = None,
        draft: int = 0,
        avoid: list[tuple[str, str]] | None = None,
    ) -> DelegationRequest:
        contract = contract_of(task)
        title = f"{task.name}: {part.title}" + (f" (draft {draft + 1})" if draft else "")
        # A run that was stopped may have asked for the same part before.
        earlier = self.db.query(Task.name).filter(Task.parent_task_id == task.id).all()
        tries = sum(name == title or name.startswith(f"{title} (try ") for (name,) in earlier)
        private = PrivateFiles.of(self.db, task)
        listed = [f"- {item.title}: {', '.join(item.files)}" for item in parts]
        everyone = "\n".join(line for line in listed if private.in_work(line) is None)
        needed = {name for item in parts if item.title in part.after for name in item.files}
        shown = "\n\n".join(
            f"--- {name} ---\n{text}" for name, text in written.items() if name in needed
        )
        tests = all("test" in name for name in part.files)
        project = self.db.get(Project, task.project_id)
        checks = about_checks(self.db, project.root_path) if project is not None else ""
        context = f"Files of other parts that yours works with:\n{shown}" if shown else ""
        conditions, files = [], list(part.files)
        if tree is not None and project is not None:
            conditions = [item for item in tree.outcome.conditions if item.file in part.files]
            wish = f"{task.description}\n{part.job}\n{' '.join(part.files)}"
            shown_too = fact_files(Path(project.root_path), wish=wish, limit=5)
            files += [name for name in shown_too if name not in files]
            # A plan can name what it likes. What sounds private needs the words of the person.
            files = [name for name in files if not private.stays(name)]
            if found := self.found_before(task):
                context += f"\n\nWhat was found before:\n{found[:4000]}"
            if before := asked_before(self.db, task):
                context += f"\n\n{STILL_HOLDS}:\n{before}"
        if hints := self.hints(task, part.files, part.job):
            context += f"\n\n{hints}"
        code = any(is_code(name) or name.endswith(".toml") for name in part.files)
        runs, python = self.how_it_runs(project, tree, part.files) if code else ("", None)
        others = f"Others write the rest at the same time. All parts:\n{everyone}"
        limits = "\n".join(f"- {with_target(item)}" for item in conditions)
        return DelegationRequest(
            parent_task_id=task.id,
            title=f"{title} (try {tries + 1})" if tries else title,
            description=(
                f"{part.job}\nWrite only: {', '.join(part.files)}\n"
                + (others if len(parts) > 1 or tree is None else "")
                + (f"\nThis is measured afterwards:\n{limits}" if limits else "")
                + (f"\n{checks}" if tests and checks else "")
                + runs
                + about_files(part.files)
                + (PATCH_TASK if code or tree is None else MAKE_TASK)
            ),
            task_type="test_generation"
            if tests
            else "code_generation"
            if code
            else contract.task_type,
            complexity=contract.complexity,
            relevant_files=files,
            conditions=conditions,
            avoid=avoid or [],
            runs_with=str(python) if python is not None else None,
            supplied_context=context.strip() or None,
            required_capabilities=[c for c in contract.capabilities if c not in DONE_BY_AGENTOS],
            is_draft=True,
            is_patch=True,
            only_files=part.files,
            # There is nothing to copy from, so each file comes as a whole.
            as_files=project is not None
            and not any((Path(project.root_path) / name).exists() for name in part.files),
            max_quality_retries=2,
            max_input_tokens=min(budget, contract.context_budget_tokens),
            max_output_tokens=PATCH_ANSWER_TOKENS,
            privacy=PrivacyPolicy.LOCAL_PREFERRED,
            budget_policy=BudgetPolicy.FREE_ONLY,
            routing_mode=self.routing_mode,
        )

    @staticmethod
    def _question(task: Task) -> str:
        """What the answer has to respond to."""
        does, _, objective = task.description.rpartition("\nObjective:")
        only_a_question = task.name.startswith(_PLAIN_QUESTIONS) or not does
        # In a larger plan the step has a question of its own, such as what could break.
        return objective.strip() if only_a_question else f"{does.strip()} (for: {objective})"

    def _request(
        self, task: Task, draft: bool, files: list[str], budget: int, sources: Sources
    ) -> DelegationRequest:
        contract = contract_of(task)
        criterion = DRAFT_CRITERION if draft else TEXT_CRITERION
        description = task.description
        if draft:
            description += PATCH_TASK
        # What later steps build on has to be shown in the code. A question of the person may be
        # about something that no single line shows.
        explains = not draft and contract.task_type == "code_explanation"
        must_quote = explains and not task.name.startswith(_PLAIN_QUESTIONS)
        # "What makes a good hook?" is about the world, not about a file of this project.
        about_files = not task.name.startswith("[general_question:")
        if not about_files:
            description += "\nIf the files do not hold the answer, say what is generally known."
        attempts = self.db.query(Task).filter(Task.parent_task_id == task.id).count()
        suffix = f" (attempt {attempts + 1})" if attempts else ""
        known = [self._earlier_results(task), self.hints(task, files) if draft else None]
        return DelegationRequest(
            parent_task_id=task.id,
            title=f"{task.name}{suffix}",
            description=description,
            task_type=contract.task_type,
            complexity=contract.complexity,
            acceptance_criteria=[criterion] if about_files else [],
            relevant_files=files,
            supplied_context="\n\n".join(item for item in known if item) or None,
            must_use_files=about_files,
            # A change gets the whole files. Look-ups would only use up the few free requests.
            may_look_up=bool(contract.tools) and not draft,
            max_quality_retries=2 if draft else 1,
            tools=contract.tools,
            # Files are read and written by AgentOS, so no model needs those abilities.
            required_capabilities=[c for c in contract.capabilities if c not in DONE_BY_AGENTOS],
            sources=[item.model_dump(exclude={"found_by"}) for item in sources.items],
            known_files_only=not draft and about_files,
            is_draft=draft,
            is_patch=draft,
            must_quote=must_quote,
            question=None if draft else self._question(task),
            max_input_tokens=min(budget, contract.context_budget_tokens),
            max_output_tokens=PATCH_ANSWER_TOKENS if draft else MAX_OUTPUT_TOKENS,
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

    def _input_budget(self, answer_tokens: int) -> int | None:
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
            reserve = max(answer_tokens, min(2048, max(512, (window + 4) // 5)))
            # A prompt over the per-request limit would be refused for every model.
            window = min(window, self.pool.config.paid_api_usage.per_request_max_tokens)
            rooms.append(window - reserve)
        return min(MAX_INPUT_TOKENS, max(rooms)) if rooms and max(rooms) >= 1024 else None

    def _earlier_results(self, task: Task) -> str | None:
        """What the steps before this one found, such as the senior's plan."""
        texts = [without_parts(text)[:4000] for text in self._results_before(task)]
        return "\n\n".join(texts) or None

    def _results_before(self, task: Task) -> list[str]:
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
                    texts.append(Path(artifact.file_path).read_text(encoding="utf-8"))
                except OSError:
                    continue
        return texts

    def has_draft(self, task: Task) -> bool:
        return newest_patch(self.db, task) is not None

    def _start(self, task: Task) -> None:
        """Take the step. Another window can ask for the same one at the same moment."""
        owner = process_token()
        with alone(self.db):
            self.db.refresh(task)
            if task.status == TaskStatus.RUNNING.value:
                raise ChangedElsewhereError("Another window is working on this step right now.")
            ladder = [
                TaskStatus.PLANNED,
                TaskStatus.READY,
                TaskStatus.QUEUED,
                TaskStatus.ASSIGNED,
                TaskStatus.STARTING,
                TaskStatus.RUNNING,
            ]
            position = next((i + 1 for i, s in enumerate(ladder) if s.value == task.status), 0)
            for target in ladder[position:]:
                transition_task(task.status, target)
                task.status = target.value
            task.started_at = task.started_at or datetime.now(UTC)
            self.db.add(
                TaskCheckpoint(
                    task_id=task.id, checkpoint_type="started", payload_json={"owner": owner}
                )
            )

    def _move(self, task: Task, *targets: TaskStatus) -> None:
        move(self.db, task, *targets)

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
                    # To see later whether they helped.
                    **({"lessons": sorted(self.given)} if self.given else {}),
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
