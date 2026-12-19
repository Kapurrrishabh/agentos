from app.database.models import TaskStatus


class InvalidTaskTransition(ValueError):
    pass


TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.CREATED: frozenset({TaskStatus.PLANNED, TaskStatus.CANCELLED}),
    TaskStatus.PLANNED: frozenset({TaskStatus.READY, TaskStatus.BLOCKED, TaskStatus.CANCELLED}),
    TaskStatus.READY: frozenset({TaskStatus.QUEUED, TaskStatus.CANCELLED}),
    TaskStatus.QUEUED: frozenset(
        {TaskStatus.ASSIGNED, TaskStatus.CANCELLED, TaskStatus.FAILED, TaskStatus.RETRY_PENDING}
    ),
    TaskStatus.ASSIGNED: frozenset(
        {TaskStatus.STARTING, TaskStatus.CANCELLED, TaskStatus.RETRY_PENDING}
    ),
    TaskStatus.STARTING: frozenset({TaskStatus.RUNNING, TaskStatus.FAILED, TaskStatus.CANCELLED}),
    TaskStatus.RUNNING: frozenset(
        {
            TaskStatus.PAUSED,
            TaskStatus.BLOCKED,
            TaskStatus.REVIEW_REQUIRED,
            TaskStatus.VERIFYING,
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.PAUSED: frozenset(
        {TaskStatus.READY, TaskStatus.QUEUED, TaskStatus.CANCELLED, TaskStatus.RETRY_PENDING}
    ),
    TaskStatus.BLOCKED: frozenset(
        {TaskStatus.READY, TaskStatus.CANCELLED, TaskStatus.RETRY_PENDING}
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
