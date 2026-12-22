"""Coordinated process- and session-level advisory locking for SQLite databases.

Uses POSIX ``fcntl.flock`` on a dedicated per-DB lock file keyed by canonical path:
- Normal AgentOS DB users (engines, CLI sessions, MCP server) acquire ``LOCK_SH``.
- ``DatabaseImportService`` acquires ``LOCK_EX | LOCK_NB`` before destination
  inspection, backup, verification, atomic replacement, and cleanup.

On macOS/POSIX, each ``os.open()`` creates an independent open file description, so
``LOCK_SH`` vs ``LOCK_EX | LOCK_NB`` works reliably both across processes and within
the same process.
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
from types import TracebackType


class DatabaseLockError(RuntimeError):
    """Raised when an AgentOS database advisory lock cannot be acquired."""

    def __init__(self, message: str, *, reason_code: str = "DESTINATION_IN_USE") -> None:
        super().__init__(message)
        self.reason_code = reason_code


def lock_file_for_db(db_path: str | Path) -> Path:
    """Return the canonical advisory lock file path for a SQLite database path."""
    resolved = Path(db_path).expanduser().resolve(strict=False)
    return resolved.parent / f".{resolved.name}.agentos.lock"


class DatabaseAccessLock:
    """Context-managed, idempotently releasable ``fcntl.flock`` handle for a DB path."""

    def __init__(self, lock_path: Path, fd: int, *, mode: str) -> None:
        self.lock_path = lock_path
        self._fd: int | None = fd
        self.mode = mode

    @property
    def is_held(self) -> bool:
        return self._fd is not None

    @classmethod
    def _open_lock_fd(cls, lock_path: Path) -> int:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.chmod(lock_path, 0o600)
        except OSError:
            pass
        return fd

    @classmethod
    def acquire_shared(
        cls, db_path: str | Path, *, nonblocking: bool = False
    ) -> DatabaseAccessLock:
        lock_path = lock_file_for_db(db_path)
        fd = cls._open_lock_fd(lock_path)
        flags = fcntl.LOCK_SH | (fcntl.LOCK_NB if nonblocking else 0)
        try:
            fcntl.flock(fd, flags)
        except BlockingIOError:
            os.close(fd)
            raise DatabaseLockError(
                "Destination database is currently locked exclusively by maintenance/import.",
                reason_code="DESTINATION_IN_USE",
            ) from None
        except OSError as exc:
            os.close(fd)
            raise DatabaseLockError(
                f"Failed to acquire shared database lock: {type(exc).__name__}",
                reason_code="DESTINATION_IN_USE",
            ) from exc
        return cls(lock_path, fd, mode="shared")

    @classmethod
    def acquire_exclusive(
        cls, db_path: str | Path, *, nonblocking: bool = True
    ) -> DatabaseAccessLock:
        lock_path = lock_file_for_db(db_path)
        fd = cls._open_lock_fd(lock_path)
        flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
        try:
            fcntl.flock(fd, flags)
        except BlockingIOError:
            os.close(fd)
            raise DatabaseLockError(
                "Destination database is currently in use by an active AgentOS process or import.",
                reason_code="DESTINATION_IN_USE",
            ) from None
        except OSError as exc:
            os.close(fd)
            raise DatabaseLockError(
                f"Failed to acquire exclusive database lock: {type(exc).__name__}",
                reason_code="DESTINATION_IN_USE",
            ) from exc
        return cls(lock_path, fd, mode="exclusive")

    def release(self) -> None:
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    def __enter__(self) -> DatabaseAccessLock:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()
