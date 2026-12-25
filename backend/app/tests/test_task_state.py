"""Every task state change that is allowed, and every one that is not."""

from __future__ import annotations

from itertools import product

import pytest

from app.core.task_state import InvalidTaskTransition, complete_through_all_states, transition_task
from app.database.models import TaskStatus

S = TaskStatus
ALLOWED = {
    S.CREATED: {S.PLANNED, S.CANCELLED},
    S.PLANNED: {S.READY, S.BLOCKED, S.CANCELLED},
    S.READY: {S.QUEUED, S.PLANNED, S.CANCELLED},
    S.QUEUED: {S.ASSIGNED, S.CANCELLED, S.FAILED, S.RETRY_PENDING},
    S.ASSIGNED: {S.STARTING, S.CANCELLED, S.RETRY_PENDING},
    S.STARTING: {S.RUNNING, S.INTERRUPTED, S.FAILED, S.CANCELLED},
    S.RUNNING: {
        S.PAUSED, S.INTERRUPTED, S.BLOCKED, S.REVIEW_REQUIRED,
        S.VERIFYING, S.COMPLETED, S.FAILED, S.CANCELLED,
    },
    S.INTERRUPTED: {S.READY, S.QUEUED, S.CANCELLED, S.RETRY_PENDING},
    S.PAUSED: {S.READY, S.QUEUED, S.CANCELLED, S.RETRY_PENDING},
    S.BLOCKED: {S.PLANNED, S.READY, S.CANCELLED, S.RETRY_PENDING},
    S.REVIEW_REQUIRED: {S.VERIFYING, S.BLOCKED, S.CANCELLED},
    S.VERIFYING: {S.COMPLETED, S.FAILED, S.CANCELLED},
    S.FAILED: {S.RETRY_PENDING, S.CANCELLED, S.QUEUED},
    S.RETRY_PENDING: {S.QUEUED, S.CANCELLED},
    S.CANCELLED: set(),
    S.COMPLETED: set(),
}  # fmt: skip


def test_the_table_above_covers_every_state() -> None:
    assert set(ALLOWED) == set(TaskStatus)


@pytest.mark.parametrize(("current", "target"), list(product(TaskStatus, TaskStatus)))
def test_transition(current: TaskStatus, target: TaskStatus) -> None:
    if target in ALLOWED[current]:
        transition_task(current.value, target)
    else:
        with pytest.raises(InvalidTaskTransition):
            transition_task(current.value, target)


def test_unknown_state_is_refused() -> None:
    with pytest.raises(InvalidTaskTransition):
        transition_task("NONSENSE", TaskStatus.READY)


def test_completing_a_step_done_elsewhere() -> None:
    assert complete_through_all_states("PLANNED") == "COMPLETED"
    with pytest.raises(ValueError):
        complete_through_all_states("FAILED")
