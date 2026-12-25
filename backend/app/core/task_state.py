from app.database.models import TaskStatus


class InvalidTaskTransition(ValueError):
    pass


TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.CREATED: frozenset({TaskStatus.PLANNED, TaskStatus.CANCELLED}),
    TaskStatus.PLANNED: frozenset({TaskStatus.READY, TaskStatus.BLOCKED, TaskStatus.CANCELLED}),
    # Back to PLANNED: a step was put before it, such as a plan for more than one result.
    TaskStatus.READY: frozenset({TaskStatus.QUEUED, TaskStatus.PLANNED, TaskStatus.CANCELLED}),
    TaskStatus.QUEUED: frozenset(
        {TaskStatus.ASSIGNED, TaskStatus.CANCELLED, TaskStatus.FAILED, TaskStatus.RETRY_PENDING}
    ),
    TaskStatus.ASSIGNED: frozenset(
        {TaskStatus.STARTING, TaskStatus.CANCELLED, TaskStatus.RETRY_PENDING}
    ),
    TaskStatus.STARTING: frozenset(
        {TaskStatus.RUNNING, TaskStatus.INTERRUPTED, TaskStatus.FAILED, TaskStatus.CANCELLED}
    ),
    TaskStatus.RUNNING: frozenset(
        {
            TaskStatus.PAUSED,
            TaskStatus.INTERRUPTED,
            TaskStatus.BLOCKED,
            TaskStatus.REVIEW_REQUIRED,
            TaskStatus.VERIFYING,
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.INTERRUPTED: frozenset(
        {TaskStatus.READY, TaskStatus.QUEUED, TaskStatus.CANCELLED, TaskStatus.RETRY_PENDING}
    ),
    TaskStatus.PAUSED: frozenset(
        {TaskStatus.READY, TaskStatus.QUEUED, TaskStatus.CANCELLED, TaskStatus.RETRY_PENDING}
    ),
    # Back to PLANNED: the step for which it was blocked runs again.
    TaskStatus.BLOCKED: frozenset(
        {TaskStatus.READY, TaskStatus.PLANNED, TaskStatus.CANCELLED, TaskStatus.RETRY_PENDING}
    ),
    TaskStatus.REVIEW_REQUIRED: frozenset(
        {TaskStatus.VERIFYING, TaskStatus.BLOCKED, TaskStatus.CANCELLED}
    ),
    TaskStatus.VERIFYING: frozenset(
        {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
    ),
    TaskStatus.FAILED: frozenset(
        {TaskStatus.RETRY_PENDING, TaskStatus.CANCELLED, TaskStatus.QUEUED}
    ),
    TaskStatus.CANCELLED: frozenset(),
    TaskStatus.RETRY_PENDING: frozenset({TaskStatus.QUEUED, TaskStatus.CANCELLED}),
    TaskStatus.COMPLETED: frozenset(),
}


def transition_task(current: str, target: TaskStatus) -> None:
    try:
        current_status = TaskStatus(current)
    except ValueError as exc:
        raise InvalidTaskTransition(f"Unknown current status: {current}") from exc
    if target not in TRANSITIONS[current_status]:
        raise InvalidTaskTransition(
            f"Invalid task transition: {current_status.value} -> {target.value}"
        )


_WORK_PATH = (
    TaskStatus.PLANNED,
    TaskStatus.READY,
    TaskStatus.QUEUED,
    TaskStatus.ASSIGNED,
    TaskStatus.STARTING,
    TaskStatus.RUNNING,
    TaskStatus.COMPLETED,
)


def complete_through_all_states(current: str) -> str:
    """Return COMPLETED after checking every transition on the way there from ``current``."""
    position = [status.value for status in _WORK_PATH].index(current)
    for target in _WORK_PATH[position + 1 :]:
        transition_task(current, target)
        current = target.value
    return current
