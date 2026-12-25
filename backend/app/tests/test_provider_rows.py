"""Two windows that start in the same moment both want to write the first row of a provider."""

from __future__ import annotations

import threading

import pytest
from sqlalchemy.engine import Engine

from app.core.provider_rows import db_get_or_create_provider
from app.database.models import Provider
from app.database.session import create_session_factory


def test_the_second_window_takes_the_row_of_the_first(production_engine: Engine) -> None:
    sessions = create_session_factory(production_engine)
    ready, errors = threading.Barrier(6), []
    ids: set[str] = set()

    def window() -> None:
        with sessions() as db:
            ready.wait()
            try:
                row = db_get_or_create_provider(db, provider_type="copilot", display_name="C")
                db.commit()
                ids.add(row.id)
            except Exception as exc:
                errors.append(exc)

    threads = [threading.Thread(target=window) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors and len(ids) == 1
    with sessions() as db:
        assert db.query(Provider).count() == 1


def test_a_row_that_came_in_between_is_kept(
    production_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exactly between looking and writing, as it happened under load."""
    from app.core import provider_rows

    sessions = create_session_factory(production_engine)
    real = provider_rows.insert

    def slower(table: object) -> object:
        with sessions() as other:
            other.add(Provider(provider_type="copilot", display_name="First",
                               health_status="HEALTHY"))  # fmt: skip
            other.commit()
        return real(table)

    monkeypatch.setattr(provider_rows, "insert", slower)
    with sessions() as db:
        row = db_get_or_create_provider(db, provider_type="copilot", display_name="Second")
        assert row.display_name == "First"
