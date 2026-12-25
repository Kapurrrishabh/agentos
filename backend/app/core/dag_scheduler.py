from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.core.alone import move, set_status
from app.core.dependents import blocked_by, settle_dependents
from app.core.liveness import process_token
from app.core.process_manager import ProviderProcessManager
from app.core.task_state import TRANSITIONS, transition_task
from app.database.models import (
    IntegrationProposal,
    ProposalStatus,
    Provider,
    Task,
    TaskCheckpoint,
    TaskDependency,
    TaskStatus,
    Workspace,
)
from app.security.redaction import SecretRedactor
from app.services.task_dispatch_service import (
    NoEligibleProviderError,
    NoWorkspaceChangesError,
    PermissionApprover,
    TaskDispatchService,
)
from app.services.workspace_service import WorkspaceDependencyMergeError, WorkspaceService

TaskExecutor = Callable[[Task, Provider], Awaitable[str]]

# The root task of a workflow run. It groups the steps and is never executed itself.
OBJECTIVE_ROLE = "objective"

# How often a running DAG checks whether another process cancelled or paused one of its tasks.
STATUS_POLL_SECONDS = 0.5


def _cause_in_words(task: Task, cause: Task) -> str:
    """Why a step waits, and the command that helps."""
    if cause.status == TaskStatus.CANCELLED.value:
        return f"{task.error_message}. Have it planned another way: `agentos tasks replan " \
            f"{cause.id[:8]}`"
    return f"{task.error_message}. Try that step again: `agentos tasks retry {cause.id[:8]}`"


def _why_no_retry(task: Task, cause: Task | None = None) -> str:
    """Only failed and paused tasks start over. Say what to do with any other one."""
    if cause is not None:
        return f"Task cannot be retried from {task.status}. {_cause_in_words(task, cause)}"
    reasons = {
        TaskStatus.VERIFYING.value: "Its change waits for your decision. See it with "
        "`agentos integration proposals`",
        TaskStatus.RUNNING.value: "It is running now",
        TaskStatus.QUEUED.value: "It is about to start",
        TaskStatus.READY.value: "It has not run yet. Start it with `agentos tasks execute`",
        TaskStatus.PLANNED.value: "It waits for earlier steps",
        TaskStatus.BLOCKED.value: "It waits for earlier steps",
        TaskStatus.COMPLETED.value: "It is done",
        TaskStatus.CANCELLED.value: "It was cancelled. Plan the work again",
        TaskStatus.INTERRUPTED.value: "Continue it with `agentos tasks resume`",
    }
    why = reasons.get(task.status, "Only a failed or paused task can be retried")
    return f"Task cannot be retried from {task.status}. {why}."


class CycleDetectedError(ValueError):
    pass


def oldest_first(task: Task) -> tuple[datetime, str]:
    """Sort key for tasks. SQLite returns UTC times without a zone, new objects still have one."""
    return task.created_at.replace(tzinfo=None), task.id


class DAGScheduler:
    def __init__(
        self,
        db: Session,
        max_concurrency: int | None = None,
        executor: TaskExecutor | None = None,
        provider_types: set[str] | None = None,
        permission_approver: PermissionApprover | None = None,
        max_retries: int | None = None,
        allow_copilot_workspace_writes: bool = False,
    ) -> None:
        settings = get_settings()
        self.db = db
        self.max_concurrency = max(1, max_concurrency or settings.max_global_concurrency)
        self.max_retries = settings.max_retries if max_retries is None else max_retries
        self.executor = executor
        self.provider_types = provider_types
        self.dispatcher = TaskDispatchService(
            db,
            provider_types=provider_types,
            permission_approver=permission_approver,
            allow_copilot_workspace_writes=allow_copilot_workspace_writes,
        )
        self.workspace_service = WorkspaceService(db)
        self.process_manager = ProviderProcessManager(max_concurrency=self.max_concurrency)
        self._permission_approver = permission_approver
        self._allow_copilot_workspace_writes = allow_copilot_workspace_writes
        self._stop_as: dict[str, TaskStatus] = {}

    def _task_scheduler(self, session: Session) -> DAGScheduler:
        """Return a copy of this scheduler that works on its own database session.

        Concurrent tasks must not share a session: one task's failed write would roll back or
        poison the work of all the others.
        """
        scoped = DAGScheduler(
            session,
            max_concurrency=self.max_concurrency,
            executor=self.executor,
            provider_types=self.provider_types,
            permission_approver=self._permission_approver,
            max_retries=self.max_retries,
            allow_copilot_workspace_writes=self._allow_copilot_workspace_writes,
        )
        scoped.process_manager = self.process_manager
        scoped.dispatcher._adapters = self.dispatcher._adapters
        scoped._stop_as = self._stop_as
        return scoped

    async def _run_in_own_session(self, task_id: str) -> str:
        factory = sessionmaker(
            bind=self.db.get_bind(),
            class_=type(self.db),
            autoflush=False,
            expire_on_commit=False,
        )
        with factory() as session:
            scoped = self._task_scheduler(session)
            task = session.get(Task, task_id)
            if task is None:
                return ""
            try:
                return await scoped._execute_task(task)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A defect in one task must not stop the others or leave it RUNNING.
                session.rollback()
                scoped._force_failed(task_id, exc)
                return ""

    def _force_failed(self, task_id: str, exc: Exception) -> None:
        task = self.db.get(Task, task_id, populate_existing=True)
        if task is None or TaskStatus.FAILED not in TRANSITIONS[TaskStatus(task.status)]:
            return
        task.status = TaskStatus.FAILED.value
        task.error_message = SecretRedactor().redact_text(f"{type(exc).__name__}: {exc}")
        self.db.commit()
        self.checkpoint(task, "failed", {"error": task.error_message})

    def _stop_execution(self, task_id: str, status: TaskStatus) -> None:
        """Stop a task running in this process, with or without an active event loop."""
        self._stop_as[task_id] = status
        execution = self.process_manager.executions.get(task_id)
        if execution is not None and not execution.task.done():
            loop = execution.task.get_loop()
            if loop.is_running():
                loop.call_soon_threadsafe(execution.task.cancel)

    def validate_project_graph(self, project_id: str) -> None:
        tasks = self.db.query(Task).filter(Task.project_id == project_id).all()
        task_ids = {task.id for task in tasks}
        graph: dict[str, set[str]] = {task_id: set() for task_id in task_ids}
        for dependency in (
            self.db.query(TaskDependency)
            .join(Task, TaskDependency.task_id == Task.id)
            .filter(Task.project_id == project_id)
            .all()
        ):
            if dependency.task_id not in task_ids or dependency.depends_on_task_id not in task_ids:
                raise CycleDetectedError("Dependency references a task outside the project graph")
            graph[dependency.task_id].add(dependency.depends_on_task_id)

        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(task_id: str) -> None:
            if task_id in visiting:
                raise CycleDetectedError("Circular task dependency detected")
            if task_id in visited:
                return
            visiting.add(task_id)
            for dependency in graph[task_id]:
                visit(dependency)
            visiting.remove(task_id)
            visited.add(task_id)

        for task_id in graph:
            visit(task_id)

    def _dependencies(self, task: Task) -> list[TaskDependency]:
        return self.db.query(TaskDependency).filter(TaskDependency.task_id == task.id).all()

    def _dependencies_complete(self, task: Task) -> bool:
        for dependency in self._dependencies(task):
            parent = self.db.get(Task, dependency.depends_on_task_id)
            if parent is None:
                return False
            if parent.status == TaskStatus.COMPLETED.value:
                continue
            # A review is worth most before the merge, so it need not wait for it.
            from app.core.roles import REVIEWER_ROLES
            from app.services.companion_steps import change_under_review

            if task.role_required not in REVIEWER_ROLES or not change_under_review(self.db, parent):
                return False
        return True

    def get_ready_tasks(self, project_id: str) -> list[Task]:
        tasks = self.db.query(Task).filter(Task.project_id == project_id).all()
        ready: list[Task] = []
        for task in tasks:
            if task.role_required == OBJECTIVE_ROLE:
                continue
            if task.status in {
                TaskStatus.CREATED.value,
                TaskStatus.PLANNED.value,
                TaskStatus.READY.value,
                TaskStatus.QUEUED.value,
            } and self._dependencies_complete(task):
                ready.append(task)
        return sorted(ready, key=lambda item: (-item.priority, *oldest_first(item)))

    def graph_rows(self, project_id: str) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        tasks = self.db.query(Task).filter(Task.project_id == project_id).all()
        for task in sorted(tasks, key=oldest_first):
            dependencies = [
                dependency.depends_on_task_id for dependency in self._dependencies(task)
            ]
            rows.append({"task": task, "depends_on": dependencies})
        return rows

    def checkpoint(
        self, task: Task, checkpoint_type: str, payload: dict[str, object]
    ) -> TaskCheckpoint:
        checkpoint = TaskCheckpoint(
            task_id=task.id, checkpoint_type=checkpoint_type, payload_json=payload
        )
        self.db.add(checkpoint)
        self.db.commit()
        self.db.refresh(checkpoint)
        return checkpoint

    def _as_it_is(self, task_id: str) -> Task:
        """The step as it is now. A window that was open for long remembers something else."""
        self.db.commit()
        task = self.db.get(Task, task_id, populate_existing=True)
        if task is None:
            raise ValueError("Task not found")
        return task

    def pause(self, task_id: str) -> Task:
        task = self._as_it_is(task_id)
        if task.status not in {TaskStatus.RUNNING.value, TaskStatus.BLOCKED.value}:
            raise ValueError(f"Task cannot be paused from {task.status}")
        move(self.db, task, TaskStatus.PAUSED)
        self._stop_execution(task_id, TaskStatus.PAUSED)
        self.checkpoint(task, "paused", {"paused_at": datetime.now(UTC).isoformat()})
        self.db.refresh(task)
        return task

    def cancel(self, task_id: str) -> Task:
        task = self._as_it_is(task_id)
        if task.status == TaskStatus.COMPLETED.value:
            raise ValueError("Completed task cannot be cancelled")
        changes = self.db.query(IntegrationProposal).filter_by(task_id=task.id)
        if changes.filter_by(status=ProposalStatus.MERGE_IN_PROGRESS.value).count():
            raise ValueError("The change of this task is being merged now. Try again after that")
        try:
            transition_task(task.status, TaskStatus.CANCELLED)
        except Exception:
            if task.status not in {
                TaskStatus.CREATED.value,
                TaskStatus.PLANNED.value,
                TaskStatus.READY.value,
                TaskStatus.QUEUED.value,
                TaskStatus.ASSIGNED.value,
                TaskStatus.STARTING.value,
            }:
                raise
        set_status(self.db, task, TaskStatus.CANCELLED.value, seen=task.status)
        self._stop_execution(task_id, TaskStatus.CANCELLED)
        self._give_up_change(task)
        self.checkpoint(task, "cancelled", {"cancelled_at": datetime.now(UTC).isoformat()})
        settle_dependents(self.db, task.project_id)
        self.db.refresh(task)
        return task

    def _give_up_change(self, task: Task) -> None:
        """Free the files that ``task`` had reserved, and close its change. The branch stays."""
        from app.workspaces.ownership import FileOwnershipManager
        from app.workspaces.proposals import PROPOSAL_TRANSITIONS, IntegrationProposalService

        proposals = IntegrationProposalService(self.db)
        for change in self.db.query(IntegrationProposal).filter_by(task_id=task.id).all():
            if ProposalStatus.CANCELLED in PROPOSAL_TRANSITIONS[ProposalStatus(change.status)]:
                proposals.cancel(change.id, reason="Its task was cancelled")
        if task.workspace_id:
            FileOwnershipManager(self.db).release_workspace(task.workspace_id, actor_id="agentos")

    def resume(self, task_id: str) -> Task:
        task = self._as_it_is(task_id)
        if task.status != TaskStatus.PAUSED.value:
            cause = blocked_by(self.db, task)
            why = f". {_cause_in_words(task, cause)}" if cause is not None else ""
            raise ValueError(f"Task cannot be resumed from {task.status}{why}")
        ready = self._dependencies_complete(task)
        move(self.db, task, TaskStatus.READY if ready else TaskStatus.BLOCKED)
        self.checkpoint(task, "resumed", {"resumed_at": datetime.now(UTC).isoformat()})
        self.db.refresh(task)
        return task

    def retry(self, task_id: str) -> Task:
        task = self._as_it_is(task_id)
        if task.status not in {
            TaskStatus.FAILED.value,
            TaskStatus.PAUSED.value,
        }:
            raise ValueError(_why_no_retry(task, blocked_by(self.db, task)))
        move(
            self.db,
            task,
            TaskStatus.RETRY_PENDING,
            TaskStatus.QUEUED,
            retry_count=task.retry_count + 1,
            error_message=None,
        )
        self.checkpoint(task, "retry", {"retry_count": task.retry_count})
        settle_dependents(self.db, task.project_id)
        self.db.refresh(task)
        return task

    def _select_provider(self) -> Provider:
        query = self.db.query(Provider).filter(Provider.enabled.is_(True))
        if self.provider_types is not None:
            query = query.filter(Provider.provider_type.in_(self.provider_types))
        provider = query.order_by(Provider.provider_type.asc(), Provider.id.asc()).first()
        if provider is None:
            raise RuntimeError("No enabled provider is configured")
        return provider

    async def _execute_task(self, task: Task) -> str:
        try:
            if self.executor is not None:
                provider = self._select_provider()
            else:
                provider = await self.dispatcher.select_provider(task)
        except NoEligibleProviderError as exc:
            task.status = TaskStatus.FAILED.value
            task.error_message = str(exc)
            self.db.commit()
            self.checkpoint(task, "provider_unavailable", {"error": str(exc)})
            return ""
        task.assigned_provider_id = provider.id
        if task.status in {
            TaskStatus.CREATED.value,
            TaskStatus.PLANNED.value,
            TaskStatus.READY.value,
        }:
            if task.status == TaskStatus.CREATED.value:
                transition_task(task.status, TaskStatus.PLANNED)
                task.status = TaskStatus.PLANNED.value
            if task.status != TaskStatus.READY.value:
                transition_task(task.status, TaskStatus.READY)
                task.status = TaskStatus.READY.value
            transition_task(task.status, TaskStatus.QUEUED)
            task.status = TaskStatus.QUEUED.value
        elif task.status == TaskStatus.RETRY_PENDING.value:
            transition_task(task.status, TaskStatus.QUEUED)
            task.status = TaskStatus.QUEUED.value
        elif task.status != TaskStatus.QUEUED.value:
            raise ValueError(f"Task cannot execute from {task.status}")
        transition_task(task.status, TaskStatus.ASSIGNED)
        task.status = TaskStatus.ASSIGNED.value
        transition_task(task.status, TaskStatus.STARTING)
        task.status = TaskStatus.STARTING.value
        transition_task(task.status, TaskStatus.RUNNING)
        task.status = TaskStatus.RUNNING.value
        task.started_at = task.started_at or datetime.now(UTC)
        self.db.commit()
        self.checkpoint(
            task, "started", {"provider": provider.provider_type, "owner": process_token()}
        )

        executor = self.executor or self.dispatcher.dispatch

        async def execute() -> str:
            return await executor(task, provider)

        try:
            result = await self.process_manager.execute(task.id, provider.provider_type, execute())
        except asyncio.CancelledError:
            requested = self._stop_as.pop(task.id, None)
            self.db.refresh(task)
            if requested is not None:
                # Only this task was stopped; whoever asked has already recorded the state.
                if task.status == TaskStatus.RUNNING.value:
                    transition_task(task.status, requested)
                    task.status = requested.value
                    self.db.commit()
                return ""
            if task.status == TaskStatus.RUNNING.value:
                transition_task(task.status, TaskStatus.INTERRUPTED)
                task.status = TaskStatus.INTERRUPTED.value
                task.error_message = "Interrupted before it finished; resume it to continue"
                self.db.commit()
                self.checkpoint(task, "interrupted", {})
            raise
        except Exception as exc:
            self.db.rollback()
            self.db.refresh(task)
            if task.status != TaskStatus.RUNNING.value:
                return ""
            if task.workspace_id:
                workspace = self.db.get(Workspace, task.workspace_id)
                if workspace is not None:
                    self.workspace_service.preserve_failed_changes(workspace)
            task.retry_count += 1
            task.error_message = SecretRedactor().redact_text(str(exc))
            transition_task(task.status, TaskStatus.FAILED)
            task.status = TaskStatus.FAILED.value
            self.db.commit()
            self.checkpoint(
                task, "failed", {"error": task.error_message, "retry_count": task.retry_count}
            )
            if task.retry_count <= self.max_retries and not isinstance(
                exc, (NoWorkspaceChangesError, WorkspaceDependencyMergeError)
            ):
                transition_task(task.status, TaskStatus.RETRY_PENDING)
                task.status = TaskStatus.RETRY_PENDING.value
                transition_task(task.status, TaskStatus.QUEUED)
                task.status = TaskStatus.QUEUED.value
                task.error_message = None
                self.db.commit()
            return ""

        self.db.refresh(task)
        if task.status != TaskStatus.RUNNING.value:
            # Cancelled or paused elsewhere while it was finishing. That decision stands.
            return ""
        transition_task(task.status, TaskStatus.COMPLETED)
        task.status = TaskStatus.COMPLETED.value
        task.completed_at = datetime.now(UTC)
        task.error_message = None
        self.db.commit()
        self.checkpoint(task, "completed", {"output_length": len(result)})
        return result

    async def run(self, project_id: str) -> list[str]:
        self.validate_project_graph(project_id)
        pending: dict[asyncio.Task[str], str] = {}
        scheduled_task_ids: set[str] = set()
        results: list[str] = []
        try:
            return await self._run_until_idle(project_id, pending, scheduled_task_ids, results)
        finally:
            # Interrupted from outside: stop every task and let each one record its own state.
            for execution in pending:
                execution.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
                self.db.expire_all()

    async def _run_until_idle(
        self,
        project_id: str,
        pending: dict[asyncio.Task[str], str],
        scheduled_task_ids: set[str],
        results: list[str],
    ) -> list[str]:
        while True:
            while len(pending) < self.max_concurrency:
                ready = self.get_ready_tasks(project_id)
                ready = [task for task in ready if task.id not in scheduled_task_ids]
                if not ready:
                    break
                task = ready[0]
                if task.status == TaskStatus.CREATED.value:
                    transition_task(task.status, TaskStatus.PLANNED)
                    task.status = TaskStatus.PLANNED.value
                if task.status == TaskStatus.PLANNED.value:
                    transition_task(task.status, TaskStatus.READY)
                    task.status = TaskStatus.READY.value
                if task.status == TaskStatus.READY.value:
                    transition_task(task.status, TaskStatus.QUEUED)
                    task.status = TaskStatus.QUEUED.value
                elif task.status == TaskStatus.RETRY_PENDING.value:
                    transition_task(task.status, TaskStatus.QUEUED)
                    task.status = TaskStatus.QUEUED.value
                elif task.status != TaskStatus.QUEUED.value:
                    continue
                self.db.commit()
                scheduled_task_ids.add(task.id)
                execution = asyncio.create_task(self._run_in_own_session(task.id))
                pending[execution] = task.id

            if not pending:
                settle_dependents(self.db, project_id)
                if not self.get_ready_tasks(project_id):
                    break
                await asyncio.sleep(0)
                continue

            done, _ = await asyncio.wait(
                pending, timeout=STATUS_POLL_SECONDS, return_when=asyncio.FIRST_COMPLETED
            )
            self.db.expire_all()
            if not done:
                for task_id in pending.values():
                    task = self.db.get(Task, task_id)
                    if task is not None and task.status in {
                        TaskStatus.CANCELLED.value,
                        TaskStatus.PAUSED.value,
                    }:
                        self._stop_execution(task_id, TaskStatus(task.status))
                # End the read transaction so the task sessions are never blocked by it.
                self.db.rollback()
                continue
            for execution in done:
                task_id = pending.pop(execution)
                result = await execution
                self._stop_as.pop(task_id, None)
                task = self.db.get(Task, task_id)
                if task and task.status not in {
                    TaskStatus.COMPLETED.value,
                    TaskStatus.CANCELLED.value,
                    TaskStatus.FAILED.value,
                    TaskStatus.PAUSED.value,
                }:
                    scheduled_task_ids.discard(task_id)
                results.append(result)

        return results
