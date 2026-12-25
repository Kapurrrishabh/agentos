import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.database.events import watch_sessions
from app.database.locking import DatabaseAccessLock
from app.paths import resolve_database_url


class DatabasePermissionError(RuntimeError):
    """Raised when restrictive permissions cannot be enforced on a SQLite DB or sidecar."""

    def __init__(
        self,
        message: str,
        *,
        reason_code: str = "DATABASE_PERMISSION_ENFORCEMENT_FAILED",
    ) -> None:
        super().__init__(message)
        self.reason_code = reason_code


def _chmod_and_verify_private(path: Path, *, mode: int) -> None:
    try:
        os.chmod(path, mode)
        actual = path.stat().st_mode & 0o777
    except OSError as exc:
        raise DatabasePermissionError(
            f"Failed to enforce mode {oct(mode)} on {path.name}: {type(exc).__name__}",
            reason_code="DATABASE_PERMISSION_ENFORCEMENT_FAILED",
        ) from exc
    if (actual & 0o077) != 0:
        raise DatabasePermissionError(
            f"Database artifact {path.name} remains accessible ({oct(actual)}); expected "
            f"{oct(mode)}.",
            reason_code="DATABASE_PERMISSION_ENFORCEMENT_FAILED",
        )


def ensure_private_db_file(db_path: str | Path, *, mode: int = 0o600) -> Path:
    """Create the database file privately (if absent) and verify ``0600`` permissions."""
    base = Path(db_path)
    try:
        base.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(base.parent, 0o700)
    except OSError as exc:
        raise DatabasePermissionError(
            f"Failed to enforce directory permissions on database parent: {type(exc).__name__}",
            reason_code="DATABASE_PERMISSION_ENFORCEMENT_FAILED",
        ) from exc
    if not base.exists():
        try:
            fd = os.open(str(base), os.O_CREAT | os.O_RDWR, mode)
            os.close(fd)
        except OSError as exc:
            raise DatabasePermissionError(
                f"Failed to create private database file {base.name}: {type(exc).__name__}",
                reason_code="DATABASE_PERMISSION_ENFORCEMENT_FAILED",
            ) from exc
    elif base.is_symlink():
        raise DatabasePermissionError(
            f"Refusing to enforce permissions on symlink database path: {base.name}",
            reason_code="DATABASE_PERMISSION_ENFORCEMENT_FAILED",
        )
    _chmod_and_verify_private(base, mode=mode)
    return base


def enforce_db_file_permissions(db_path: str | Path | None, *, mode: int = 0o600) -> None:
    """Enforce restrictive permissions (``0600``) on a SQLite DB and its WAL/SHM sidecars.

    Raises ``DatabasePermissionError(reason_code='DATABASE_PERMISSION_ENFORCEMENT_FAILED')``
    if permissions cannot be applied or verified. Transient SQLite WAL/SHM sidecars that
    disappear between existence check and chmod/stat (due to concurrent checkpoint/close)
    are skipped cleanly.
    """
    if db_path is None:
        return
    base = Path(db_path)
    for is_sidecar, candidate in (
        (False, base),
        (True, Path(f"{base}-wal")),
        (True, Path(f"{base}-shm")),
    ):
        if candidate.is_symlink():
            raise DatabasePermissionError(
                f"Refusing to enforce permissions on symlink artifact: {candidate.name}",
                reason_code="DATABASE_PERMISSION_ENFORCEMENT_FAILED",
            )
        if candidate.exists():
            try:
                _chmod_and_verify_private(candidate, mode=mode)
            except DatabasePermissionError as exc:
                if is_sidecar and isinstance(exc.__cause__, FileNotFoundError):
                    continue
                raise


@event.listens_for(Engine, "connect")
def configure_sqlite(connection, connection_record) -> None:
    cursor = connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.execute("PRAGMA journal_mode=WAL")


def create_agentos_engine(
    *,
    cli_database: str | Path | None = None,
    env_database_url: str | None = None,
) -> Engine:
    """Create a SQLAlchemy engine bound strictly to the canonical resolved SQLite URL.

    For file-backed SQLite databases, acquires a shared advisory lock before opening
    the engine and releases it idempotently when ``engine.dispose()`` is called (or
    immediately if engine creation raises).
    """
    url, db_path = resolve_database_url(
        cli_database=cli_database,
        env_database_url=env_database_url,
    )
    lock: DatabaseAccessLock | None = None
    if db_path is not None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        lock = DatabaseAccessLock.acquire_shared(db_path)
    eng: Engine | None = None
    ownership_transferred = False
    try:
        # Without the values: an error is printed and logged, and they can be names or texts.
        eng = create_engine(
            url, connect_args={"check_same_thread": False}, hide_parameters=True
        )
        if lock is not None:
            enforce_db_file_permissions(db_path)
            eng._agentos_db_lock = lock  # type: ignore[attr-defined]
            original_dispose = eng.dispose
            released = False

            def _dispose_with_unlock(*args, **kwargs):
                nonlocal released
                try:
                    return original_dispose(*args, **kwargs)
                finally:
                    try:
                        enforce_db_file_permissions(db_path)
                    finally:
                        if not released:
                            released = True
                            lock.release()

            eng.dispose = _dispose_with_unlock  # type: ignore[method-assign]
            ownership_transferred = True
        return eng
    except BaseException:
        if eng is not None:
            try:
                eng.dispose()
            except BaseException:
                # Preserve the original setup error; cleanup is best effort.
                pass
        raise
    finally:
        if lock is not None and not ownership_transferred:
            lock.release()


def _sqlite_path_for_bind(bind: object | None) -> Path | None:
    if bind is None:
        return None
    url = getattr(bind, "url", None)
    if url is None:
        eng = getattr(bind, "engine", None)
        url = getattr(eng, "url", None)
    if url is None:
        return None
    if (url.get_backend_name() or "").lower() != "sqlite":
        return None
    db_name = url.database
    if not db_name or db_name == ":memory:":
        return None
    return Path(db_name)


class LockingSession(Session):
    """Session subclass holding a shared advisory DB lock for its full open lifetime.

    Does NOT lock at module import time (so ``agentos db import`` never self-blocks
    on the default engine); acquires ``LOCK_SH`` when a session opens and releases
    it idempotently on ``close()``, context-manager exit, exception, or generator close.
    """

    def __init__(self, bind=None, **kw) -> None:
        self._agentos_db_lock: DatabaseAccessLock | None = None
        target_path = _sqlite_path_for_bind(bind)
        if target_path is not None:
            self._agentos_db_lock = DatabaseAccessLock.acquire_shared(target_path)
        try:
            super().__init__(bind=bind, **kw)
        except Exception:
            if self._agentos_db_lock is not None:
                self._agentos_db_lock.release()
                self._agentos_db_lock = None
            raise

    def close(self) -> None:
        lock = self._agentos_db_lock
        try:
            super().close()
        finally:
            if lock is not None:
                try:
                    target_db = _sqlite_path_for_bind(self.get_bind())
                    if target_db is not None:
                        enforce_db_file_permissions(target_db)
                finally:
                    self._agentos_db_lock = None
                    lock.release()


def create_session_factory(target_engine: Engine) -> sessionmaker[Session]:
    factory = sessionmaker(
        bind=target_engine,
        class_=LockingSession,
        autoflush=False,
        expire_on_commit=False,
    )
    return watch_sessions(factory)


@contextmanager
def open_db_session(
    *,
    cli_database: str | Path | None = None,
    env_database_url: str | None = None,
) -> Iterator[Session]:
    """Open a SQLAlchemy session and guarantee close + engine disposal on exit or error."""
    transient_engine = create_agentos_engine(
        cli_database=cli_database,
        env_database_url=env_database_url,
    )
    factory = create_session_factory(transient_engine)
    session = factory()
    try:
        yield session
    finally:
        try:
            session.close()
        finally:
            transient_engine.dispose()


@contextmanager
def session_scope(
    *,
    cli_database: str | Path | None = None,
    env_database_url: str | None = None,
) -> Iterator[Session]:
    """Transactional isolated session scope: commits on clean exit, rolls back on error."""
    with open_db_session(
        cli_database=cli_database,
        env_database_url=env_database_url,
    ) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise


settings = get_settings()
engine = create_engine(
    settings.database_url, connect_args={"check_same_thread": False}, hide_parameters=True
)
SessionLocal = watch_sessions(
    sessionmaker(
    bind=engine,
    class_=LockingSession,
    autoflush=False,
    expire_on_commit=False,
    )
)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
