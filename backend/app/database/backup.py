"""Verified, permission-restricted SQLite online backup and explicit restore."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.database.locking import DatabaseAccessLock, DatabaseLockError, lock_file_for_db
from app.database.session import DatabasePermissionError, enforce_db_file_permissions
from app.paths import AppPaths, resolve_app_paths


class DatabaseBackupError(RuntimeError):
    def __init__(self, message: str, *, reason_code: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(frozen=True)
class DatabaseBackupResult:
    path: Path
    sha256: str
    integrity_check: str
    tables: int
    rows: int


def _integrity(path: Path) -> tuple[str, int, int]:
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            result = str(con.execute("PRAGMA integrity_check").fetchone()[0])
            tables = int(
                con.execute(
                    "SELECT count(*) FROM sqlite_master "
                    "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchone()[0]
            )
            rows = 0
            for (name,) in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ):
                safe_name = str(name).replace('"', '""')
                rows += int(con.execute(f'SELECT count(*) FROM "{safe_name}"').fetchone()[0])
            return result, tables, rows
        finally:
            con.close()
    except sqlite3.Error as exc:
        raise DatabaseBackupError(
            f"Database integrity check failed ({type(exc).__name__}).",
            reason_code="DATABASE_INTEGRITY_CHECK_FAILED",
        ) from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _remove_sidecars(path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def _remove_with_sidecars(path: Path) -> None:
    _remove_sidecars(path)
    path.unlink(missing_ok=True)


def standalone_copy(source: sqlite3.Connection, target: Path) -> None:
    """Copy a database into one self-contained private file, without -wal or -shm files."""
    old_umask = os.umask(0o077)
    try:
        destination = sqlite3.connect(str(target), timeout=5)
        try:
            source.backup(destination)
            destination.commit()
            destination.execute("PRAGMA journal_mode=DELETE")
        finally:
            destination.close()
    finally:
        os.umask(old_umask)


class DatabaseBackupService:
    def __init__(self, app_paths: AppPaths | None = None) -> None:
        self.paths = app_paths or resolve_app_paths()

    def backup_with_held_lock(
        self,
        source: str | Path,
        *,
        lock: DatabaseAccessLock,
    ) -> DatabaseBackupResult:
        """Create a verified online snapshot while the caller holds a DB lock."""
        source_path = Path(source).expanduser().resolve()
        if not lock.is_held or lock.lock_path != lock_file_for_db(source_path):
            raise DatabaseBackupError(
                "A held database lock for the source path is required for backup.",
                reason_code="DATABASE_LOCK_REQUIRED",
            )
        if not source_path.is_file():
            raise DatabaseBackupError(
                "Database file does not exist.", reason_code="DATABASE_NOT_FOUND"
            )
        self.paths.ensure_directories()
        self.paths.backups_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
        target = self.paths.backups_dir / f"agentos.{stamp}.db"
        fd, temporary_name = tempfile.mkstemp(
            prefix=".agentos-backup-", suffix=".db", dir=self.paths.backups_dir
        )
        os.close(fd)
        temporary = Path(temporary_name)
        try:
            os.chmod(temporary, 0o600)
            src = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True, timeout=5)
            try:
                standalone_copy(src, temporary)
            finally:
                src.close()
            integrity, tables, rows = _integrity(temporary)
            if integrity != "ok":
                raise DatabaseBackupError(
                    "Backup failed SQLite integrity_check.", reason_code="DATABASE_BACKUP_INVALID"
                )
            os.replace(temporary, target)
            _remove_sidecars(target)
            enforce_db_file_permissions(target, mode=0o600)
            return DatabaseBackupResult(target, _sha256(target), integrity, tables, rows)
        except DatabaseBackupError:
            raise
        except DatabasePermissionError as exc:
            raise DatabaseBackupError(str(exc), reason_code=exc.reason_code) from exc
        except (OSError, sqlite3.Error) as exc:
            raise DatabaseBackupError(
                f"Database backup failed ({type(exc).__name__}).",
                reason_code="DATABASE_BACKUP_FAILED",
            ) from exc
        finally:
            _remove_with_sidecars(temporary)

    def backup(self, source: str | Path | None = None) -> DatabaseBackupResult:
        source_path = Path(source or self.paths.database_path).expanduser().resolve()
        if not source_path.is_file():
            raise DatabaseBackupError(
                "Database file does not exist.", reason_code="DATABASE_NOT_FOUND"
            )
        try:
            lock = DatabaseAccessLock.acquire_shared(source_path)
        except DatabaseLockError as exc:
            raise DatabaseBackupError(str(exc), reason_code=exc.reason_code) from exc
        try:
            return self.backup_with_held_lock(source_path, lock=lock)
        finally:
            lock.release()

    def restore(
        self, backup: str | Path, *, destination: str | Path | None = None
    ) -> DatabaseBackupResult:
        source = Path(backup).expanduser().resolve()
        target = Path(destination or self.paths.database_path).expanduser().resolve()
        if not source.is_file():
            raise DatabaseBackupError("Backup file does not exist.", reason_code="BACKUP_NOT_FOUND")
        integrity, _, _ = _integrity(source)
        if integrity != "ok":
            raise DatabaseBackupError(
                "Backup failed SQLite integrity_check.", reason_code="BACKUP_INVALID"
            )
        if source == target:
            raise DatabaseBackupError(
                "Backup and destination must be different files.",
                reason_code="RESTORE_SOURCE_EQUALS_DESTINATION",
            )
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            lock = DatabaseAccessLock.acquire_exclusive(target)
        except DatabaseLockError as exc:
            raise DatabaseBackupError(str(exc), reason_code=exc.reason_code) from exc
        temporary = target.with_name(f".{target.name}.restore-{os.getpid()}.tmp")
        try:
            if target.exists():
                # Preserve the exact latest state while holding the exclusive lock.
                self.backup_with_held_lock(target, lock=lock)
            src = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=5)
            try:
                standalone_copy(src, temporary)
            finally:
                src.close()
            integrity, tables, rows = _integrity(temporary)
            if integrity != "ok":
                raise DatabaseBackupError(
                    "Restored copy failed integrity_check.", reason_code="RESTORE_INVALID"
                )
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
            # Remove stale WAL/SHM sidecars so old frames cannot corrupt the restored snapshot.
            Path(f"{target}-wal").unlink(missing_ok=True)
            Path(f"{target}-shm").unlink(missing_ok=True)
            enforce_db_file_permissions(target, mode=0o600)
            return DatabaseBackupResult(target, _sha256(target), integrity, tables, rows)
        except DatabaseBackupError:
            raise
        except DatabasePermissionError as exc:
            raise DatabaseBackupError(str(exc), reason_code=exc.reason_code) from exc
        except (OSError, sqlite3.Error) as exc:
            raise DatabaseBackupError(
                f"Database restore failed ({type(exc).__name__}).",
                reason_code="DATABASE_RESTORE_FAILED",
            ) from exc
        finally:
            lock.release()
            _remove_with_sidecars(temporary)
