"""The row of a provider in the database. Apart from the rest, because nearly everybody needs it."""

from __future__ import annotations

from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.database.models import Provider


def db_get_or_create_provider(
    db: Session, *, provider_type: str, display_name: str, **more: object
) -> Provider:
    """The row of a provider. Two windows can want to write the first one in the same moment, and
    then the second one takes what the first has written."""
    known = db.query(Provider).filter(Provider.provider_type == provider_type).one_or_none()
    if known is not None:
        return known
    values = {
        "health_status": "HEALTHY",
        "authentication_status": "AUTHENTICATED",
        "capabilities_json": {"mock": True},
        "concurrency_limit": 1,
        "enabled": True,
        **more,
    }
    db.execute(
        insert(Provider)
        .values(provider_type=provider_type, display_name=display_name, **values)
        .on_conflict_do_nothing(index_elements=["provider_type"])
    )
    return db.query(Provider).filter(Provider.provider_type == provider_type).one()
