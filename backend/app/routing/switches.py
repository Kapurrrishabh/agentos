"""The person switches a provider off: it gets nothing new, and what it is doing ends safely.

It is not the same as a used-up quota, which ends by itself. Only the person switches it on again.
An API model at senior level is called ``gemini:some-model``. It is off if ``gemini`` is off.
"""

from __future__ import annotations

from contextlib import suppress

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.database.models import AuditLog, Provider, Task, TaskStatus
from app.database.models import Session as SessionRow
from app.inference.free_models import HOSTED_PROVIDERS, senior_names

CODING_AGENTS = ("antigravity", "copilot", "codex")
_SEARCH = ("tavily", "brave_search", "exa")
_OTHERS = (*HOSTED_PROVIDERS, "ollama", *_SEARCH)


class UnknownProviderError(ValueError):
    pass


def at_work(db: Session, name: str) -> list[Task]:
    """The steps that an agent of this provider works on now, in any window."""
    name = name.lower()
    rows = (
        db.query(Task)
        .join(SessionRow, SessionRow.task_id == Task.id)
        .join(Provider, Provider.id == SessionRow.provider_id)
        .filter(
            or_(
                Provider.provider_type == name,
                Provider.provider_type.startswith(f"{name}:", autoescape=True),
            ),
            Task.status == TaskStatus.RUNNING.value,
            SessionRow.status.in_(("created", "running", "blocked")),
        )
        .order_by(Task.created_at)
        .populate_existing()
    )
    return list({task.id: task for task in rows}.values())


def switch(
    db: Session, name: str, *, on: bool, actor: str = "person", at_terminal: bool = True
) -> list[Task]:
    """Switch a provider on or off. Returns the steps that were stopped for it.

    Off first, then stop: else a new step could begin in between. A stopped step is paused. The
    window that runs it saves its files and hands it to another agent.

    ``at_terminal`` says whether a person can have typed it. A script may switch a provider off.
    Whether it may switch one on again is for the caller to refuse.
    """
    # Both need much that needs this module.
    from app.core.dag_scheduler import DAGScheduler
    from app.core.provider_registry import register_installed_agents
    from app.core.provider_rows import db_get_or_create_provider

    name = name.lower()
    if name in CODING_AGENTS:
        # It may be switched off before it was ever used.
        register_installed_agents(db, [name])
    elif name in {*_OTHERS, *senior_names(db)} and not (
        db.query(Provider).filter_by(provider_type=name).count()
    ):
        category = "research" if name in _SEARCH else "inference"
        db_get_or_create_provider(
            db, provider_type=name, display_name=name.title(), health_status="UNKNOWN",
            authentication_status="UNKNOWN", capabilities_json={"category": category},
        )  # fmt: skip
    row = db.query(Provider).filter_by(provider_type=name).populate_existing().one_or_none()
    if row is None:
        known = sorted({*CODING_AGENTS, *_OTHERS, *senior_names(db)})
        raise UnknownProviderError(f"There is no provider '{name}'. Known: {', '.join(known)}")
    changed = row.enabled is not on
    row.enabled = on
    if changed:
        db.add(
            AuditLog(
                actor_type="human" if at_terminal else "cli",
                actor_id=actor,
                action="provider_enabled" if on else "provider_disabled",
                resource_type="provider",
                resource_id=row.id,
                result="enabled" if on else "disabled",
                metadata_json={"provider": row.provider_type, "at_terminal": at_terminal},
            )
        )
    db.commit()
    stopped = []
    for task in [] if on else at_work(db, name):
        with suppress(ValueError):  # It has just ended by itself. ``at_work`` tells if not.
            DAGScheduler(db).pause(task.id)
            stopped.append(task)
    return stopped
