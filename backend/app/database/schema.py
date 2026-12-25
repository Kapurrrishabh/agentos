"""The database schema version this build works with, and the one upgrade path to it."""

from __future__ import annotations

import os
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from app.database.backup import DatabaseBackupError, DatabaseBackupService, standalone_copy
from app.database.locking import DatabaseAccessLock, DatabaseLockError
from app.database.session import (
    DatabasePermissionError,
    enforce_db_file_permissions,
    ensure_private_db_file,
)
from app.paths import AppPaths, resolve_app_paths

# Must equal the newest file in alembic/versions; a test checks it.
SCHEMA_REVISION = "f3c8a1d5b926"


class DatabaseUpgradeError(RuntimeError):
    def __init__(self, message: str, *, reason_code: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(frozen=True)
class DatabaseUpgradeResult:
    path: Path
    previous_revision: str | None
    revision: str
    backup_path: Path | None


def current_revision(path: Path) -> str | None:
    """Read the schema version without changing the file. ``None`` means it has none."""
    if not path.is_file() or path.stat().st_size == 0:
        return None
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        row = connection.execute("SELECT version_num FROM alembic_version").fetchone()
        return str(row[0]) if row else None
    except sqlite3.OperationalError:
        return None
    finally:
        connection.close()


def migration_config_path() -> Path:
    source = Path(__file__).resolve().parents[2] / "alembic.ini"
    packaged = Path(sys.prefix) / "share" / "agentos" / "alembic.ini"
    for candidate in (source, packaged):
        if candidate.is_file():
            return candidate
    raise DatabaseUpgradeError(
        "The packaged migrations were not found. Reinstall AgentOS.",
        reason_code="ALEMBIC_CONFIG_MISSING",
    )


def _put_back(backup: Path, path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)
    source = sqlite3.connect(f"file:{backup}?mode=ro", uri=True, timeout=5)
    try:
        temporary = path.with_name(f".{path.name}.rollback-{os.getpid()}.tmp")
        standalone_copy(source, temporary)
    finally:
        source.close()
    os.replace(temporary, path)


def upgrade_database(url: str, path: Path, *, app_paths: AppPaths | None = None) -> (
    DatabaseUpgradeResult
):
    """Bring exactly the database at ``path`` to the current schema, backing it up first."""
    from alembic.config import Config

    from alembic import command

    paths = app_paths or resolve_app_paths()
    paths.ensure_directories()
    config_path = migration_config_path()
    try:
        lock = DatabaseAccessLock.acquire_exclusive(path)
    except DatabaseLockError as exc:
        raise DatabaseUpgradeError(str(exc), reason_code=exc.reason_code) from exc
    backup_path: Path | None = None
    try:
        previous = current_revision(path)
        if path.is_file() and path.stat().st_size > 0:
            backup_path = DatabaseBackupService(paths).backup_with_held_lock(path, lock=lock).path
        ensure_private_db_file(path, mode=0o600)
        config = Config(str(config_path))
        config.set_main_option("script_location", str(config_path.parent / "alembic"))
        # Named explicitly, so the migration can never run on a different database.
        config.attributes["agentos_database_url"] = url
        old_umask = os.umask(0o077)
        try:
            command.upgrade(config, "head")
        except BaseException:
            # Also on Ctrl+C. SQLite keeps the steps that already ran, so go back to the state
            # before them.
            if backup_path is not None:
                _put_back(backup_path, path)
            else:
                for suffix in ("", "-wal", "-shm"):
                    Path(f"{path}{suffix}").unlink(missing_ok=True)
            raise
        finally:
            os.umask(old_umask)
            if path.exists():
                enforce_db_file_permissions(path, mode=0o600)
        return DatabaseUpgradeResult(path, previous, current_revision(path) or "", backup_path)
    except (DatabaseBackupError, DatabasePermissionError) as exc:
        code = exc.reason_code
        if isinstance(exc, DatabaseBackupError):
            code = f"UPGRADE_BACKUP_FAILED: {code}"
        raise DatabaseUpgradeError(str(exc), reason_code=code) from exc
    except DatabaseUpgradeError:
        raise
    except Exception as exc:
        raise DatabaseUpgradeError(
            f"The migration stopped ({type(exc).__name__}). "
            + (
                f"The database is as it was before; the backup is {backup_path}."
                if backup_path is not None
                else "Nothing was lost: the database was new."
            ),
            reason_code="DATABASE_UPGRADE_FAILED",
        ) from exc
    finally:
        lock.release()
