"""Which providers the person has switched off. ``app/routing/switches.py`` does the switching.

An API model at senior level is called ``gemini:some-model``. It is off if ``gemini`` is off.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.database.models import Provider


def switched_off(db: Session) -> set[str]:
    """Read anew each time: it can have happened in another window a moment ago."""
    rows = db.query(Provider.provider_type).filter(Provider.enabled.is_(False))
    return {name for (name,) in rows}


def is_off(db: Session, name: str) -> bool:
    name = name.lower()
    return bool({name, name.partition(":")[0]} & switched_off(db))


def how_to_switch_on(db: Session, name: str) -> str:
    """``gemini:some-model`` can be off itself, or all of ``gemini``. Name the one that is."""
    name = name.lower()
    if name not in switched_off(db):
        name = name.partition(":")[0]
    return (
        f"{name} is switched off. To use it again: agentos providers enable {name}, or "
        f"/agents on {name}"
    )
