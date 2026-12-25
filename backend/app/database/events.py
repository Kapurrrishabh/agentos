"""Write down what happened in a project, in the same transaction as the thing itself.

A listener on every AgentOS session watches tasks, changes and issues. So no part of the program
can finish a step or merge a change and forget to tell the project memory. The events only say
that something changed. Whoever processes them reads the facts from SQLite, which stays the one
record of truth; processing an event twice therefore changes nothing.
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import event, func, inspect, select
from sqlalchemy.orm import Session, sessionmaker

from app.database.models import (
    IntegrationProposal,
    MemoryOutbox,
    ProjectIssue,
    Task,
    TaskStatus,
    new_uuid,
)

TASK_CHANGED = "task_changed"
CHANGE_CHANGED = "change_changed"
ISSUE_CHANGED = "issue_changed"
MEMORY_MERGED = "memory_merged"
PLAN_MADE = "plan_made"
EVENT_KINDS = frozenset({TASK_CHANGED, CHANGE_CHANGED, ISSUE_CHANGED, MEMORY_MERGED, PLAN_MADE})

# States worth remembering. The steps in between are only of interest while they last.
_TASK_STATES = frozenset(
    state.value
    for state in (
        TaskStatus.COMPLETED,
        TaskStatus.VERIFYING,
        TaskStatus.FAILED,
        TaskStatus.BLOCKED,
        TaskStatus.INTERRUPTED,
        TaskStatus.CANCELLED,
    )
)
_CHANGE_STATES = frozenset(
    {
        "READY_FOR_REVIEW",
        "CHECKS_FAILED",
        "APPROVED",
        "REJECTED",
        "MERGED",
        "CANCELLED",
    }
)


def next_sequence(project_id: str):  # noqa: ANN201 - an SQL expression
    """The next number in a project. Computed by the insert itself, so two never get the same."""
    return (
        select(func.coalesce(func.max(MemoryOutbox.sequence), 0) + 1)
        .where(MemoryOutbox.project_id == project_id)
        .scalar_subquery()
    )


def make_event(
    project_id: str, kind: str, source_type: str, source_id: str, key: str, **payload: object
) -> MemoryOutbox:
    if kind not in EVENT_KINDS:
        raise ValueError(f"Unknown memory event: {kind}")
    return MemoryOutbox(
        project_id=project_id,
        event_type=kind,
        source_record_type=source_type,
        source_record_id=source_id,
        event_key=key,
        sequence=next_sequence(project_id),
        payload_json=payload,
    )


def task_moved(project_id: str, task_id: str, status: str) -> MemoryOutbox | None:
    """The event for a step whose state was written without its object, as ``alone.py`` does."""
    if status not in _TASK_STATES:
        return None
    key = f"task:{task_id}:{status}:{new_uuid()[:8]}"
    return make_event(project_id, TASK_CHANGED, "task", task_id, key, state=status)


def _changed(row: object, name: str) -> bool:
    return inspect(row).attrs[name].history.has_changes()


def _events_for(row: object) -> Iterator[MemoryOutbox]:
    """One event for every change of state, also for one that was there before.

    Every key is new, so two processes can never get in each other's way. If both record the
    same change, that is harmless: the reader looks up the facts again.
    """
    if isinstance(row, Task) and _changed(row, "status"):
        row.id = row.id or new_uuid()
        if row.role_required == "objective" and inspect(row).pending:
            yield make_event(row.project_id, PLAN_MADE, "task", row.id, f"plan:{row.id}")
        elif row.status in _TASK_STATES:
            key = f"task:{row.id}:{row.status}:{new_uuid()[:8]}"
            yield make_event(row.project_id, TASK_CHANGED, "task", row.id, key, state=row.status)
    elif isinstance(row, IntegrationProposal) and (
        _changed(row, "status") or _changed(row, "error_message")
    ):
        if row.status in _CHANGE_STATES:
            row.id = row.id or new_uuid()
            key = f"change:{row.id}:{row.status}:{new_uuid()[:8]}"
            yield make_event(
                row.project_id, CHANGE_CHANGED, "proposal", row.id, key, state=row.status
            )
    elif isinstance(row, ProjectIssue) and _changed(row, "state"):
        row.id = row.id or new_uuid()
        key = f"issue:{row.id}:{row.state}:{new_uuid()[:8]}"
        yield make_event(row.project_id, ISSUE_CHANGED, "issue", row.id, key, state=row.state)


def _watch(session: Session, _context: object, _instances: object) -> None:
    rows = [*session.new, *(row for row in session.dirty if session.is_modified(row))]
    for item in [item for row in rows for item in _events_for(row)]:
        session.add(item)


def watch_sessions(factory: sessionmaker[Session]) -> sessionmaker[Session]:
    event.listen(factory, "before_flush", _watch)
    return factory


def context_revision(db: Session, project_id: str) -> int:
    """The number of the newest event. Everything a worker is told belongs to one revision."""
    newest = (
        db.query(func.max(MemoryOutbox.sequence))
        .filter(MemoryOutbox.project_id == project_id)
        .scalar()
    )
    return int(newest or 0)
