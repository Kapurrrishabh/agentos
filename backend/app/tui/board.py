"""Who is working on what right now. Read from the database, so it also shows steps that a senior
agent hands to other models from its own program."""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.dag_scheduler import OBJECTIVE_ROLE
from app.database.models import Artifact, Task, TaskCheckpoint, TaskStatus, WorkerRun
from app.services.coding_run_service import plain_step_name
from app.services.correction import WORKER_PATCH
from app.services.delegated_step_service import FOLDED_CHECKPOINT

_ANSWERS = ("worker_result", WORKER_PATCH)
_DONE = frozenset({TaskStatus.COMPLETED.value})
_WORKING = frozenset({TaskStatus.RUNNING.value, TaskStatus.QUEUED.value})
_STOPPED = frozenset(
    {
        TaskStatus.FAILED.value,
        TaskStatus.INTERRUPTED.value,
        TaskStatus.BLOCKED.value,
        TaskStatus.CANCELLED.value,
    }
)


@dataclass(frozen=True)
class BoardRow:
    name: str
    state: str  # done, working, stopped, review or waiting
    who: str = ""
    seconds: float | None = None
    level: int = 0


def _short_model(name: str) -> str:
    return name.rsplit("/", 1)[-1]


def _seconds_since(moment: datetime | None) -> float | None:
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (datetime.now(UTC) - moment).total_seconds())


class Board:
    """The steps of one objective and the models at work on them, looked up once a second."""

    def __init__(
        self, sessions: Callable[[], AbstractContextManager[Session]], objective_id: str
    ) -> None:
        self._sessions = sessions
        self._objective_id = objective_id
        self._seniors: dict[str, str] = {}
        self._now: str | None = None
        self._rows: list[BoardRow] = []
        self._looked = 0.0

    def senior(self, task_id: str, name: str) -> None:
        """Seniors have no worker run of their own, so the terminal says who works."""
        self._seniors[task_id] = name
        self._now = task_id

    def rows(self) -> list[BoardRow]:
        if time.monotonic() - self._looked >= 1.0:
            self._looked = time.monotonic()
            try:
                with self._sessions() as session:
                    self._rows = self._look(session)
            except (SQLAlchemyError, OSError, RuntimeError):
                pass  # The database is busy. What was known a second ago is good enough.
        return self._rows

    def _look(self, session: Session) -> list[BoardRow]:
        steps = (
            session.query(Task)
            .filter(Task.parent_task_id == self._objective_id, Task.role_required != OBJECTIVE_ROLE)
            .order_by(Task.created_at, Task.id)
            .all()
        )
        found = []
        for step in steps:
            runs = self._runs(session, step.id)
            asking = [run for run in runs if run.execution_status == "running"]
            state = self._state(step)
            if state == "waiting" and (asking or step.id == self._now):
                state = "working"
            who = self._seniors.get(step.id, "")
            if asking and not who:
                who = ", ".join(_short_model(run.model_id) for run in asking)
            elif state == "done" and not who:
                who = self._answered_by(session, step.id)
            later = self._done_in(session, step, steps) if state == "done" else None
            if later is not None:
                state, who = self._state(later), f"in {plain_step_name(later)}"
                state = "working" if later.id == self._now and state == "waiting" else state
            seconds = _seconds_since(asking[0].started_at) if asking else None
            found.append(BoardRow(plain_step_name(step), state, who, seconds))
            for part in session.query(Task).filter(Task.parent_task_id == step.id):
                shown = self._part(session, part)
                if part.name == step.name:
                    # The whole step was given to a model, so it is not a part of it.
                    if step.id not in self._seniors and (shown.state == "working" or not who):
                        found[-1] = replace(found[-1], who=shown.who, seconds=shown.seconds)
                    continue
                found.append(shown)
        return found

    @staticmethod
    def _answered_by(session: Session, task_id: str) -> str:
        """The model whose answer was used. Others may have been asked before or after it."""
        rows = (
            session.query(Artifact.metadata_json)
            .filter(Artifact.task_id == task_id, Artifact.artifact_type.in_(_ANSWERS))
            .order_by(Artifact.created_at.desc())
        )
        for (about,) in rows:
            if isinstance(about, dict) and about.get("model_id"):
                return _short_model(str(about["model_id"]))
        return ""

    @staticmethod
    def _done_in(session: Session, step: Task, steps: list[Task]) -> Task | None:
        """The later step that does the work of this one as well, if a senior took it over."""
        row = (
            session.query(TaskCheckpoint)
            .filter_by(task_id=step.id, checkpoint_type=FOLDED_CHECKPOINT)
            .order_by(TaskCheckpoint.created_at.desc())
            .first()
        )
        ids = (row.payload_json or {}).get("task_ids") or [] if row is not None else []
        return next((other for other in steps if other.id in ids), None)

    def _part(self, session: Session, part: Task) -> BoardRow:
        """A smaller piece of work that a senior agent handed to another model."""
        runs = self._runs(session, part.id)
        asking = [run for run in runs if run.execution_status == "running"]
        last = asking or runs[-1:]
        return BoardRow(
            name=plain_step_name(part),
            state="working" if asking else self._state(part),
            who=", ".join(_short_model(run.model_id) for run in last),
            seconds=_seconds_since(asking[0].started_at) if asking else None,
            level=1,
        )

    @staticmethod
    def _runs(session: Session, task_id: str) -> list[WorkerRun]:
        return (
            session.query(WorkerRun)
            .filter(WorkerRun.task_id == task_id)
            .order_by(WorkerRun.created_at)
            .all()
        )

    @staticmethod
    def _state(task: Task) -> str:
        if task.status in _DONE:
            return "done"
        if task.status in _WORKING:
            return "working"
        if task.status in _STOPPED:
            return "stopped"
        return "review" if task.status == TaskStatus.VERIFYING.value else "waiting"
