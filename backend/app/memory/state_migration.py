"""Explicit, previewable, backup-first, idempotent migration for legacy ``.agentos/`` state.

Stage 2 contract:
- Moves/copies ONLY AgentOS-generated subtrees from ``<repo>/.agentos/`` into
  ``~/Library/Application Support/AgentOS/projects/<project_id>/`` (or ``AGENTOS_HOME``).
- Preserves user-authored files (``AGENTS.md``, ``GEMINI.md``,
  ``.github/copilot-instructions.md``, repository source files) untouched.
- Never silently deletes original ``<repo>/.agentos/`` files.
- Creates a verified backup archive under ``AppPaths.backups_dir`` before writing.
- Idempotent: skips destination files with matching SHA-256; raises
  ``PROJECT_STATE_CONFLICT`` on differing files unless ``overwrite=True``.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.paths import AppPaths, resolve_app_paths, resolve_project_state_dir

GENERATED_ENTRIES: tuple[str, ...] = (
    "memory",
    "rules",
    "context",
    "graph",
    "runs",
    "workflows",
    "implementation_state.json",
)


class ProjectStateMigrationError(RuntimeError):
    """Raised when explicit migration of generated project runtime state cannot proceed."""

    def __init__(self, message: str, *, reason_code: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


class ProjectStateMigrationResult(BaseModel):
    """Structured result summarizing a dry-run or executed project-state migration."""

    model_config = ConfigDict(extra="forbid")

    project_id: str
    repo_root: str
    source_dir: str
    destination_dir: str
    dry_run: bool
    backup_path: str | None = None
    backup_sha256: str | None = None
    copied_files: list[str] = Field(default_factory=list)
    skipped_identical: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    preserved_user_files: list[str] = Field(default_factory=list)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _collect_generated_files(source_dir: Path) -> list[tuple[Path, str]]:
    """Collect regular non-symlink generated files under allowed subtrees."""
    items: list[tuple[Path, str]] = []
    for entry_name in GENERATED_ENTRIES:
        candidate = source_dir / entry_name
        if not candidate.exists() or candidate.is_symlink():
            continue
        if candidate.is_file():
            items.append((candidate, entry_name))
        elif candidate.is_dir():
            for child in sorted(candidate.rglob("*")):
                if child.is_symlink() or not child.is_file():
                    continue
                rel = child.relative_to(source_dir).as_posix()
                items.append((child, rel))
    return items


def _create_verified_backup(
    files: list[tuple[Path, str]],
    source_dir: Path,
    backups_dir: Path,
    project_id: str,
) -> tuple[Path, str]:
    backups_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(backups_dir, 0o700)
    except OSError:
        pass
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_path = backups_dir / f"project-state-{project_id}-{stamp}.tar.gz"
    suffix = 1
    while backup_path.exists():
        backup_path = backups_dir / f"project-state-{project_id}-{stamp}.{suffix}.tar.gz"
        suffix += 1
    try:
        with tarfile.open(backup_path, "w:gz") as tar:
            for src_file, rel in files:
                tar.add(src_file, arcname=rel, recursive=False)
        # Verify archive readability.
        with tarfile.open(backup_path, "r:gz") as tar:
            members = tar.getnames()
        if len(members) != len(files):
            raise RuntimeError("Backup archive member count mismatch.")
        try:
            os.chmod(backup_path, 0o600)
        except OSError:
            pass
        return backup_path, _sha256_file(backup_path)
    except Exception as exc:
        if backup_path.exists():
            try:
                backup_path.unlink()
            except OSError:
                pass
        raise ProjectStateMigrationError(
            f"Failed to create verified backup of legacy .agentos state: {type(exc).__name__}",
            reason_code="PROJECT_STATE_BACKUP_FAILED",
        ) from exc


class ProjectStateMigrationService:
    """Migrates legacy ``<repo>/.agentos/`` generated state to external ``AppPaths`` storage."""

    def migrate(
        self,
        *,
        project_id: str,
        repo_root: str | Path,
        app_paths: AppPaths | None = None,
        dry_run: bool = False,
        overwrite: bool = False,
    ) -> ProjectStateMigrationResult:
        paths = app_paths or resolve_app_paths()
        root = Path(repo_root).expanduser().resolve(strict=False)
        source_dir = root / ".agentos"
        dest_dir = resolve_project_state_dir(
            project_id,
            app_paths=paths,
            create=not dry_run,
        )

        preserved_user_files = [
            rel
            for rel in ("AGENTS.md", "GEMINI.md", ".github/copilot-instructions.md")
            if (root / rel).exists()
        ]

        if not source_dir.exists() or not source_dir.is_dir():
            return ProjectStateMigrationResult(
                project_id=project_id,
                repo_root=str(root),
                source_dir=str(source_dir),
                destination_dir=str(dest_dir),
                dry_run=dry_run,
                preserved_user_files=preserved_user_files,
            )

        if source_dir.is_symlink():
            raise ProjectStateMigrationError(
                "Legacy .agentos source directory must not be a symlink.",
                reason_code="PROJECT_STATE_PATH_INVALID",
            )

        files = _collect_generated_files(source_dir)
        to_copy: list[tuple[Path, str, Path]] = []
        skipped_identical: list[str] = []
        conflicts: list[str] = []

        for src_file, rel in files:
            target = dest_dir / rel
            if target.exists():
                if target.is_symlink():
                    raise ProjectStateMigrationError(
                        f"Destination state file is a symlink: {rel}",
                        reason_code="PROJECT_STATE_PATH_INVALID",
                    )
                if _sha256_file(src_file) == _sha256_file(target):
                    skipped_identical.append(rel)
                    continue
                conflicts.append(rel)
                if not overwrite:
                    continue
            to_copy.append((src_file, rel, target))

        if conflicts and not overwrite:
            raise ProjectStateMigrationError(
                f"Destination state conflicts with legacy files: {', '.join(conflicts)}",
                reason_code="PROJECT_STATE_CONFLICT",
            )

        if dry_run or not to_copy:
            return ProjectStateMigrationResult(
                project_id=project_id,
                repo_root=str(root),
                source_dir=str(source_dir),
                destination_dir=str(dest_dir),
                dry_run=dry_run,
                copied_files=[rel for _, rel, _ in to_copy],
                skipped_identical=skipped_identical,
                conflicts=conflicts,
                preserved_user_files=preserved_user_files,
            )

        # Backup-first before modifying destination state.
        backup_path, backup_sha = _create_verified_backup(
            files, source_dir, paths.backups_dir, project_id
        )

        copied: list[str] = []
        try:
            for src_file, rel, target in to_copy:
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.chmod(target.parent, 0o700)
                except OSError:
                    pass
                fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".state_tmp_")
                try:
                    os.close(fd)
                    shutil.copy2(src_file, tmp_name)
                    if _sha256_file(Path(tmp_name)) != _sha256_file(src_file):
                        raise RuntimeError(f"Checksum mismatch after copying {rel}")
                    try:
                        os.chmod(tmp_name, 0o600)
                    except OSError:
                        pass
                    os.replace(tmp_name, target)
                except Exception:
                    if os.path.exists(tmp_name):
                        os.unlink(tmp_name)
                    raise
                copied.append(rel)
        except Exception as exc:
            raise ProjectStateMigrationError(
                f"Project state migration failed: {type(exc).__name__}",
                reason_code="PROJECT_STATE_MIGRATION_FAILED",
            ) from exc

        return ProjectStateMigrationResult(
            project_id=project_id,
            repo_root=str(root),
            source_dir=str(source_dir),
            destination_dir=str(dest_dir),
            dry_run=False,
            backup_path=str(backup_path),
            backup_sha256=backup_sha,
            copied_files=copied,
            skipped_identical=skipped_identical,
            conflicts=conflicts,
            preserved_user_files=preserved_user_files,
        )
