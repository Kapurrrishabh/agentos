"""Which window has a step or a session, and whether that window is still there."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.liveness import is_owner_alive
from app.database.models import Session as SessionRow
from app.database.models import TaskCheckpoint

RUNS = ("started", "coding_run_started")
CLAIMED = "files_claimed"  # At the step, with the process that did it.
OPEN_SESSIONS = ("created", "running", "blocked")


def owner_of(db: Session, task_id: str, kinds: tuple[str, ...] = (*RUNS, CLAIMED)) -> object:
    """The process that has worked on this step last, or ``None`` if nobody wrote it down."""
    row = (
        db.query(TaskCheckpoint)
        .filter(TaskCheckpoint.task_id == task_id, TaskCheckpoint.checkpoint_type.in_(kinds))
        .order_by(TaskCheckpoint.created_at.desc())
        .first()
    )
    return (row.payload_json or {}).get("owner") if row is not None else None


def owner_of_session(db: Session, row: SessionRow) -> object:
    """The process that opened this session. Another window may have claimed the step since."""
    marks = (
        db.query(TaskCheckpoint.payload_json)
        .filter(
            TaskCheckpoint.task_id == row.task_id,
            TaskCheckpoint.checkpoint_type.in_((*RUNS, CLAIMED)),
        )
        .order_by(TaskCheckpoint.created_at.desc())
    )
    for (payload,) in marks:
        if (payload or {}).get("session_id") == row.id:
            return (payload or {}).get("owner")
    return owner_of(db, str(row.task_id), RUNS)


def close_dead_sessions(db: Session, task_id: str | None = None) -> int:
    """End the sessions of windows that are gone.

    A step that was paused, or had not begun yet, kept its open session for good. The step could
    then never run again, and its agent counted as busy.
    """
    rows = db.query(SessionRow).filter(
        SessionRow.status.in_(OPEN_SESSIONS), SessionRow.task_id.is_not(None)
    )
    if task_id is not None:
        rows = rows.filter(SessionRow.task_id == task_id)
    closed = 0
    for row in rows.populate_existing():
        owner = owner_of_session(db, row)
        if owner is None or is_owner_alive(owner):
            continue
        row.status, row.closed_at = "interrupted", datetime.now(UTC)
        closed += 1
    db.commit()
    return closed
