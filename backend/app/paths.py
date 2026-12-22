"""Canonical macOS-first application paths and SQLite database URL resolution.

Stage 1 boundaries:
- Resolves all AgentOS application paths under ``~/Library/Application Support/AgentOS/``
  unless an explicit ``AGENTOS_HOME`` override is set.
- Exposes ``projects_state_dir`` as a reserved path value only; runtime-state
  relocation belongs to Stage 2.
- Enforces database URL precedence:
  1. Explicit CLI ``--database`` override
  2. ``AGENTOS_DATABASE_URL`` environment variable
  3. Canonical ``AppPaths.database_path``
- Never implicitly falls back to a CWD-relative ``./agentos.db``.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

DEFAULT_AGENTOS_HOME = Path("~/Library/Application Support/AgentOS")
DEFAULT_DATABASE_FILENAME = "agentos.db"
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class ProjectStatePathError(ValueError):
    """Raised when a project ID or external project runtime-state path is invalid."""

    def __init__(self, message: str, *, reason_code: str = "PROJECT_STATE_PATH_INVALID") -> None:
        super().__init__(message)
        self.reason_code = reason_code


class DatabaseConfigError(ValueError):
    """Raised when a configured database URL or path is malformed or unsupported."""

    def __init__(self, message: str, *, reason_code: str = "INVALID_DATABASE_URL") -> None:
        super().__init__(message)
        self.reason_code = reason_code


class AppPaths(BaseModel):
    """Immutable canonical directory and database layout for AgentOS."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    root_dir: Path
    data_dir: Path
    database_path: Path
    config_dir: Path
    logs_dir: Path
    backups_dir: Path
    # Reserved path value only; project runtime-state relocation belongs to Stage 2.
    projects_state_dir: Path

    def ensure_directories(self, *, mode: int = 0o700) -> None:
        """Create only required AgentOS-owned directories with restrictive permissions."""
        for directory in (
            self.root_dir,
            self.data_dir,
            self.config_dir,
            self.logs_dir,
            self.backups_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(directory, mode)
            except OSError:
                pass


def resolve_app_paths(*, agentos_home: str | Path | None = None) -> AppPaths:
    """Resolve canonical AgentOS paths independent of the current working directory."""
    raw_home = (
        agentos_home
        if agentos_home is not None
        else os.environ.get("AGENTOS_HOME", "").strip() or DEFAULT_AGENTOS_HOME
    )
    root = Path(raw_home).expanduser().resolve(strict=False)
    data_dir = root
    return AppPaths(
        root_dir=root,
        data_dir=data_dir,
        database_path=data_dir / DEFAULT_DATABASE_FILENAME,
        config_dir=root / "config",
        logs_dir=root / "logs",
        backups_dir=root / "backups",
        projects_state_dir=root / "projects",
    )


def _sqlite_url_for_path(db_path: Path) -> str:
    resolved = db_path.expanduser().resolve(strict=False)
    return f"sqlite:///{resolved}"


def validate_sqlite_database_url(
    raw_url: str, *, source: str = "config"
) -> tuple[str, Path | None]:
    """Validate a SQLAlchemy URL and enforce SQLite-only Stage 1 support.

    Returns ``(normalized_url, resolved_sqlite_path_or_none_for_memory)``.
    Never prints credentials embedded in rejected URLs.
    """
    if not isinstance(raw_url, str) or not raw_url.strip() or "\x00" in raw_url:
        raise DatabaseConfigError(
            f"Empty or malformed database URL supplied via {source}.",
            reason_code="INVALID_DATABASE_URL",
        )
    text = raw_url.strip()
    try:
        parsed = make_url(text)
    except ArgumentError:
        raise DatabaseConfigError(
            f"Invalid SQLAlchemy database URL supplied via {source}.",
            reason_code="INVALID_DATABASE_URL",
        ) from None

    backend = (parsed.get_backend_name() or "").lower()
    if backend != "sqlite":
        raise DatabaseConfigError(
            f"Unsupported database backend '{backend}' supplied via {source}; "
            "AgentOS requires sqlite.",
            reason_code="UNSUPPORTED_DATABASE_BACKEND",
        )

    db_name = parsed.database
    if db_name is None or db_name == "":
        raise DatabaseConfigError(
            f"SQLite URL supplied via {source} is missing a database path.",
            reason_code="INVALID_DATABASE_URL",
        )
    if db_name == ":memory:":
        return "sqlite:///:memory:", None

    db_path = Path(db_name).expanduser()
    if not db_path.is_absolute():
        # Reject ambiguous relative SQLite URLs so AgentOS never creates CWD-local split-brain DBs.
        raise DatabaseConfigError(
            f"Relative SQLite database URL supplied via {source} is forbidden; "
            "use an absolute path or canonical AppPaths.",
            reason_code="INVALID_DATABASE_URL",
        )
    resolved = db_path.resolve(strict=False)
    return f"sqlite:///{resolved}", resolved


def resolve_database_url(
    *,
    cli_database: str | Path | None = None,
    env_database_url: str | None = None,
    app_paths: AppPaths | None = None,
) -> tuple[str, Path | None]:
    """Resolve authoritative SQLite DB URL using strict precedence.

    1. Explicit CLI ``--database`` override (file path or ``sqlite:///...`` URL)
    2. ``AGENTOS_DATABASE_URL`` environment variable
    3. Canonical ``AppPaths.database_path``
    """
    if cli_database is not None:
        raw_cli = os.fspath(cli_database).strip()
        if not raw_cli or "\x00" in raw_cli:
            raise DatabaseConfigError(
                "CLI --database override must be a non-empty valid path or SQLite URL.",
                reason_code="INVALID_DATABASE_URL",
            )
        if "://" in raw_cli:
            return validate_sqlite_database_url(raw_cli, source="--database")
        resolved = Path(raw_cli).expanduser().resolve(strict=False)
        return _sqlite_url_for_path(resolved), resolved

    raw_env = (
        env_database_url
        if env_database_url is not None
        else os.environ.get("AGENTOS_DATABASE_URL", "")
    ).strip()
    if raw_env:
        return validate_sqlite_database_url(raw_env, source="AGENTOS_DATABASE_URL")

    paths = app_paths or resolve_app_paths()
    return _sqlite_url_for_path(paths.database_path), paths.database_path


def validate_project_id(project_id: str) -> str:
    """Validate a stable AgentOS project ID before deriving an external state directory."""
    if not isinstance(project_id, str) or "\x00" in project_id:
        raise ProjectStatePathError(
            "Project ID must be a non-empty string.",
            reason_code="PROJECT_STATE_PATH_INVALID",
        )
    if (
        project_id != project_id.strip()
        or "/" in project_id
        or "\\" in project_id
        or ".." in project_id
        or project_id in {"", "."}
        or not _PROJECT_ID_RE.match(project_id)
    ):
        raise ProjectStatePathError(
            f"Invalid project ID for external state directory: {project_id!r}",
            reason_code="PROJECT_STATE_PATH_INVALID",
        )
    return project_id


def deterministic_project_state_id(project_root: str | Path) -> str:
    """Derive a stable fallback state ID from canonical project root when no DB ID is given."""
    resolved = str(Path(project_root).expanduser().resolve(strict=False))
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:24]
    return f"repo-{digest}"


def resolve_project_state_dir(
    project_id: str,
    *,
    app_paths: AppPaths | None = None,
    create: bool = False,
    mode: int = 0o700,
) -> Path:
    """Resolve ``<AppPaths.projects_state_dir>/<project_id>`` rejecting symlink/path escapes."""
    clean_id = validate_project_id(project_id)
    paths = app_paths or resolve_app_paths()
    raw_root = paths.root_dir
    raw_projects = paths.projects_state_dir

    # Reject symlinks anywhere along the AgentOS projects-state boundary.
    if raw_projects.is_symlink():
        raise ProjectStatePathError(
            "External projects state root must not be a symlink.",
            reason_code="PROJECT_STATE_PATH_INVALID",
        )
    base = raw_projects.resolve(strict=False)
    root_resolved = raw_root.resolve(strict=False)
    if not base.is_relative_to(root_resolved):
        raise ProjectStatePathError(
            "External projects state root resolves outside AgentOS home.",
            reason_code="PROJECT_STATE_PATH_INVALID",
        )

    raw_candidate = base / clean_id
    if raw_candidate.is_symlink():
        raise ProjectStatePathError(
            "Project state directory must not be a symlink.",
            reason_code="PROJECT_STATE_PATH_INVALID",
        )
    candidate = raw_candidate.resolve(strict=False)
    if not candidate.is_relative_to(base) or candidate == base:
        raise ProjectStatePathError(
            "Project state directory escapes AgentOS projects state root.",
            reason_code="PROJECT_STATE_PATH_INVALID",
        )
    if create:
        for directory in (raw_root, base, candidate):
            if directory.is_symlink():
                raise ProjectStatePathError(
                    "Refusing to create state directory through a symlink.",
                    reason_code="PROJECT_STATE_PATH_INVALID",
                )
            directory.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(directory, mode)
            except OSError:
                pass
    return candidate
