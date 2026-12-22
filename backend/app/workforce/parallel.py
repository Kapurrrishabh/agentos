"""Real concurrent DAG runner with adaptive resource admission and isolated cancellation."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from typing import Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.dag_scheduler import OBJECTIVE_ROLE, DAGScheduler
from app.core.resources import AdaptiveResourceManager, ExecutionCategory, ResourceLease
from app.core.task_state import transition_task
from app.database.models import Task, TaskCheckpoint, TaskDependency, TaskStatus

WorkItemExecutor = Callable[[Task], Awaitable[str]]
T = TypeVar("T")


def _advance_to_running(task: Task) -> None:
    path = [
        TaskStatus.PLANNED,
        TaskStatus.READY,
        TaskStatus.QUEUED,
        TaskStatus.ASSIGNED,
        TaskStatus.STARTING,
        TaskStatus.RUNNING,
    ]
    cur = TaskStatus(task.status)
    start_idx = (path.index(cur) + 1) if cur in path else 0
    for step in path[start_idx:]:
        transition_task(task.status, step)
        task.status = step.value


def _set_status(task: Task, target: TaskStatus) -> None:
    transition_task(task.status, target)
    task.status = target.value


class TaskExecutionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    category: ExecutionCategory = ExecutionCategory.HOSTED_INFERENCE
    provider_type: str = "ollama"
    model_id: str | None = None
    timeout_seconds: float = Field(default=60.0, gt=0.0)
    max_retries: int = Field(default=1, ge=0, le=3)


class ParallelExecutionReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    execution_mode: Literal["simulated_capacity", "real_tool_execution", "real_provider"] = (
        "simulated_capacity"
    )
    completed_task_ids: list[str] = Field(default_factory=list)
    failed_task_ids: list[str] = Field(default_factory=list)
    cancelled_task_ids: list[str] = Field(default_factory=list)
    deferred_due_to_resources: list[str] = Field(default_factory=list)
    backpressure_events: list[str] = Field(default_factory=list)
    backpressure_timed_out: bool = False
    max_observed_concurrency: int = 0
    timings_ms: dict[str, float] = Field(default_factory=dict)
    intervals_epoch: dict[str, tuple[float, float]] = Field(default_factory=dict)


class ParallelWorkforceRunner:
    """Runs independent ready DAG tasks concurrently under `AdaptiveResourceManager` limits."""

    def __init__(
        self,
        db: Session,
        resource_manager: AdaptiveResourceManager | None = None,
        *,
        session_provider: Callable[[], AbstractContextManager[Session]] | None = None,
    ) -> None:
        self.db = db
        self.resources = resource_manager or AdaptiveResourceManager()
        self.scheduler = DAGScheduler(db)
        self._session_provider = session_provider
        self._active_handles: dict[
            str, asyncio.Task[tuple[str, str, float, float, float, str | None]]
        ] = {}
        self._explicitly_cancelled: set[str] = set()

    def cancel_task(self, task_id: str) -> bool:
        handle = self._active_handles.get(task_id)
        if handle is not None and not handle.done():
            self._explicitly_cancelled.add(task_id)
            handle.cancel()
            return True
        return False

    def _dependencies_complete(self, task_id: str) -> bool:
        deps = (
            self.db.query(TaskDependency)
            .filter(TaskDependency.task_id == task_id)
            .all()
        )
        for dep in deps:
            parent = self.db.get(Task, dep.depends_on_task_id)
            if parent is None or parent.status != TaskStatus.COMPLETED.value:
                return False
        return True

    def _has_failed_dependency(self, task_id: str) -> bool:
        deps = (
            self.db.query(TaskDependency)
            .filter(TaskDependency.task_id == task_id)
            .all()
        )
        for dep in deps:
            parent = self.db.get(Task, dep.depends_on_task_id)
            if parent is not None and parent.status in {
                TaskStatus.FAILED.value,
                TaskStatus.CANCELLED.value,
            }:
                return True
        return False

    async def _run_one(
        self,
        task_id: str,
        spec: TaskExecutionSpec,
        executor: WorkItemExecutor,
    ) -> tuple[str, str, float, float, float, str | None]:
        t_start = time.time()
        started = time.perf_counter()
        last_err: str | None = None
        task = self.db.get(Task, task_id)
        assert task is not None

        for attempt in range(spec.max_retries + 1):
            try:
                if self._session_provider is not None:
                    with self._session_provider() as task_session:
                        scoped_task = task_session.get(Task, task_id)
                        assert scoped_task is not None
                        await asyncio.wait_for(
                            executor(scoped_task), timeout=spec.timeout_seconds
                        )
                else:
                    await asyncio.wait_for(executor(task), timeout=spec.timeout_seconds)
                elapsed = (time.perf_counter() - started) * 1000.0
                return (task_id, "completed", elapsed, t_start, time.time(), None)
            except asyncio.CancelledError:
                if task_id in self._explicitly_cancelled:
                    self._explicitly_cancelled.discard(task_id)
                    elapsed = (time.perf_counter() - started) * 1000.0
                    return (
                        task_id,
                        "cancelled",
                        elapsed,
                        t_start,
                        time.time(),
                        "Task cancelled",
                    )
                # Runner-level / external cancellation must propagate intact.
                raise
            except TimeoutError:
                last_err = f"Timed out after {spec.timeout_seconds}s"
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
            if attempt >= spec.max_retries:
                break
        elapsed = (time.perf_counter() - started) * 1000.0
        return (task_id, "failed", elapsed, t_start, time.time(), last_err)

    async def run_beside(
        self, task_ids: list[str], work: Callable[[Session, Task], Awaitable[T]]
    ) -> tuple[dict[str, T | Exception], ParallelExecutionReport]:
        """Work on independent steps at the same time, each with a database session of its own.

        ``work`` moves its step through the states itself, because only it knows whether the
        result is good enough. How many really run at once is decided by the resource manager,
        where each request to a model takes a lease.
        """
        assert self._session_provider is not None, "steps must not share a database session"
        report = ParallelExecutionReport(execution_mode="real_provider")
        results: dict[str, T | Exception] = {}
        active = 0

        async def one(task_id: str) -> None:
            nonlocal active
            started = time.time()
            active += 1
            report.max_observed_concurrency = max(report.max_observed_concurrency, active)
            try:
                with self._session_provider() as session:  # type: ignore[misc]
                    task = session.get(Task, task_id)
                    assert task is not None
                    results[task_id] = await work(session, task)
                report.completed_task_ids.append(task_id)
            except Exception as exc:
                results[task_id] = exc
                report.failed_task_ids.append(task_id)
            finally:
                active -= 1
                ended = time.time()
                report.intervals_epoch[task_id] = (started, ended)
                report.timings_ms[task_id] = round((ended - started) * 1000.0, 2)

        async with asyncio.TaskGroup() as group:
            for task_id in task_ids:
                group.create_task(one(task_id))
        return results, report

    async def run_dag(
        self,
        project_id: str,
        specs: dict[str, TaskExecutionSpec],
        executor: WorkItemExecutor,
        *,
        execution_mode: Literal[
            "simulated_capacity", "real_tool_execution", "real_provider"
        ] = "simulated_capacity",
        poll_interval_seconds: float = 0.01,
        backpressure_timeout_seconds: float = 0.25,
    ) -> ParallelExecutionReport:
        self.scheduler.validate_project_graph(project_id)
        report = ParallelExecutionReport(execution_mode=execution_mode)
        in_flight_leases: dict[str, ResourceLease] = {}
        current_concurrency = 0
        backpressure_wait_started: float | None = None

        try:
            while True:
                # Fail tasks blocked by failed/cancelled dependencies cleanly.
                # The root task stands for the objective. Nobody executes it.
                all_tasks = (
                    self.db.query(Task)
                    .filter(Task.project_id == project_id, Task.role_required != OBJECTIVE_ROLE)
                    .all()
                )
                pending = [
                    t
                    for t in all_tasks
                    if t.status
                    in {
                        TaskStatus.CREATED.value,
                        TaskStatus.PLANNED.value,
                        TaskStatus.READY.value,
                        TaskStatus.QUEUED.value,
                    }
                    and t.id not in self._active_handles
                ]

                for t in list(pending):
                    if self._has_failed_dependency(t.id):
                        _set_status(t, TaskStatus.CANCELLED)
                        report.cancelled_task_ids.append(t.id)
                        pending.remove(t)
                self.db.commit()

                # Launch all ready tasks permitted by AdaptiveResourceManager.
                ready = sorted(
                    [t for t in pending if self._dependencies_complete(t.id)],
                    key=lambda item: (-item.priority, item.id),
                )
                self.resources.queue_depth = len(ready)
                last_bp_reason: str | None = None
                for t in ready:
                    spec = specs.get(t.id, TaskExecutionSpec(task_id=t.id))
                    admission, lease = self.resources.admit_lease(
                        spec.category,
                        provider_type=spec.provider_type,
                        model_id=spec.model_id,
                        project_id=project_id,
                    )
                    if not admission.admitted or lease is None:
                        last_bp_reason = admission.reason
                        if t.id not in report.deferred_due_to_resources:
                            report.deferred_due_to_resources.append(t.id)
                        if admission.reason not in report.backpressure_events:
                            report.backpressure_events.append(admission.reason)
                        continue

                    if t.status in {
                        TaskStatus.CREATED.value,
                        TaskStatus.PLANNED.value,
                        TaskStatus.READY.value,
                        TaskStatus.QUEUED.value,
                    }:
                        _advance_to_running(t)
                        self.db.add(
                            TaskCheckpoint(
                                task_id=t.id,
                                checkpoint_type="parallel_started",
                                payload_json={
                                    "provider_type": spec.provider_type,
                                    "model_id": spec.model_id,
                                    "category": spec.category.value,
                                },
                            )
                        )
                        self.db.commit()

                    handle = asyncio.create_task(self._run_one(t.id, spec, executor))
                    self._active_handles[t.id] = handle
                    in_flight_leases[t.id] = lease
                    current_concurrency += 1
                    backpressure_wait_started = None
                    report.max_observed_concurrency = max(
                        report.max_observed_concurrency, current_concurrency
                    )

                if not self._active_handles:
                    if ready and last_bp_reason is not None:
                        now = time.monotonic()
                        if backpressure_wait_started is None:
                            backpressure_wait_started = now
                        if (now - backpressure_wait_started) < backpressure_timeout_seconds:
                            await asyncio.sleep(poll_interval_seconds)
                            continue
                        report.backpressure_timed_out = True
                    break

                done, _ = await asyncio.wait(
                    list(self._active_handles.values()),
                    timeout=poll_interval_seconds,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for handle in done:
                    tid, status, elapsed_ms, t_start, t_end, err = await handle
                    self._active_handles.pop(tid, None)
                    lease = in_flight_leases.pop(tid, None)
                    if lease is not None:
                        lease.release()
                    current_concurrency = max(0, current_concurrency - 1)
                    report.timings_ms[tid] = round(elapsed_ms, 2)
                    report.intervals_epoch[tid] = (t_start, t_end)

                    task = self.db.get(Task, tid)
                    if task is None:
                        continue
                    if status == "completed":
                        _set_status(task, TaskStatus.COMPLETED)
                        self.db.add(
                            TaskCheckpoint(
                                task_id=tid,
                                checkpoint_type="parallel_completed",
                                payload_json={"elapsed_ms": round(elapsed_ms, 2)},
                            )
                        )
                        report.completed_task_ids.append(tid)
                    elif status == "cancelled":
                        _set_status(task, TaskStatus.CANCELLED)
                        report.cancelled_task_ids.append(tid)
                    else:
                        _set_status(task, TaskStatus.FAILED)
                        self.db.add(
                            TaskCheckpoint(
                                task_id=tid,
                                checkpoint_type="parallel_failed",
                                payload_json={"error": err or "unknown"},
                            )
                        )
                        report.failed_task_ids.append(tid)
                    self.db.commit()
        finally:
            # Propagate cancellation cleanly while releasing active leases and handles.
            for handle in list(self._active_handles.values()):
                if not handle.done():
                    handle.cancel()
            for lease in list(in_flight_leases.values()):
                lease.release()
            self._active_handles.clear()
            self.resources.queue_depth = 0

        return report
