"""SQLAlchemy persistence layer (lazy exports avoid import-time engine creation)."""

from __future__ import annotations

from typing import Any

__all__ = [
    "DatabaseAccessLock",
    "DatabaseImportError",
    "DatabaseImportResult",
    "DatabaseImportService",
    "DatabaseLockError",
    "DatabasePermissionError",
    "LockingSession",
    "SessionLocal",
    "create_agentos_engine",
    "create_session_factory",
    "enforce_db_file_permissions",
    "ensure_private_db_file",
    "engine",
    "get_db",
    "lock_file_for_db",
    "open_db_session",
    "session_scope",
]


def __getattr__(name: str) -> Any:
    if name in {"DatabaseAccessLock", "DatabaseLockError", "lock_file_for_db"}:
        from app.database import locking

        return getattr(locking, name)
    if name in {"DatabaseImportError", "DatabaseImportResult", "DatabaseImportService"}:
        from app.database import import_service

        return getattr(import_service, name)
    if name in {
        "DatabasePermissionError",
        "LockingSession",
        "SessionLocal",
        "create_agentos_engine",
        "create_session_factory",
        "enforce_db_file_permissions",
        "ensure_private_db_file",
        "engine",
        "get_db",
        "open_db_session",
        "session_scope",
    }:
        from app.database import session

        return getattr(session, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
