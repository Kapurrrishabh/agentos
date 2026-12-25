"""Explicit, backup-first, transactional legacy SQLite database import service.

Stage 1 / Stage 1R1 contract:
- Never silently copies, merges, migrates, overwrites, or deletes any database.
- Acquires an exclusive non-blocking advisory lock (coordinated with shared locks
  held by normal engines, CLI sessions, and MCP servers) BEFORE inspecting,
  backing up, verifying, or atomically replacing the destination.
- Validates core tables/columns and revision-specific schema inventory for both
  source and existing destination databases.
- Fails closed on conflict-scan errors with ``CONFLICT_CHECK_FAILED``.
- Never prints or logs secrets/credential values.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.database.locking import DatabaseAccessLock, DatabaseLockError
from app.paths import AppPaths, resolve_app_paths
from app.security.redaction import SecretRedactor

SQLITE_MAGIC_HEADER = b"SQLite format 3\x00"

# Ordered Alembic revision lineage bundled with AgentOS.
REVISION_ORDER: tuple[str, ...] = (
    "3b9182ebb27b",
    "4d1713ecb7b2",
    "63bc7714170a",
    "a8f4c2d6e901",
    "b7e1c9d4f602",
    "c9d2a730f114",
    "d4e2f8a1b305",
    "e5f3a9b2c406",
    "f6a4b1c3d507",
    "a7b5c2d4e608",
    "b8c6d3e5f709",
    "c9d7e4f6a810",
    "e2b7a9c4d815",
    "f3c8a1d5b926",
)

KNOWN_ALEMBIC_REVISIONS: frozenset[str] = frozenset(REVISION_ORDER)

# Core schema required for every accepted AgentOS DB (including legacy unversioned DBs).
CORE_REQUIRED_COLUMNS: dict[str, frozenset[str]] = {
    "projects": frozenset({"id", "name", "root_path"}),
    "tasks": frozenset({"id", "project_id", "name", "status"}),
}

# Incremental required tables and columns introduced by each Alembic revision.
REVISION_SCHEMA_DELTAS: dict[str, tuple[tuple[str, ...], dict[str, frozenset[str]]]] = {
    "3b9182ebb27b": (
        (
            "agents",
            "approvals",
            "artifacts",
            "audit_logs",
            "messages",
            "projects",
            "provider_events",
            "provider_usage",
            "providers",
            "sessions",
            "task_dependencies",
            "tasks",
            "workspaces",
        ),
        {
            "projects": frozenset({"id", "name", "root_path"}),
            "tasks": frozenset({"id", "project_id", "name", "status"}),
        },
    ),
    "4d1713ecb7b2": (("provider_turns",), {}),
    "63bc7714170a": (
        (),
        {"approvals": frozenset({"expires_at", "resolved_by", "risk_classification"})},
    ),
    "a8f4c2d6e901": (
        ("task_checkpoints",),
        {"tasks": frozenset({"error_message", "retry_count"})},
    ),
    "b7e1c9d4f602": ((), {"workspaces": frozenset({"file_ownership_json"})}),
    "c9d2a730f114": (
        (),
        {"messages": frozenset({"last_delivery_error", "reply_to_message_id"})},
    ),
    "d4e2f8a1b305": (
        (
            "file_ownerships",
            "integration_approval_history",
            "integration_checks",
            "integration_proposals",
            "workspace_locks",
        ),
        {},
    ),
    "e5f3a9b2c406": (
        (
            "model_profiles",
            "model_usage_snapshots",
            "rate_limit_events",
            "routing_decisions",
            "worker_runs",
        ),
        {},
    ),
    "f6a4b1c3d507": (
        (
            "graph_sync_states",
            "memory_outbox",
            "memory_proposals",
            "model_eligibilities",
        ),
        {},
    ),
    "a7b5c2d4e608": (("provider_credentials",), {}),
    "b8c6d3e5f709": (("verification_command_approvals",), {}),
    "c9d7e4f6a810": ((), {}),
    "e2b7a9c4d815": (
        ("context_records", "project_issues"),
        {
            "tasks": frozenset({"contract_json"}),
            "routing_decisions": frozenset({"outcome_json"}),
            "memory_outbox": frozenset({"event_key", "sequence"}),
        },
    ),
    "f3c8a1d5b926": (("lessons",), {}),
}


class DatabaseImportError(RuntimeError):
    """Raised when an explicit database import cannot safely complete."""

    def __init__(
        self,
        message: str,
        *,
        reason_code: str,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.details = dict(details or {})


class DatabaseImportResult(BaseModel):
    """Truthful structured summary returned by ``DatabaseImportService.import_database``."""

    model_config = ConfigDict(extra="forbid")

    source_path: str
    destination_path: str
    source_sha256: str
    destination_sha256: str
    backup_path: str | None = None
    backup_sha256: str | None = None
    source_alembic_revision: str | None = None
    destination_alembic_revision: str | None = None
    source_table_count: int
    destination_table_count: int
    integrity_check: str
    replaced_existing: bool
    conflicts: list[str] = Field(default_factory=list)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _open_readonly(path: Path) -> sqlite3.Connection:
    uri = f"file:{path.as_posix()}?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=5.0)


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _inspect_sqlite_schema(path: Path) -> tuple[str, int, str | None, dict[str, set[str]]]:
    """Read-only inspection returning ``(integrity, table_count, alembic_rev, table_columns)``."""
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_readonly(path)
        integrity_row = conn.execute("PRAGMA integrity_check").fetchone()
        integrity = str(integrity_row[0]) if integrity_row else "error"
        table_names = [
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        table_columns: dict[str, set[str]] = {}
        for tname in table_names:
            cols = {
                str(r[1])
                for r in conn.execute(f"PRAGMA table_info({_quote_ident(tname)})").fetchall()
            }
            table_columns[tname] = cols
        alembic_rev: str | None = None
        if "alembic_version" in table_columns:
            row = conn.execute("SELECT version_num FROM alembic_version LIMIT 1").fetchone()
            alembic_rev = str(row[0]) if row and row[0] is not None else None
        return integrity, len(table_columns), alembic_rev, table_columns
    finally:
        if conn is not None:
            conn.close()


def _required_schema_for_revision(alembic_rev: str | None) -> tuple[set[str], dict[str, set[str]]]:
    """Return ``(required_tables, required_columns_by_table)`` for an accepted revision."""
    req_tables: set[str] = set(CORE_REQUIRED_COLUMNS.keys())
    req_columns: dict[str, set[str]] = {
        tbl: set(cols) for tbl, cols in CORE_REQUIRED_COLUMNS.items()
    }
    if alembic_rev is None:
        return req_tables, req_columns
    idx = REVISION_ORDER.index(alembic_rev)
    for rev in REVISION_ORDER[: idx + 1]:
        added_tables, added_cols = REVISION_SCHEMA_DELTAS[rev]
        req_tables.update(added_tables)
        for tbl, cols in added_cols.items():
            req_columns.setdefault(tbl, set()).update(cols)
    return req_tables, req_columns


def _validate_agentos_schema(
    alembic_rev: str | None,
    table_columns: dict[str, set[str]],
    *,
    reason_code: str,
    label: str,
) -> None:
    """Validate that a DB satisfies core AgentOS tables/columns and claimed revision schema."""
    if alembic_rev is not None and alembic_rev not in KNOWN_ALEMBIC_REVISIONS:
        raise DatabaseImportError(
            f"{label} database has unknown or incompatible Alembic revision: {alembic_rev}",
            reason_code=reason_code,
        )
    req_tables, req_columns = _required_schema_for_revision(alembic_rev)
    missing_tables = sorted(t for t in req_tables if t not in table_columns)
    if missing_tables:
        raise DatabaseImportError(
            f"{label} database is missing required AgentOS tables: {', '.join(missing_tables)}",
            reason_code=reason_code,
        )
    missing_cols: list[str] = []
    for tbl, cols in sorted(req_columns.items()):
        present = table_columns.get(tbl, set())
        absent = sorted(c for c in cols if c not in present)
        if absent:
            missing_cols.append(f"{tbl}({', '.join(absent)})")
    if missing_cols:
        raise DatabaseImportError(
            f"{label} database is missing required columns: {'; '.join(missing_cols)}",
            reason_code=reason_code,
        )


def _is_sqlite_file(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            header = fh.read(len(SQLITE_MAGIC_HEADER))
        return header == SQLITE_MAGIC_HEADER
    except OSError:
        return False


def _detect_project_conflicts(source_path: Path, dest_path: Path) -> list[str]:
    """Detect overlapping project IDs or root paths between source and destination.

    Fails closed by raising ``DatabaseImportError(reason_code='CONFLICT_CHECK_FAILED')``
    whenever conflict inspection cannot complete reliably.
    """
    redactor = SecretRedactor()
    conflicts: list[str] = []
    src_conn: sqlite3.Connection | None = None
    dst_conn: sqlite3.Connection | None = None
    try:
        src_conn = _open_readonly(source_path)
        dst_conn = _open_readonly(dest_path)
        for conn, label in ((src_conn, "source"), (dst_conn, "destination")):
            cols = {
                str(r[1]) for r in conn.execute("PRAGMA table_info(\"projects\")").fetchall()
            }
            if not {"id", "root_path"}.issubset(cols):
                raise DatabaseImportError(
                    f"Conflict check failed: {label} projects table is missing required columns.",
                    reason_code="CONFLICT_CHECK_FAILED",
                )

        src_rows = src_conn.execute("SELECT id, root_path FROM projects").fetchall()
        dst_rows = dst_conn.execute("SELECT id, root_path FROM projects").fetchall()
        dst_ids = {str(r[0]) for r in dst_rows}
        dst_roots = {str(r[1]) for r in dst_rows}
        for pid, root_path in src_rows:
            if str(pid) in dst_ids:
                conflicts.append(redactor.redact_text(f"duplicate_project_id:{pid}"))
            if str(root_path) in dst_roots:
                conflicts.append(redactor.redact_text(f"duplicate_project_root:{root_path}"))
        return conflicts
    except DatabaseImportError:
        raise
    except sqlite3.Error as exc:
        raise DatabaseImportError(
            f"Conflict check failed due to SQLite error: {type(exc).__name__}",
            reason_code="CONFLICT_CHECK_FAILED",
        ) from exc
    finally:
        if src_conn is not None:
            src_conn.close()
        if dst_conn is not None:
            dst_conn.close()


def _sqlite_backup_copy(source_path: Path, target_path: Path) -> None:
    """Create a consistent SQLite snapshot via the native backup API without mutating source."""
    from app.database.backup import standalone_copy

    src_conn = _open_readonly(source_path)
    try:
        standalone_copy(src_conn, target_path)
    finally:
        src_conn.close()


class DatabaseImportService:
    """Performs explicit, backup-first, atomic SQLite imports with strict validation."""

    def import_database(
        self,
        source: str | Path,
        *,
        destination: str | Path | None = None,
        replace: bool = False,
        app_paths: AppPaths | None = None,
    ) -> DatabaseImportResult:
        paths = app_paths or resolve_app_paths()
        raw_source = Path(source).expanduser()
        if not raw_source.exists() and not raw_source.is_symlink():
            raise DatabaseImportError(
                f"Source database does not exist: {raw_source}",
                reason_code="SOURCE_NOT_FOUND",
            )
        try:
            src_st = os.lstat(raw_source)
        except OSError as exc:
            raise DatabaseImportError(
                f"Source database cannot be inspected: {type(exc).__name__}",
                reason_code="SOURCE_NOT_FOUND",
            ) from exc
        if stat.S_ISLNK(src_st.st_mode) or not stat.S_ISREG(src_st.st_mode):
            raise DatabaseImportError(
                "Source database must be a regular non-symlink file.",
                reason_code="SOURCE_NOT_REGULAR_FILE",
            )

        src_path = raw_source.resolve(strict=True)
        dest_path = (
            Path(destination).expanduser().resolve(strict=False)
            if destination is not None
            else paths.database_path.resolve(strict=False)
        )

        if src_path == dest_path:
            raise DatabaseImportError(
                "Source and destination database paths must differ.",
                reason_code="SOURCE_EQUALS_DESTINATION",
            )
        if dest_path.exists():
            try:
                if os.path.samefile(src_path, dest_path):
                    raise DatabaseImportError(
                        "Source and destination refer to the same file.",
                        reason_code="SOURCE_EQUALS_DESTINATION",
                    )
            except OSError:
                pass

        if not _is_sqlite_file(src_path):
            raise DatabaseImportError(
                "Source file is not a valid SQLite 3 database.",
                reason_code="SOURCE_NOT_SQLITE",
            )

        try:
            src_integrity, src_table_count, src_rev, src_schema = _inspect_sqlite_schema(src_path)
        except sqlite3.DatabaseError as exc:
            raise DatabaseImportError(
                f"Source file failed to open as a SQLite database: {type(exc).__name__}",
                reason_code="SOURCE_NOT_SQLITE",
            ) from exc

        if src_integrity.lower() != "ok":
            raise DatabaseImportError(
                f"Source database failed PRAGMA integrity_check: {src_integrity}",
                reason_code="SOURCE_DB_CORRUPT",
            )

        _validate_agentos_schema(
            src_rev,
            src_schema,
            reason_code="SOURCE_DB_INCOMPATIBLE",
            label="Source",
        )

        # Ensure destination parent & backups directory exist with restrictive perms.
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        paths.backups_dir.mkdir(parents=True, exist_ok=True)
        for directory in (dest_path.parent, paths.backups_dir):
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass

        try:
            db_lock = DatabaseAccessLock.acquire_exclusive(dest_path, nonblocking=True)
        except DatabaseLockError as exc:
            raise DatabaseImportError(
                str(exc),
                reason_code="DESTINATION_IN_USE",
            ) from None

        with db_lock:
            dest_exists = dest_path.exists()
            conflicts: list[str] = []
            dest_rev_before: str | None = None
            if dest_exists:
                if not _is_sqlite_file(dest_path):
                    raise DatabaseImportError(
                        "Existing destination file is not a valid SQLite 3 database.",
                        reason_code="DESTINATION_DB_INCOMPATIBLE",
                    )
                try:
                    dst_pre_integrity, _dt, dest_rev_before, dst_pre_schema = (
                        _inspect_sqlite_schema(dest_path)
                    )
                except sqlite3.Error as exc:
                    raise DatabaseImportError(
                        f"Existing destination database could not be inspected: "
                        f"{type(exc).__name__}",
                        reason_code="DESTINATION_DB_INCOMPATIBLE",
                    ) from exc
                if dst_pre_integrity.lower() != "ok":
                    raise DatabaseImportError(
                        f"Existing destination database failed PRAGMA integrity_check: "
                        f"{dst_pre_integrity}",
                        reason_code="DESTINATION_DB_INCOMPATIBLE",
                    )
                _validate_agentos_schema(
                    dest_rev_before,
                    dst_pre_schema,
                    reason_code="DESTINATION_DB_INCOMPATIBLE",
                    label="Destination",
                )

                conflicts = _detect_project_conflicts(src_path, dest_path)
                if not replace:
                    raise DatabaseImportError(
                        f"Destination database already exists at {dest_path}. "
                        "Re-run with explicit --replace after reviewing conflicts.",
                        reason_code="DESTINATION_EXISTS",
                        details={"conflicts": conflicts, "destination_path": str(dest_path)},
                    )

            source_sha256 = _sha256_file(src_path)
            backup_path: Path | None = None
            backup_sha256: str | None = None

            if dest_exists:
                stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
                backup_path = paths.backups_dir / f"{dest_path.stem}.backup.{stamp}.db"
                suffix = 1
                while backup_path.exists():
                    backup_path = paths.backups_dir / f"{dest_path.stem}.backup.{stamp}.{suffix}.db"
                    suffix += 1
                try:
                    _sqlite_backup_copy(dest_path, backup_path)
                    b_integrity, _bt, _br, _btables = _inspect_sqlite_schema(backup_path)
                    if b_integrity.lower() != "ok":
                        raise RuntimeError(f"backup integrity_check={b_integrity}")
                    backup_sha256 = _sha256_file(backup_path)
                    try:
                        os.chmod(backup_path, 0o600)
                    except OSError:
                        pass
                except Exception as exc:
                    if backup_path.exists():
                        try:
                            backup_path.unlink()
                        except OSError:
                            pass
                    raise DatabaseImportError(
                        f"Failed to create and verify destination backup: {type(exc).__name__}",
                        reason_code="BACKUP_FAILED",
                    ) from exc

            # Import transactionally into a same-filesystem temp file before atomic swap.
            tmp_path = dest_path.parent / f".{dest_path.name}.import.{os.getpid()}.tmp"
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
                _sqlite_backup_copy(src_path, tmp_path)
            except Exception as exc:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
                raise DatabaseImportError(
                    f"Failed to import source database into temporary file: {type(exc).__name__}",
                    reason_code="IMPORT_FAILED",
                ) from exc

            try:
                dst_integrity, dst_table_count, dst_rev, dst_schema = _inspect_sqlite_schema(
                    tmp_path
                )
                if dst_integrity.lower() != "ok":
                    raise DatabaseImportError(
                        f"Imported database failed integrity_check: {dst_integrity}",
                        reason_code="IMPORT_VERIFY_FAILED",
                    )
                if dst_rev != src_rev or dst_table_count != src_table_count:
                    raise DatabaseImportError(
                        "Imported database schema metadata does not match source.",
                        reason_code="IMPORT_VERIFY_FAILED",
                    )
                _validate_agentos_schema(
                    dst_rev,
                    dst_schema,
                    reason_code="IMPORT_VERIFY_FAILED",
                    label="Imported",
                )
                try:
                    os.chmod(tmp_path, 0o600)
                except OSError:
                    pass
                os.replace(tmp_path, dest_path)
                dest_sha256 = _sha256_file(dest_path)
            except DatabaseImportError:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
                raise
            except Exception as exc:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
                raise DatabaseImportError(
                    f"Failed to verify or atomically install imported database: "
                    f"{type(exc).__name__}",
                    reason_code="IMPORT_VERIFY_FAILED",
                ) from exc

            return DatabaseImportResult(
                source_path=str(src_path),
                destination_path=str(dest_path),
                source_sha256=source_sha256,
                destination_sha256=dest_sha256,
                backup_path=str(backup_path) if backup_path is not None else None,
                backup_sha256=backup_sha256,
                source_alembic_revision=src_rev,
                destination_alembic_revision=dst_rev if dst_rev is not None else dest_rev_before,
                source_table_count=src_table_count,
                destination_table_count=dst_table_count,
                integrity_check=dst_integrity,
                replaced_existing=dest_exists,
                conflicts=conflicts,
            )
