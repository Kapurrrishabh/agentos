from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.task_state import transition_task
from app.database.models import Task, TaskStatus


class TaskService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def transition(self, task: Task, target: TaskStatus) -> Task:
        transition_task(task.status, target)
        task.status = target.value
        if target in {TaskStatus.STARTING, TaskStatus.RUNNING}:
            task.started_at = task.started_at or datetime.now(UTC)
        if target == TaskStatus.COMPLETED:
            task.completed_at = datetime.now(UTC)
        self.db.add(task)
        self.db.commit()
        self.db.refresh(task)
        return task
