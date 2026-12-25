"""What the person asked for before about the same files, so that a follow-up does not undo it."""

from __future__ import annotations

import re

from sqlalchemy.orm import Session

from app.database.models import IntegrationProposal, ProposalStatus, Task
from app.security.redaction import SecretRedactor

MAX_LOOKED_AT = 30
MAX_WISHES = 3  # The first one, which has the most in it, and the newest.
MAX_CHARS = 700
STILL_HOLDS = (
    "What the person asked for about these files before, the oldest first. A later wish counts "
    "more than an earlier one, and the new request counts most. The rest still holds"
)


def wish_of(task: Task) -> str:
    """The words of the person, without what the step adds to them."""
    return task.description.rpartition("\nObjective:")[2].strip()


def _is_named(name: str, words: str) -> bool:
    """The whole path or the whole name. "brand-new.md" is not "new.md"."""
    either = "|".join(re.escape(item) for item in (name, name.rsplit("/", 1)[-1]))
    return re.search(rf"(?<![\w./-])(?:{either})(?![\w-])", words) is not None


def asked_before(db: Session, task: Task) -> str:
    """The last merged requests that made or changed a file which this request names."""
    now = wish_of(task)
    merged = (
        db.query(IntegrationProposal)
        .filter_by(project_id=task.project_id, status=ProposalStatus.MERGED.value)
        .order_by(IntegrationProposal.created_at.desc())
        .limit(MAX_LOOKED_AT)
    )
    found: list[str] = []
    for change in merged:
        delivered = (change.verification_json or {}).get("delivered")
        names = [*(change.changed_files_json or []), *(delivered or [])]
        if not any(_is_named(str(name), now) for name in names):
            continue
        step = db.get(Task, change.task_id)
        root = db.get(Task, step.parent_task_id) if step and step.parent_task_id else step
        if root is None or root.id == task.parent_task_id:
            continue
        # Before it is cut, or the beginning of a key would be left over.
        wish = SecretRedactor().redact_text(wish_of(root))[:MAX_CHARS]
        if wish and wish != now and wish not in found:
            found.append(wish)
    if len(found) > MAX_WISHES:
        found = [*found[: MAX_WISHES - 1], found[-1]]
    return "\n".join(f"- {wish}" for wish in reversed(found))
