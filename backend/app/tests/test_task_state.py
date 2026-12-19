import pytest

from app.core.task_state import InvalidTaskTransition, transition_task
from app.database.models import TaskStatus


def test_valid_task_transition():
    transition_task(TaskStatus.CREATED.value, TaskStatus.PLANNED)


def test_invalid_task_transition():
    with pytest.raises(InvalidTaskTransition):
        transition_task(TaskStatus.COMPLETED.value, TaskStatus.RUNNING)
