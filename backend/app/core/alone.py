"""Look and act as one step, although several windows of AgentOS share one database.

A window that stays open keeps its old view of every step. What it reads there can be an hour old,
and between looking and acting another window can do the same. Both are ruled out here.
"""

from __future__ import annotations

import fcntl
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.task_state import transition_task
from app.database.events import task_moved
from app.database.models import Task, TaskStatus

BUSY = "Another window of AgentOS is saving something right now. Try again in a moment."


class BusyError(RuntimeError):
    """Another window holds what is needed, and does not let go in time."""


class ChangedElsewhereError(ValueError):
    """The step is not in the state any more in which this window saw it."""


@contextmanager
def alone(db: Session) -> Iterator[None]:
    """Nobody else may write until the block ends. Never ask a person or start a program in it.

    What the caller has done so far is saved first. Objects that were read before are old: read
    them again inside, with ``populate_existing`` or ``refresh``.
    """
    db.commit()
    if db.get_bind().dialect.name == "sqlite":
        try:
            db.execute(text("BEGIN IMMEDIATE"))
        except OperationalError as exc:
            db.rollback()
            raise BusyError(BUSY) from exc
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()  # Else nobody could write any more.
        raise


def fresh(db: Session, task: Task) -> Task:
    """The step as it is now, whatever this window remembers."""
    db.commit()
    db.refresh(task)
    return task


def move(db: Session, task: Task, *targets: TaskStatus, **more: object) -> None:
    """Take a step through ``targets``, but only if it still is where this window saw it."""
    seen = now = task.status
    for target in targets:
        transition_task(now, target)
        now = target.value
    set_status(db, task, now, seen=seen, **more)


def set_status(db: Session, task: Task, status: str, *, seen: str, **more: object) -> None:
    values: dict[str, object] = {"status": status, **more}
    db.commit()  # An older view of the database could not be written from.
    changed = (
        db.query(Task)
        .filter(Task.id == task.id, Task.status == seen)
        .update({getattr(Task, key): value for key, value in values.items()},
                synchronize_session=False)  # fmt: skip
    )
    if changed and (told := task_moved(task.project_id, task.id, status)) is not None:
        db.add(told)
    db.commit()
    db.refresh(task)
    if not changed:
        raise ChangedElsewhereError(
            f"Another window has just changed this step. It is {task.status} now."
        )


@contextmanager
def one_at_a_time(lock: Path, seconds: float = 20.0) -> Iterator[None]:
    """One process after another, for work that takes longer than a database may be held.

    The system lets go of the lock when a process ends, however it ends.
    """
    until = time.monotonic() + seconds
    handle = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > until:
                    raise BusyError(BUSY) from None
                time.sleep(0.05)
        yield
    finally:
        os.close(handle)
