import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.process_manager import ProviderProcessManager
from app.core.task_state import transition_task
from app.database.models import (
    Provider,
    Task,
    TaskCheckpoint,
    TaskDependency,
    TaskStatus,
    Workspace,
)
from app.services.task_dispatch_service import (
    NoEligibleProviderError,
    NoWorkspaceChangesError,
    PermissionApprover,
    TaskDispatchService,
)
from app.services.workspace_service import WorkspaceDependencyMergeError, WorkspaceService

TaskExecutor = Callable[[Task, Provider], Awaitable[str]]


class CycleDetectedError(ValueError):
    pass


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
            if parent is None or parent.status != TaskStatus.COMPLETED.value:
                return False
        return True

    def get_ready_tasks(self, project_id: str) -> list[Task]:
        tasks = self.db.query(Task).filter(Task.project_id == project_id).all()
        ready: list[Task] = []
        for task in tasks:
            if task.status in {
                TaskStatus.CREATED.value,
                TaskStatus.PLANNED.value,
                TaskStatus.READY.value,
                TaskStatus.QUEUED.value,
            } and self._dependencies_complete(task):
                ready.append(task)
        return sorted(ready, key=lambda item: (-item.priority, item.id))

    def graph_rows(self, project_id: str) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        tasks = self.db.query(Task).filter(Task.project_id == project_id).all()
        for task in sorted(tasks, key=lambda item: item.id):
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

    def pause(self, task_id: str) -> Task:
        task = self.db.get(Task, task_id)
        if task is None:
            raise ValueError("Task not found")
        if task.status not in {TaskStatus.RUNNING.value, TaskStatus.BLOCKED.value}:
            raise ValueError(f"Task cannot be paused from {task.status}")
        asyncio.run(self.process_manager.cancel(task_id))
        transition_task(task.status, TaskStatus.PAUSED)
        task.status = TaskStatus.PAUSED.value
        self.db.commit()
        self.checkpoint(task, "paused", {"paused_at": datetime.now(UTC).isoformat()})
        self.db.refresh(task)
        return task

    def cancel(self, task_id: str) -> Task:
        task = self.db.get(Task, task_id)
        if task is None:
            raise ValueError("Task not found")
        if task.status == TaskStatus.COMPLETED.value:
            raise ValueError("Completed task cannot be cancelled")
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
        task.status = TaskStatus.CANCELLED.value
        asyncio.run(self.process_manager.cancel(task_id))
        self.db.commit()
        self.checkpoint(task, "cancelled", {"cancelled_at": datetime.now(UTC).isoformat()})
        self.db.refresh(task)
        return task

    def resume(self, task_id: str) -> Task:
        task = self.db.get(Task, task_id)
        if task is None:
            raise ValueError("Task not found")
        if task.status != TaskStatus.PAUSED.value:
            raise ValueError(f"Task cannot be resumed from {task.status}")
        target = TaskStatus.READY if self._dependencies_complete(task) else TaskStatus.BLOCKED
        transition_task(task.status, target)
        task.status = target.value
        self.db.commit()
        self.checkpoint(task, "resumed", {"resumed_at": datetime.now(UTC).isoformat()})
        self.db.refresh(task)
        return task

    def retry(self, task_id: str) -> Task:
        task = self.db.get(Task, task_id)
        if task is None:
            raise ValueError("Task not found")
        if task.status not in {
            TaskStatus.FAILED.value,
            TaskStatus.CANCELLED.value,
            TaskStatus.PAUSED.value,
        }:
            raise ValueError(f"Task cannot be retried from {task.status}")
        task.retry_count += 1
        task.error_message = None
        transition_task(task.status, TaskStatus.RETRY_PENDING)
        task.status = TaskStatus.RETRY_PENDING.value
        transition_task(task.status, TaskStatus.QUEUED)
        task.status = TaskStatus.QUEUED.value
        self.db.commit()
        self.checkpoint(task, "retry", {"retry_count": task.retry_count})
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
        self.checkpoint(task, "started", {"provider": provider.provider_type})

        executor = self.executor or self.dispatcher.dispatch

        async def execute() -> str:
            return await executor(task, provider)

        try:
            result = await self.process_manager.execute(task.id, provider.provider_type, execute())
        except asyncio.CancelledError:
            task.status = TaskStatus.PAUSED.value
            task.error_message = "Execution cancelled by pause or shutdown"
            self.db.commit()
            raise
        except BaseException as exc:
            if task.workspace_id:
                workspace = self.db.get(Workspace, task.workspace_id)
                if workspace is not None:
                    self.workspace_service.preserve_failed_changes(workspace)
            task.retry_count += 1
            task.error_message = str(exc)
            transition_task(task.status, TaskStatus.FAILED)
            task.status = TaskStatus.FAILED.value
            self.db.commit()
            self.checkpoint(task, "failed", {"error": str(exc), "retry_count": task.retry_count})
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

        while True:
            while len(pending) < self.max_concurrency:
                ready = self.get_ready_tasks(project_id)
                ready = [task for task in ready if task.id not in scheduled_task_ids]
                if not ready:
                    break
                task = ready[0]
                if task.status in {TaskStatus.PLANNED.value, TaskStatus.CREATED.value}:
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
                execution = asyncio.create_task(self._execute_task(task))
                pending[execution] = task.id

            if not pending:
                if not self.get_ready_tasks(project_id):
                    break
                await asyncio.sleep(0)
                continue

            done, _ = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for execution in done:
                task_id = pending.pop(execution, None)
                if task_id:
                    task = self.db.get(Task, task_id)
                    if task and task.status not in {
                        TaskStatus.COMPLETED.value,
                        TaskStatus.CANCELLED.value,
                        TaskStatus.FAILED.value,
                        TaskStatus.PAUSED.value,
                    }:
                        scheduled_task_ids.discard(task_id)
                results.append(await execution)

        return results
