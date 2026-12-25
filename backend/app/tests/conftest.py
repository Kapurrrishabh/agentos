"""Isolation for every test: no live data, no real coding agents, production-like SQLite."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

# Set before anything is imported, so that no test can fall back to the user's own data, Keychain,
# coding agents or Ollama, whatever it does to its environment.
os.environ["AGENTOS_HOME"] = tempfile.mkdtemp(prefix="agentos-tests-")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
os.environ["AGENTOS_PROVIDER_PATH"] = ""
os.environ["OLLAMA_HOST"] = "http://127.0.0.1:9"
os.environ.pop("AGENTOS_DATABASE_URL", None)

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

# Importing this registers the production PRAGMAs (foreign keys, WAL, busy timeout) for every
# SQLite connection, whichever test module happens to run first.
import app.database.session  # noqa: F401
from app.database.models import Base
from app.database.session import create_agentos_engine, create_session_factory


@pytest.fixture(autouse=True)
def isolated_agentos(tmp_path_factory) -> Iterator[None]:
    # Its own instance: a test that calls ``monkeypatch.undo()`` must not undo this.
    with pytest.MonkeyPatch.context() as monkeypatch:
        yield from _isolate(monkeypatch, tmp_path_factory)


def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path_factory) -> Iterator[None]:
    home = tmp_path_factory.mktemp("agentos-home")
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)
    # Commands act on the current folder's project; that must never be this repository.
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    # An empty list of folders: tests must never start an installed agent on a real account.
    monkeypatch.setenv("AGENTOS_PROVIDER_PATH", "")

    # Nor use this Mac's own Ollama; a test that needs one starts a stand-in.
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:9")

    async def plenty_of_memory(timeout: float = 2.0) -> float:
        return 8192.0

    monkeypatch.setattr("app.core.resources.async_free_memory_mb", plenty_of_memory)

    async def signed_out() -> str:
        return "UNKNOWN"

    monkeypatch.setattr("app.providers.discovery._codex_authentication", signed_out)
    monkeypatch.setattr("app.core.resources.default_free_memory_mb", lambda: 8192.0)
    # Only the tests of the browser start one. All others go on as on a Mac without Chrome.
    monkeypatch.setattr("app.core.page_view.installed", lambda: None)
    monkeypatch.setattr("app.core.page_view.default_free_memory_mb", lambda: 8192.0)
    yield


@pytest.fixture
def production_engine(tmp_path: Path) -> Iterator[Engine]:
    """A database opened exactly as the CLI opens it."""
    engine = create_agentos_engine(cli_database=tmp_path / "agentos.db")
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def production_db(production_engine: Engine) -> Iterator[Session]:
    session = create_session_factory(production_engine)()
    try:
        yield session
    finally:
        session.close()
