"""A step never starts while one that it needs has failed.

It is blocked with the reason of the failure, so that the person reads the cause and not only the
consequence. Once the failed step runs again it waits as before, and goes on when that is done.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.alone import BusyError, alone
from app.core.task_state import transition_task
from app.database.models import Task, TaskCheckpoint, TaskDependency, TaskStatus

BLOCKED_BY = "blocked_by"
STEP_FAILED = "step_failed"
FAILED_BEFORE = "failed_before"  # At the objective of a new plan: what failed in the last one.
MAX_REASON = 400
_GONE = {TaskStatus.FAILED.value, TaskStatus.CANCELLED.value}
_NOT_BEGUN = {TaskStatus.CREATED.value, TaskStatus.PLANNED.value}


def short_reason(text: str | None, limit: int = MAX_REASON) -> str:
    said = " ".join((text or "").split())
    return said if len(said) <= limit else f"{said[:limit].rstrip()}..."


def step_name(task: Task) -> str:
    """Its name without the mark of the workflow: "[bug_fix:fix] Repair It" is "Repair It"."""
    return task.name.rpartition("] ")[2] if task.name.startswith("[") else task.name


def note_failure(db: Session, task: Task, reason: str, **facts: object) -> None:
    """Keep why it failed. The step itself forgets it as soon as it is tried again."""
    payload = {"error": short_reason(reason, 2000), **facts}
    db.add(TaskCheckpoint(task_id=task.id, checkpoint_type=STEP_FAILED, payload_json=payload))


def failures_of(db: Session, task: Task) -> list[str]:
    """Every reason for which this step has failed, the oldest first, each one once."""
    rows = (
        db.query(TaskCheckpoint.payload_json)
        .filter_by(task_id=task.id, checkpoint_type=STEP_FAILED)
        .order_by(TaskCheckpoint.created_at)
    )
    said = [str((payload or {}).get("error") or "") for (payload,) in rows]
    if task.status == TaskStatus.FAILED.value and task.error_message:
        said.append(short_reason(task.error_message, 2000))
    return list(dict.fromkeys(text for text in said if text))


def failures_before(db: Session, objective_id: str | None) -> list[str]:
    """What failed in the plans before this one, for the same request."""
    row = (
        db.query(TaskCheckpoint)
        .filter_by(task_id=objective_id, checkpoint_type=FAILED_BEFORE)
        .order_by(TaskCheckpoint.created_at.desc())
        .first()
    )
    found = (row.payload_json or {}).get("failures") if row is not None else None
    return [str(item) for item in found] if isinstance(found, list) else []


def blocked_by(db: Session, task: Task) -> Task | None:
    """The failed step for which ``task`` is blocked, if that is why."""
    if task.status != TaskStatus.BLOCKED.value:
        return None
    row = (
        db.query(TaskCheckpoint)
        .filter_by(task_id=task.id, checkpoint_type=BLOCKED_BY)
        .order_by(TaskCheckpoint.created_at.desc())
        .first()
    )
    return db.get(Task, str((row.payload_json or {}).get("task_id"))) if row is not None else None


def settle_dependents(db: Session, project_id: str) -> list[Task]:
    """Block what waits for a failed step, and free what no longer does. Returns the blocked ones.

    Running it twice changes nothing. A step that has begun is never touched, also if this window
    still remembers it as waiting.
    """
    db.commit()
    if not any(_what_changes(db, project_id)):
        return []
    try:
        with alone(db):  # Looked at again, now that nobody else can change anything.
            blocked, freed = _what_changes(db, project_id)
            for task, cause in blocked:
                _block(db, task, cause)
            for task, target in freed:
                transition_task(task.status, target)
                task.status, task.error_message = target.value, None
    except BusyError:
        return []  # It is done before the next step begins, too.
    return [task for task, _cause in blocked]


def _what_changes(
    db: Session, project_id: str
) -> tuple[list[tuple[Task, Task]], list[tuple[Task, TaskStatus]]]:
    """Which steps have to be blocked, with the cause, and which are free again."""
    rows = db.query(Task).filter(Task.project_id == project_id).populate_existing()
    tasks = {task.id: task for task in rows}
    needs: dict[str, list[str]] = {}
    for row in db.query(TaskDependency).filter(TaskDependency.task_id.in_(tasks)):
        needs.setdefault(row.task_id, []).append(row.depends_on_task_id)
    waits = {
        key
        for key, task in tasks.items()
        if task.status in _NOT_BEGUN or blocked_by(db, task) is not None
    }

    def cause_of(key: str, seen: frozenset[str] = frozenset()) -> Task | None:
        for other in needs.get(key, []):
            before = tasks.get(other)
            if before is None or other in seen:
                continue
            if before.status in _GONE:
                return before
            if other in waits and (found := cause_of(other, seen | {key})) is not None:
                return found
        return None

    blocked: list[tuple[Task, Task]] = []
    freed: list[tuple[Task, TaskStatus]] = []
    for key in sorted(waits, key=lambda item: (tasks[item].created_at.replace(tzinfo=None), item)):
        task, cause = tasks[key], cause_of(key)
        known = blocked_by(db, task)
        if cause is not None and (known is None or known.id != cause.id):
            blocked.append((task, cause))
        elif cause is None and known is not None:
            done = all(
                tasks[other].status == TaskStatus.COMPLETED.value
                for other in needs.get(key, [])
                if other in tasks
            )
            freed.append((task, TaskStatus.READY if done else TaskStatus.PLANNED))
    return blocked, freed


def _block(db: Session, task: Task, cause: Task) -> None:
    if task.status == TaskStatus.CREATED.value:
        transition_task(task.status, TaskStatus.PLANNED)
        task.status = TaskStatus.PLANNED.value
    if task.status != TaskStatus.BLOCKED.value:
        transition_task(task.status, TaskStatus.BLOCKED)
        task.status = TaskStatus.BLOCKED.value
    how = "failed" if cause.status == TaskStatus.FAILED.value else "was cancelled"
    why = short_reason(cause.error_message)
    task.error_message = f"It needs '{step_name(cause)}', which {how}" + (
        f": {why.rstrip('.')}" if why else ""
    )
    db.add(
        TaskCheckpoint(
            task_id=task.id,
            checkpoint_type=BLOCKED_BY,
            payload_json={"task_id": cause.id, "reason": why, "status": cause.status},
        )
    )
