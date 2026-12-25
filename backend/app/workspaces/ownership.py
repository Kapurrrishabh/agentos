"""Central file ownership manager with path normalization, symlink safety, and conflict rules."""

from __future__ import annotations

import os
import posixpath
import unicodedata
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.alone import BusyError, alone
from app.core.dependents import step_name
from app.core.liveness import is_owner_alive, process_token
from app.core.owners import (
    CLAIMED,
    OPEN_SESSIONS,
    RUNS,
    close_dead_sessions,
    owner_of_session,
)
from app.database.models import (
    AuditLog,
    FileOwnership,
    Project,
    Task,
    TaskCheckpoint,
    TaskStatus,
    Workspace,
)
from app.database.models import Session as SessionRow
from app.security.file_policy import match_segment_glob
from app.security.git import IGNORED_UNTRACKED_DIRS, filters_from_worktree, run_git

# Brackets are ordinary characters, as in app/blog/[slug]/page.tsx; see _segment_to_regex.
GLOB_CHARS = frozenset("*?")
EntryKind = Literal["file", "directory", "glob"]
AccessMode = Literal["read", "write"]


class InvalidOwnershipPathError(ValueError):
    """Raised when a declared or accessed path escapes the authorized project root."""


class OwnershipConflictError(RuntimeError):
    """Raised when a requested ownership scope conflicts with an existing active claim."""

    def __init__(self, message: str, conflicts: list[dict[str, object]] | None = None) -> None:
        super().__init__(message)
        self.conflicts = conflicts or []


class OwnershipScope(BaseModel):
    task_id: str
    workspace_id: str
    write_paths: list[str] = Field(default_factory=list)
    read_paths: list[str] = Field(default_factory=list)
    session_id: str | None = None
    ttl_seconds: int | None = None


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _is_glob(path_text: str) -> bool:
    return any(ch in GLOB_CHARS for ch in path_text)


def _glob_static_prefix(pattern: str) -> str:
    """Return the deepest directory prefix of a glob pattern that has no wildcards."""
    parts = [part for part in pattern.split("/") if part]
    static: list[str] = []
    for part in parts:
        if _is_glob(part):
            break
        static.append(part)
    return "/".join(static)


def _check_no_symlink_escape(root: Path, relative_parts: list[str]) -> None:
    """Walk path components under root and reject any symlink resolving outside root."""
    current = root
    for part in relative_parts:
        candidate = current / part
        if os.path.islink(candidate):
            target = candidate.resolve()
            if not target.is_relative_to(root):
                raise InvalidOwnershipPathError(
                    f"Symlink escapes project root: {'/'.join(relative_parts)} -> {target}"
                )
            current = target
        else:
            current = candidate
    # Also verify canonical resolution for the deepest existing path prefix
    probe = root.joinpath(*relative_parts) if relative_parts else root
    while not probe.exists() and probe != root:
        probe = probe.parent
    if not probe.resolve().is_relative_to(root):
        raise InvalidOwnershipPathError(
            f"Resolved path escapes project root: {'/'.join(relative_parts)}"
        )


def normalize_project_path(
    raw_path: str,
    project_root: str | Path,
    *,
    allow_glob: bool = True,
    literal: bool = False,
) -> tuple[str, EntryKind]:
    """Validate and normalize a path or glob relative to the canonical project root.

    ``literal`` is for the name of a file that exists or changed: no character is special in it.

    Returns `(normalized_posix_path, entry_kind)`. Directory entries end with `/`.
    Raises `InvalidOwnershipPathError` on traversal, absolute escape, or symlink escape.
    """
    if not isinstance(raw_path, str):
        raise InvalidOwnershipPathError("Path must be a string")
    if "\x00" in raw_path:
        raise InvalidOwnershipPathError("Path must not contain NUL bytes")
    stripped = raw_path if literal else raw_path.strip()
    if not stripped:
        raise InvalidOwnershipPathError("Path must not be empty")

    root = Path(project_root).resolve()
    is_dir_hint = stripped.endswith("/") or (stripped.endswith("\\") and not literal)
    posix_candidate = stripped if literal else stripped.replace("\\", "/")

    # Reject drive letters or UNC-style prefixes
    if len(posix_candidate) >= 2 and posix_candidate[1] == ":" and posix_candidate[0].isalpha():
        raise InvalidOwnershipPathError(f"Absolute Windows-style path rejected: {raw_path}")

    # Handle absolute paths: only permit if canonically inside project root
    if posix_candidate.startswith("/"):
        if _is_glob(posix_candidate):
            raise InvalidOwnershipPathError(f"Absolute glob path rejected: {raw_path}")
        candidate = Path(posix_candidate)
        # Walk up to check symlink escapes on existing prefix
        probe = candidate
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        resolved_candidate = candidate.resolve()
        if not resolved_candidate.is_relative_to(root):
            raise InvalidOwnershipPathError(f"Absolute path escapes project root: {raw_path}")
        if not probe.resolve().is_relative_to(root):
            raise InvalidOwnershipPathError(f"Path resolves outside project root: {raw_path}")
        rel = resolved_candidate.relative_to(root).as_posix()
        if rel == ".":
            return "", "directory"
        posix_candidate = rel + ("/" if is_dir_hint else "")

    # Reject explicit parent traversal segments before normalization
    raw_parts = [part for part in posix_candidate.split("/") if part not in ("", ".")]
    if any(part == ".." for part in raw_parts):
        raise InvalidOwnershipPathError(f"Path traversal ('..') is forbidden: {raw_path}")

    if not raw_parts:
        return "", "directory"

    normalized = posixpath.normpath("/".join(raw_parts))
    if normalized == ".." or normalized.startswith("../"):
        raise InvalidOwnershipPathError(f"Path traversal is forbidden: {raw_path}")

    parts = [] if normalized == "." else normalized.split("/")

    if _is_glob(normalized) and not literal:
        if not allow_glob:
            raise InvalidOwnershipPathError(f"Glob pattern not allowed here: {raw_path}")
        static_prefix = _glob_static_prefix(normalized)
        if static_prefix:
            _check_no_symlink_escape(root, static_prefix.split("/"))
        return normalized, "glob"

    _check_no_symlink_escape(root, parts)
    if literal:
        # As a folder it would match every pattern that could match something inside it.
        return normalized.rstrip("/"), "file"

    full_path = root.joinpath(*parts) if parts else root
    if is_dir_hint or (full_path.exists() and full_path.is_dir()):
        return normalized.rstrip("/") + "/", "directory"

    return normalized, "file"


def _dir_contains(dir_norm: str, target_norm: str) -> bool:
    """Return True if normalized directory (ending in '/' or empty for root) contains target."""
    if dir_norm == "":
        return True
    prefix = dir_norm if dir_norm.endswith("/") else dir_norm + "/"
    return target_norm == dir_norm.rstrip("/") or target_norm.startswith(prefix)


def _match_glob_against_path(pattern: str, kind: EntryKind, target: str) -> bool:
    target_clean = target.rstrip("/")
    if target_clean and match_segment_glob(target_clean, pattern, case_sensitive=True):
        return True
    if kind == "directory":
        # Directory ownership overlaps a glob if the glob could match anything under that directory
        static = _glob_static_prefix(pattern)
        if target == "":
            return True
        if static and (_dir_contains(target, static) or _dir_contains(static + "/", target_clean)):
            return True
        if not static:
            return True
        # Check if glob matches directory itself or a synthetic child inside it
        if match_segment_glob(target_clean + "/", pattern, case_sensitive=True):
            return True
        if match_segment_glob(target_clean + "/__probe__", pattern, case_sensitive=True):
            return True
    # Trailing /** covers everything inside the prefix directory
    if pattern.endswith("/**"):
        dir_prefix = pattern[:-3].rstrip("/")
        if _dir_contains(dir_prefix + "/" if dir_prefix else "", target_clean):
            return True
    return False


def paths_overlap(
    path_a: str,
    kind_a: EntryKind | str,
    path_b: str,
    kind_b: EntryKind | str,
) -> bool:
    """Return True if two normalized project-relative ownership entries can overlap."""
    a_is_root = path_a == "" and kind_a == "directory"
    b_is_root = path_b == "" and kind_b == "directory"
    if a_is_root or b_is_root:
        return True

    if kind_a == "glob" and kind_b == "glob":
        if path_a == path_b:
            return True
        prefix_a = _glob_static_prefix(path_a)
        prefix_b = _glob_static_prefix(path_b)
        if not prefix_a or not prefix_b:
            return True
        if _dir_contains(prefix_a + "/", prefix_b) or _dir_contains(prefix_b + "/", prefix_a):
            return True
        return match_segment_glob(path_a, path_b, case_sensitive=True) or match_segment_glob(
            path_b, path_a, case_sensitive=True
        )

    if kind_a == "glob":
        return _match_glob_against_path(path_a, kind_b, path_b)  # type: ignore[arg-type]
    if kind_b == "glob":
        return _match_glob_against_path(path_b, kind_a, path_a)  # type: ignore[arg-type]

    if kind_a == "directory" and kind_b == "directory":
        return _dir_contains(path_a, path_b.rstrip("/")) or _dir_contains(
            path_b, path_a.rstrip("/")
        )
    if kind_a == "directory":
        return _dir_contains(path_a, path_b)
    if kind_b == "directory":
        return _dir_contains(path_b, path_a)
    return path_a == path_b


def names_of(root: Path, name: str, kind: str) -> set[str]:
    """Every name under which this file has to be compared with others.

    A Mac takes ``Notes.md`` and ``notes.md`` for one file, and two ways to write "é" as well. A
    link and what it leads to are one file, too.
    """

    def plain(text: str) -> str:
        return unicodedata.normalize("NFC", text).casefold()

    found = {plain(name)}
    path = root / name
    if kind != "glob" and (target := path.resolve()) != path and target.is_relative_to(root):
        end = "/" if kind == "directory" else ""
        found.add(plain(target.relative_to(root).as_posix() + end))
    return found


_BEFORE_ITS_END = frozenset(
    {
        TaskStatus.CREATED.value,
        TaskStatus.PLANNED.value,
        TaskStatus.READY.value,
        TaskStatus.QUEUED.value,
        TaskStatus.ASSIGNED.value,
        TaskStatus.STARTING.value,
        TaskStatus.RUNNING.value,
        TaskStatus.PAUSED.value,
        TaskStatus.BLOCKED.value,
        TaskStatus.RETRY_PENDING.value,
    }
)


def _is_untouched(workspace: Workspace, project_root: str) -> bool:
    """Whether the separate copy holds no work: no file of its own and no commit of its own.

    What nobody can tell counts as work, so its files stay claimed.
    """
    base = (workspace.file_ownership_json or {}).get("base_commit")
    if not isinstance(base, str) or not base:
        return False
    branch = f"refs/heads/{workspace.branch_name}"
    tip = run_git(project_root, "rev-parse", "--verify", "--quiet", branch, check=False)
    # Without the folder and the branch there is nothing left. A branch alone may hold commits.
    if tip.returncode not in {0, 1} or (tip.returncode == 0 and tip.stdout.strip() != base):
        return False
    path = Path(workspace.worktree_path)
    if not path.exists():
        return True
    if filters_from_worktree(path):
        return False  # Asking for the status would run a program of the copy.
    # Also what a setting hides and what Git was told to ignore. Caches are no work.
    status = run_git(
        path, "status", "--porcelain=v1", "-z", "-uall", "--ignored=matching", check=False
    )
    head = run_git(path, "rev-parse", "HEAD", check=False)
    if status.returncode != 0 or head.returncode != 0 or head.stdout.strip() != base:
        return False
    names = [row[3:] for row in status.stdout.split("\0") if len(row) > 3]
    return all(IGNORED_UNTRACKED_DIRS.intersection(PurePosixPath(n).parts) for n in names)


class FileOwnershipManager:
    def __init__(self, db: Session, *, allow_read_during_write: bool = False) -> None:
        self.db = db
        self.allow_read_during_write = allow_read_during_write
        self.freed: list[str] = []  # Steps that had ended and whose files the last claim got.

    def _audit(
        self,
        *,
        action: str,
        resource_id: str,
        result: str,
        metadata: dict[str, object],
        actor_type: str = "system",
        actor_id: str | None = None,
    ) -> None:
        self.db.add(
            AuditLog(
                actor_type=actor_type,
                actor_id=actor_id,
                action=action,
                resource_type="file_ownership",
                resource_id=resource_id,
                result=result,
                metadata_json=metadata,
            )
        )

    def _resolve_context(
        self, *, project_id: str, task_id: str, workspace_id: str
    ) -> tuple[Project, Task, Workspace]:
        project = self.db.get(Project, project_id)
        if project is None:
            raise ValueError(f"Project not found: {project_id}")
        task = self.db.get(Task, task_id)
        if task is None:
            raise ValueError(f"Task not found: {task_id}")
        workspace = self.db.get(Workspace, workspace_id)
        if workspace is None:
            raise ValueError(f"Workspace not found: {workspace_id}")
        if task.project_id != project.id:
            raise PermissionError("Task does not belong to the requested project")
        if workspace.project_id != project.id:
            raise PermissionError("Workspace does not belong to the requested project")
        if workspace.task_id is not None and workspace.task_id != task.id:
            raise PermissionError("Workspace belongs to a different task")
        return project, task, workspace

    def _begin_alone(self) -> None:
        """Nobody else may write until this is committed.

        Looking and claiming were two steps before. Two windows could both see a file as free and
        both take it.
        """
        self.db.commit()  # What the caller has done so far was saved here before, too.
        if self.db.get_bind().dialect.name != "sqlite":
            return
        try:
            self.db.execute(text("BEGIN IMMEDIATE"))
        except OperationalError as exc:
            self.db.rollback()
            raise OwnershipConflictError(
                "Another window of AgentOS is saving something right now. Try again in a moment."
            ) from exc

    def release_left_behind(self, project_id: str) -> list[str]:
        """Free the files of steps that are over and hold nothing any more. Returns their names.

        A window that was closed or crashed left its files claimed for good. What holds unsaved or
        undecided work stays claimed, however old it is.
        """
        freed = []

        def rows_of(key: str) -> list[FileOwnership]:
            found = self.db.query(FileOwnership).filter_by(task_id=key, status="active")
            return found.populate_existing().all()

        for key in {row.task_id for row in self._active_claims(project_id)}:
            task = self.db.get(Task, key, populate_existing=True)
            rows = rows_of(key)
            if task is None or not rows or not self._holds_nothing(task, rows):
                continue
            # Looking into a copy takes a moment, and the step may have gone on meanwhile.
            seen, run = task.status, self._last_run(task)
            try:
                with alone(self.db):
                    self.db.refresh(task)
                    rows = rows_of(key)
                    if task.status != seen or self._last_run(task) != run or not rows:
                        continue
                    self._let_go(task, rows)
            except BusyError as exc:
                raise OwnershipConflictError(str(exc)) from exc
            freed.append(step_name(task))
        return freed

    def _let_go(self, task: Task, rows: list[FileOwnership]) -> None:
        now = datetime.now(UTC)
        for row in rows:
            row.status, row.released_at, row.updated_at = "released", now, now
            self._audit(
                action="ownership_recovered",
                resource_id=row.id,
                result="released",
                metadata={
                    "project_id": row.project_id,
                    "workspace_id": row.workspace_id,
                    "task_id": task.id,
                    "path": row.normalized_path or "./",
                    "task_status": task.status,
                },
            )
        for space in {row.workspace_id for row in rows}:
            if (workspace := self.db.get(Workspace, space)) is not None:
                self._sync_workspace_summary(workspace)

    def _holds_nothing(self, task: Task, rows: list[FileOwnership]) -> bool:
        if task.status in {TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value}:
            return True
        if task.status in _BEFORE_ITS_END:
            # The window that claimed it may be gone, before the step ran or in the middle.
            _run, owner = self._last_run(task)
            if owner is None or is_owner_alive(owner):
                return False
        elif task.status not in {TaskStatus.FAILED.value, TaskStatus.INTERRUPTED.value}:
            return False  # Its change waits for the person.
        project = self.db.get(Project, task.project_id)
        workspaces = [self.db.get(Workspace, key) for key in {row.workspace_id for row in rows}]
        return project is not None and all(
            space is None or _is_untouched(space, project.root_path) for space in workspaces
        )

    def _last_run(self, task: Task) -> tuple[str | None, object]:
        """The newest run of a step, and the process that it belongs to."""
        row = (
            self.db.query(TaskCheckpoint)
            .filter(
                TaskCheckpoint.task_id == task.id,
                TaskCheckpoint.checkpoint_type.in_((*RUNS, CLAIMED)),
            )
            .order_by(TaskCheckpoint.created_at.desc())
            .first()
        )
        return (row.id, (row.payload_json or {}).get("owner")) if row is not None else (None, None)

    def expire_stale(self, project_id: str | None = None) -> int:
        now = datetime.now(UTC)
        query = (
            self.db.query(FileOwnership)
            .filter(FileOwnership.status == "active")
            .filter(FileOwnership.expires_at.is_not(None))
        )
        if project_id is not None:
            query = query.filter(FileOwnership.project_id == project_id)
        count = 0
        for row in query.all():
            expires = _ensure_utc(row.expires_at)
            if expires is not None and expires <= now:
                row.status = "expired"
                row.released_at = now
                self.db.add(row)
                self._audit(
                    action="ownership_expired",
                    resource_id=row.id,
                    result="expired",
                    metadata={
                        "project_id": row.project_id,
                        "workspace_id": row.workspace_id,
                        "task_id": row.task_id,
                        "path": row.normalized_path,
                    },
                )
                count += 1
        if count:
            self.db.commit()
        return count

    def _active_claims(
        self, project_id: str, *, exclude_task_id: str | None = None
    ) -> list[FileOwnership]:
        self.expire_stale(project_id)
        query = self.db.query(FileOwnership).filter(
            FileOwnership.project_id == project_id,
            FileOwnership.status == "active",
        )
        if exclude_task_id is not None:
            query = query.filter(FileOwnership.task_id != exclude_task_id)
        return query.order_by(FileOwnership.created_at.asc(), FileOwnership.id.asc()).all()

    def _modes_conflict(self, requested_mode: str, existing_mode: str) -> bool:
        if requested_mode == "read" and existing_mode == "read":
            return False
        if requested_mode == "write" and existing_mode == "write":
            return True
        # read vs write
        return not self.allow_read_during_write

    def check_conflicts(
        self,
        *,
        project_id: str,
        task_id: str,
        workspace_id: str,
        write_paths: list[str] | None = None,
        read_paths: list[str] | None = None,
    ) -> list[dict[str, object]]:
        project, _task, _workspace = self._resolve_context(
            project_id=project_id, task_id=task_id, workspace_id=workspace_id
        )
        self.expire_stale(project.id)
        return self._conflicts_with(
            project,
            task_id=task_id,
            write_paths=write_paths,
            read_paths=read_paths,
        )

    def _in_words(self, task: Task, conflicts: list[dict[str, object]]) -> str:
        """Which files, who has them since when, and what the person can do."""
        by_task: dict[str, list[str]] = {}
        for item in conflicts:
            path = str(item["requested_path"])
            taken = by_task.setdefault(str(item["existing_task_id"]), [])
            if path not in taken:
                taken.append(path)
        lines = []
        for key, paths in by_task.items():
            holder = self.db.get(Task, key, populate_existing=True)
            row = next(item for item in conflicts if item["existing_task_id"] == key)
            claim = self.db.get(FileOwnership, str(row["existing_ownership_id"]))
            since = _ensure_utc(claim.created_at) if claim is not None else None
            when = f" since {since.astimezone():%d %b %H:%M}" if since is not None else ""
            name = holder.name.rpartition("] ")[2] if holder is not None else "a step"
            state = f", which is {holder.status}" if holder is not None else ""
            shown = ", ".join(paths[:5]) + (f" and {len(paths) - 5} more" if len(paths) > 5 else "")
            lines.append(
                f"{shown} belongs to '{name}' ({key[:8]}){when}{state}. Finish that step, or give "
                f"it up with /cancel {key[:8]}"
            )
        return f"Ownership conflict for '{step_name(task)}': " + ". ".join(lines)

    def _refuse_second_run(
        self, task: Task, session_id: str | None, mine: str | None
    ) -> None:
        """The same step in two windows would be two agents in one copy."""
        rows = (
            self.db.query(SessionRow)
            .join(FileOwnership, FileOwnership.session_id == SessionRow.id)
            .filter(
                FileOwnership.task_id == task.id,
                FileOwnership.status == "active",
                SessionRow.status.in_(OPEN_SESSIONS),
            )
        )
        for row in rows:
            # Those of windows that are gone were closed a moment ago.
            if row.id != session_id and owner_of_session(self.db, row) not in {mine, None}:
                raise OwnershipConflictError("Another window is working on this step right now.")

    def _conflicts_with(
        self,
        project: Project,
        *,
        task_id: str,
        write_paths: list[str] | None = None,
        read_paths: list[str] | None = None,
        **_context: object,
    ) -> list[dict[str, object]]:
        """Compare with what is claimed now. Writes nothing, so it can run while claiming."""
        existing = (
            self.db.query(FileOwnership)
            .filter(
                FileOwnership.project_id == project.id,
                FileOwnership.status == "active",
                FileOwnership.task_id != task_id,
            )
            .order_by(FileOwnership.created_at.asc(), FileOwnership.id.asc())
            .populate_existing()
            .all()
        )
        conflicts: list[dict[str, object]] = []
        root = Path(project.root_path).resolve()

        requests: list[tuple[str, str, EntryKind]] = []
        for raw in write_paths or []:
            norm, kind = normalize_project_path(raw, project.root_path, allow_glob=True)
            requests.append(("write", norm, kind))
        for raw in read_paths or []:
            norm, kind = normalize_project_path(raw, project.root_path, allow_glob=True)
            requests.append(("read", norm, kind))

        for mode, norm, kind in requests:
            for claim in existing:
                if not self._modes_conflict(mode, claim.access_mode):
                    continue
                if any(
                    paths_overlap(mine, kind, theirs, claim.entry_kind)
                    for mine in names_of(root, norm, kind)
                    for theirs in names_of(root, claim.normalized_path, claim.entry_kind)
                ):
                    conflicts.append(
                        {
                            "requested_mode": mode,
                            "requested_path": norm or "./",
                            "requested_kind": kind,
                            "existing_ownership_id": claim.id,
                            "existing_task_id": claim.task_id,
                            "existing_workspace_id": claim.workspace_id,
                            "existing_mode": claim.access_mode,
                            "existing_path": claim.normalized_path or "./",
                            "existing_kind": claim.entry_kind,
                        }
                    )
        return conflicts

    def _sync_workspace_summary(self, workspace: Workspace) -> None:
        active = (
            self.db.query(FileOwnership)
            .filter(
                FileOwnership.workspace_id == workspace.id,
                FileOwnership.status == "active",
            )
            .order_by(FileOwnership.access_mode.asc(), FileOwnership.normalized_path.asc())
            .all()
        )
        current = dict(workspace.file_ownership_json or {})
        current["task_id"] = workspace.task_id
        current["write_paths"] = [
            r.normalized_path or "./" for r in active if r.access_mode == "write"
        ]
        current["read_paths"] = [
            r.normalized_path or "./" for r in active if r.access_mode == "read"
        ]
        workspace.file_ownership_json = current
        self.db.add(workspace)

    def claim(
        self,
        *,
        project_id: str,
        scope: OwnershipScope,
        actor_id: str | None = None,
    ) -> list[FileOwnership]:
        project, task, workspace = self._resolve_context(
            project_id=project_id,
            task_id=scope.task_id,
            workspace_id=scope.workspace_id,
        )
        if not scope.write_paths and not scope.read_paths:
            raise ValueError("Ownership scope must declare at least one read or write path")

        # Validate & normalize all paths before touching DB state
        normalized_writes = [
            (raw, *normalize_project_path(raw, project.root_path, allow_glob=True))
            for raw in scope.write_paths
        ]
        normalized_reads = [
            (raw, *normalize_project_path(raw, project.root_path, allow_glob=True))
            for raw in scope.read_paths
        ]

        wanted = {
            "project_id": project.id,
            "task_id": task.id,
            "workspace_id": workspace.id,
            "write_paths": scope.write_paths,
            "read_paths": scope.read_paths,
        }
        # Before the database is held: looking into the copies of others takes a moment.
        self.freed = self.release_left_behind(project.id) if self.check_conflicts(**wanted) else []
        self.expire_stale(project.id)
        close_dead_sessions(self.db, task.id)
        mine = process_token()  # Asked now: nothing slow happens while the database is held.
        self._begin_alone()
        try:
            self._refuse_second_run(task, scope.session_id, mine)
            return self._claim_now(
                project,
                task,
                workspace,
                scope,
                wanted,
                normalized_writes,
                normalized_reads,
                actor_id,
            )
        except BaseException:
            self.db.rollback()  # Else nobody could write any more.
            raise

    def _claim_now(
        self,
        project: Project,
        task: Task,
        workspace: Workspace,
        scope: OwnershipScope,
        wanted: dict[str, Any],
        normalized_writes: list[tuple[str, str, EntryKind]],
        normalized_reads: list[tuple[str, str, EntryKind]],
        actor_id: str | None,
    ) -> list[FileOwnership]:
        """Look and claim, while nobody else can write."""
        conflicts = self._conflicts_with(project, **wanted)
        if conflicts:
            self._audit(
                action="ownership_conflict_rejected",
                resource_id=workspace.id,
                result="rejected",
                actor_id=actor_id,
                metadata={
                    "project_id": project.id,
                    "task_id": task.id,
                    "workspace_id": workspace.id,
                    "conflicts": conflicts,
                },
            )
            self.db.commit()
            raise OwnershipConflictError(self._in_words(task, conflicts), conflicts=conflicts)

        now = datetime.now(UTC)
        expires_at = (
            now + timedelta(seconds=scope.ttl_seconds) if scope.ttl_seconds is not None else None
        )

        # Deduplicate against already-active claims held by the same task+workspace+mode
        same_task_existing = {
            (row.access_mode, row.normalized_path, row.entry_kind): row
            for row in self.db.query(FileOwnership)
            .filter(
                FileOwnership.project_id == project.id,
                FileOwnership.workspace_id == workspace.id,
                FileOwnership.task_id == task.id,
                FileOwnership.status == "active",
            )
            .all()
        }

        created: list[FileOwnership] = []
        entries = [("write", raw, norm, kind) for raw, norm, kind in normalized_writes] + [
            ("read", raw, norm, kind) for raw, norm, kind in normalized_reads
        ]
        for mode, raw, norm, kind in entries:
            key = (mode, norm, kind)
            if key in same_task_existing:
                row = same_task_existing[key]
                row.expires_at = expires_at
                row.session_id = scope.session_id or row.session_id
                row.updated_at = now
                self.db.add(row)
                created.append(row)
                continue
            row = FileOwnership(
                project_id=project.id,
                workspace_id=workspace.id,
                task_id=task.id,
                session_id=scope.session_id,
                path_pattern=raw,
                normalized_path=norm,
                entry_kind=kind,
                access_mode=mode,
                status="active",
                expires_at=expires_at,
                created_at=now,
                updated_at=now,
            )
            self.db.add(row)
            self.db.flush()
            self._audit(
                action="ownership_claimed",
                resource_id=row.id,
                result="active",
                actor_id=actor_id,
                metadata={
                    "project_id": project.id,
                    "workspace_id": workspace.id,
                    "task_id": task.id,
                    "path": norm or "./",
                    "entry_kind": kind,
                    "access_mode": mode,
                },
            )
            created.append(row)

        # Whose claim it is. If that window is gone before the step ran, others may have the files.
        self.db.add(
            TaskCheckpoint(
                task_id=task.id,
                checkpoint_type=CLAIMED,
                payload_json={"owner": process_token(), "session_id": scope.session_id},
            )
        )
        self._sync_workspace_summary(workspace)
        self.db.commit()
        for row in created:
            self.db.refresh(row)
        return created

    def release(
        self,
        ownership_id: str,
        *,
        task_id: str | None = None,
        actor_id: str | None = None,
    ) -> FileOwnership:
        row = self.db.get(FileOwnership, ownership_id)
        if row is None:
            raise ValueError(f"Ownership record not found: {ownership_id}")
        if task_id is not None and row.task_id != task_id:
            raise PermissionError("Cannot release ownership owned by another task")
        if row.status == "released":
            return row
        now = datetime.now(UTC)
        row.status = "released"
        row.released_at = now
        row.updated_at = now
        self.db.add(row)
        workspace = self.db.get(Workspace, row.workspace_id)
        if workspace is not None:
            self._sync_workspace_summary(workspace)
        self._audit(
            action="ownership_released",
            resource_id=row.id,
            result="released",
            actor_id=actor_id,
            metadata={
                "project_id": row.project_id,
                "workspace_id": row.workspace_id,
                "task_id": row.task_id,
                "path": row.normalized_path or "./",
            },
        )
        self.db.commit()
        self.db.refresh(row)
        return row

    def release_workspace(self, workspace_id: str, *, actor_id: str | None = None) -> int:
        workspace = self.db.get(Workspace, workspace_id)
        if workspace is None:
            raise ValueError(f"Workspace not found: {workspace_id}")
        rows = (
            self.db.query(FileOwnership)
            .filter(
                FileOwnership.workspace_id == workspace.id,
                FileOwnership.status == "active",
            )
            .all()
        )
        now = datetime.now(UTC)
        for row in rows:
            row.status = "released"
            row.released_at = now
            row.updated_at = now
            self.db.add(row)
            self._audit(
                action="ownership_released",
                resource_id=row.id,
                result="released",
                actor_id=actor_id,
                metadata={
                    "project_id": row.project_id,
                    "workspace_id": row.workspace_id,
                    "task_id": row.task_id,
                    "path": row.normalized_path or "./",
                },
            )
        self._sync_workspace_summary(workspace)
        self.db.commit()
        return len(rows)

    def transfer(
        self,
        ownership_id: str,
        *,
        to_task_id: str,
        to_workspace_id: str,
        to_session_id: str | None = None,
        actor_id: str | None = None,
    ) -> FileOwnership:
        self._begin_alone()
        try:
            return self._transfer_now(
                ownership_id, to_task_id, to_workspace_id, to_session_id, actor_id
            )
        except BaseException:
            self.db.rollback()
            raise

    def _transfer_now(
        self,
        ownership_id: str,
        to_task_id: str,
        to_workspace_id: str,
        to_session_id: str | None,
        actor_id: str | None,
    ) -> FileOwnership:
        existing = self.db.get(FileOwnership, ownership_id, populate_existing=True)
        if existing is None:
            raise ValueError(f"Ownership record not found: {ownership_id}")
        if existing.status != "active":
            raise ValueError(f"Only active ownership can be transferred (status={existing.status})")

        project, to_task, to_workspace = self._resolve_context(
            project_id=existing.project_id,
            task_id=to_task_id,
            workspace_id=to_workspace_id,
        )
        if (
            existing.project_id != to_task.project_id
            or existing.project_id != to_workspace.project_id
        ):
            raise PermissionError("Cross-project ownership transfer is forbidden")

        # Mark old record transferred before creating the replacement
        now = datetime.now(UTC)
        from_workspace = self.db.get(Workspace, existing.workspace_id)
        existing.status = "transferred"
        existing.released_at = now
        existing.updated_at = now
        self.db.add(existing)

        replacement = FileOwnership(
            project_id=project.id,
            workspace_id=to_workspace.id,
            task_id=to_task.id,
            session_id=to_session_id,
            path_pattern=existing.path_pattern,
            normalized_path=existing.normalized_path,
            entry_kind=existing.entry_kind,
            access_mode=existing.access_mode,
            status="active",
            expires_at=existing.expires_at,
            created_at=now,
            updated_at=now,
        )
        self.db.add(replacement)
        self.db.flush()

        if from_workspace is not None:
            self._sync_workspace_summary(from_workspace)
        self._sync_workspace_summary(to_workspace)
        self._audit(
            action="ownership_transferred",
            resource_id=replacement.id,
            result="transferred",
            actor_id=actor_id,
            metadata={
                "from_ownership_id": existing.id,
                "from_task_id": existing.task_id,
                "from_workspace_id": existing.workspace_id,
                "to_task_id": to_task.id,
                "to_workspace_id": to_workspace.id,
                "path": existing.normalized_path or "./",
                "access_mode": existing.access_mode,
            },
        )
        self.db.commit()
        self.db.refresh(replacement)
        return replacement

    def is_write_authorized(
        self,
        *,
        workspace_id: str,
        target_path: str,
        project_root: str | Path,
        worktree_root: str | Path | None = None,
        task_id: str | None = None,
        project_id: str | None = None,
    ) -> bool:
        """Fail-closed check whether writing ``target_path`` has active write ownership.

        Zero active ownership claims always return ``False``. Read-only claims,
        expired claims, missing workspace/project records, mismatched task/project
        bindings, path traversal, and symlink escapes all return ``False``.
        """
        workspace = self.db.get(Workspace, workspace_id)
        if workspace is None:
            return False
        project = self.db.get(Project, workspace.project_id)
        if project is None:
            return False
        if project_id is not None and workspace.project_id != project_id:
            return False
        if task_id is not None and workspace.task_id is not None and workspace.task_id != task_id:
            return False
        self.expire_stale(workspace.project_id)
        query = self.db.query(FileOwnership).filter(
            FileOwnership.workspace_id == workspace.id,
            FileOwnership.project_id == workspace.project_id,
            FileOwnership.status == "active",
            FileOwnership.access_mode == "write",
        )
        if task_id is not None:
            query = query.filter(FileOwnership.task_id == task_id)
        active = query.all()
        if not active:
            return False

        check_root = Path(worktree_root or project_root).resolve()
        try:
            norm, kind = normalize_project_path(target_path, check_root, literal=True)
        except InvalidOwnershipPathError:
            return False

        return any(
            paths_overlap(norm, kind, row.normalized_path, row.entry_kind) for row in active
        )

    def validate_changed_files(
        self,
        *,
        workspace: Workspace,
        changed_files: list[str],
        require_declared: bool = True,
    ) -> dict[str, object]:
        """Validate changed files against the workspace's active write ownership claims.

        Fail-closed by default (``require_declared=True``): if no active write
        ownership claims exist, any changed file is reported as a violation.
        """
        project = self.db.get(Project, workspace.project_id)
        if project is None:
            raise ValueError(f"Project not found: {workspace.project_id}")
        self.expire_stale(project.id)
        active_writes = (
            self.db.query(FileOwnership)
            .filter(
                FileOwnership.workspace_id == workspace.id,
                FileOwnership.project_id == project.id,
                FileOwnership.status == "active",
                FileOwnership.access_mode == "write",
            )
            .all()
        )
        if not active_writes:
            return {
                "enforced": require_declared,
                "valid": (not require_declared) or (not changed_files),
                "violations": list(changed_files) if require_declared else [],
                "owned_write_paths": [],
            }

        worktree_root = Path(workspace.worktree_path).resolve()
        base_root = worktree_root if worktree_root.exists() else Path(project.root_path).resolve()
        violations: list[str] = []
        for file_path in changed_files:
            try:
                norm, kind = normalize_project_path(file_path, base_root, literal=True)
            except InvalidOwnershipPathError:
                violations.append(file_path)
                continue
            if not any(
                paths_overlap(norm, kind, row.normalized_path, row.entry_kind)
                for row in active_writes
            ):
                violations.append(file_path)

        return {
            "enforced": True,
            "valid": not violations,
            "violations": violations,
            "owned_write_paths": [r.normalized_path or "./" for r in active_writes],
        }

    def inspect_workspace(
        self, workspace_id: str, *, include_inactive: bool = False
    ) -> list[FileOwnership]:
        workspace = self.db.get(Workspace, workspace_id)
        if workspace is None:
            raise ValueError(f"Workspace not found: {workspace_id}")
        self.expire_stale(workspace.project_id)
        query = self.db.query(FileOwnership).filter(FileOwnership.workspace_id == workspace.id)
        if not include_inactive:
            query = query.filter(FileOwnership.status == "active")
        return query.order_by(
            FileOwnership.access_mode.asc(), FileOwnership.normalized_path.asc()
        ).all()

    def inspect_task(self, task_id: str, *, include_inactive: bool = False) -> list[FileOwnership]:
        task = self.db.get(Task, task_id)
        if task is None:
            raise ValueError(f"Task not found: {task_id}")
        self.expire_stale(task.project_id)
        query = self.db.query(FileOwnership).filter(FileOwnership.task_id == task.id)
        if not include_inactive:
            query = query.filter(FileOwnership.status == "active")
        return query.order_by(
            FileOwnership.access_mode.asc(), FileOwnership.normalized_path.asc()
        ).all()
