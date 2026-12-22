"""Accept a full ID or any unambiguous prefix of one, the same way everywhere."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

SHORT_ID_LENGTH = 8
MIN_PREFIX_LENGTH = 4


class IdLookupError(ValueError):
    """No record, or more than one, matches what the user typed."""


def short_id(value: str | None) -> str:
    return (value or "")[:SHORT_ID_LENGTH]


def resolve_record(db: Session, model: Any, text: str, *, label: str) -> Any:
    """Return the single ``model`` row whose ID is or starts with ``text``."""
    wanted = text.strip()
    if not wanted:
        raise IdLookupError(f"Give a {label} ID.")
    exact = db.get(model, wanted)
    if exact is not None:
        return exact
    if len(wanted) < MIN_PREFIX_LENGTH:
        raise IdLookupError(f"'{wanted}' is too short; type at least {MIN_PREFIX_LENGTH} letters.")
    matches = (
        db.query(model).filter(model.id.startswith(wanted, autoescape=True)).limit(4).all()
    )
    if not matches:
        raise IdLookupError(f"No {label} has an ID starting with '{wanted}'.")
    if len(matches) > 1:
        shown = ", ".join(row.id[:12] for row in matches[:3])
        raise IdLookupError(f"'{wanted}' matches several {label}s ({shown}). Type more of the ID.")
    return matches[0]
