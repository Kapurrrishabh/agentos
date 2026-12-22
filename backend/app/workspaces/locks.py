"""Persistent SQLite workspace lock manager with atomic acquisition and safe stale recovery."""

from __future__ import annotations

import errno
import os
import time
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.database.models import (
    AuditLog,
    Project,
    Task,
    TaskCheckpoint,
    TaskStatus,
    Workspace,
    WorkspaceLock,
)
from app.workspaces.ownership import normalize_project_path, paths_overlap

LockType = Literal["read", "write"]

ACTIVE_TASK_STATES = frozenset(
    {
        TaskStatus.STARTING.value,
        TaskStatus.RUNNING.value,
        TaskStatus.VERIFYING.value,
    }
)


class WorkspaceLockError(RuntimeError):
    """Base error for workspace lock operations."""


class LockConflictError(WorkspaceLockError):
    """Raised when a lock cannot be acquired due to an overlapping active lock."""


class LockRecoveryError(WorkspaceLockError):
    """Raised when an expired lock is not safe to reclaim."""


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _normalize_lock_timestamps(lock: WorkspaceLock) -> None:
    """Restore UTC-aware values after SQLite strips timezone metadata on reads."""
    for field in ("heartbeat_at", "expires_at", "released_at"):
        value = getattr(lock, field)
        if value is not None:
            setattr(lock, field, _ensure_utc(value))


def _is_pid_alive(pid: int | None) -> bool | None:
    """Return True if process exists, False if confirmed gone, None if unknown."""
    if pid is None or pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Process exists, owned by another user
        return True
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
        return None
    return True


def _lock_entry_kind(resource_path: str) -> str:
    if resource_path == "" or resource_path.endswith("/"):
        return "directory"
    return "file"


class WorkspaceLockManager:
    def __init__(self, db: Session, *, default_lease_seconds: int = 120) -> None:
        self.db = db
        self.default_lease_seconds = max(1, default_lease_seconds)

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
                resource_type="workspace_lock",
                resource_id=resource_id,
                result=result,
                metadata_json=metadata,
            )
        )

    def _is_sqlite(self) -> bool:
        bind = self.db.get_bind()
        return bind.dialect.name == "sqlite"

    def _begin_immediate(self, *, caller_owned_txn: bool) -> None:
        """Acquire a SQLite write reservation when not already inside a caller transaction.

        When ``caller_owned_txn`` is ``True``, flushes without committing or issuing
        ``BEGIN IMMEDIATE`` so caller rollbacks undo lock writes too.
        """
        if caller_owned_txn:
            self.db.flush()
            return
        if not self._is_sqlite():
            return
        if self.db.in_transaction():
            self.db.commit()
        self.db.execute(text("BEGIN IMMEDIATE"))

    def _resolve_context(
        self, *, project_id: str, workspace_id: str, task_id: str
    ) -> tuple[Project, Workspace, Task]:
        project = self.db.get(Project, project_id)
        if project is None:
            raise ValueError(f"Project not found: {project_id}")
        workspace = self.db.get(Workspace, workspace_id)
        if workspace is None:
            raise ValueError(f"Workspace not found: {workspace_id}")
        task = self.db.get(Task, task_id)
        if task is None:
            raise ValueError(f"Task not found: {task_id}")
        if workspace.project_id != project.id or task.project_id != project.id:
            raise PermissionError("Workspace and task must belong to the requested project")
        return project, workspace, task

    def acquire(
        self,
        *,
        project_id: str,
        workspace_id: str,
        task_id: str,
        resource_path: str,
        lock_type: LockType = "write",
        session_id: str | None = None,
        lease_seconds: int | None = None,
        timeout_seconds: float = 0.0,
        poll_interval_seconds: float = 0.05,
        pid: int | None = None,
        metadata: dict[str, object] | None = None,
    ) -> WorkspaceLock:
        if lock_type not in ("read", "write"):
            raise ValueError(f"Invalid lock_type: {lock_type}")
        # Capture BEFORE _resolve_context(), which triggers SQLAlchemy 2.0 autobegin.
        caller_owned_txn = self.db.in_transaction()
        project, _workspace, _task = self._resolve_context(
            project_id=project_id, workspace_id=workspace_id, task_id=task_id
        )
        normalized, kind = normalize_project_path(
            resource_path, project.root_path, allow_glob=False
        )
        lease = max(1, lease_seconds if lease_seconds is not None else self.default_lease_seconds)
        deadline = time.monotonic() + max(0.0, timeout_seconds)
        effective_pid = os.getpid() if pid is None else pid

        while True:
            try:
                self._begin_immediate(caller_owned_txn=caller_owned_txn)
                now = datetime.now(UTC)
                active_locks = (
                    self.db.query(WorkspaceLock)
                    .filter(
                        WorkspaceLock.project_id == project.id,
                        WorkspaceLock.lock_state == "active",
                    )
                    .all()
                )
                conflict: WorkspaceLock | None = None
                for existing in active_locks:
                    # Same task+workspace may re-acquire/refresh matching lock type idempotently
                    if (
                        existing.task_id == task_id
                        and existing.workspace_id == workspace_id
                        and existing.resource_path == normalized
                        and existing.lock_type == lock_type
                    ):
                        existing.heartbeat_at = now
                        existing.expires_at = now + timedelta(seconds=lease)
                        existing.session_id = session_id or existing.session_id
                        existing.pid = effective_pid
                        self.db.add(existing)
                        if caller_owned_txn:
                            self.db.flush()
                        else:
                            self.db.commit()
                            self.db.refresh(existing)
                            _normalize_lock_timestamps(existing)
                        return existing

                    # Shared reads are compatible with other reads
                    if lock_type == "read" and existing.lock_type == "read":
                        continue

                    existing_kind = _lock_entry_kind(existing.resource_path)
                    if paths_overlap(normalized, kind, existing.resource_path, existing_kind):
                        conflict = existing
                        break

                if conflict is not None:
                    if not caller_owned_txn:
                        self.db.rollback()
                    if time.monotonic() < deadline:
                        time.sleep(
                            min(poll_interval_seconds, max(0.01, deadline - time.monotonic()))
                        )
                        continue
                    raise LockConflictError(
                        f"Cannot acquire {lock_type} lock on '{normalized or './'}': "
                        f"conflicts with active {conflict.lock_type} lock {conflict.id} "
                        f"held by task {conflict.task_id} on '{conflict.resource_path or './'}'"
                    )

                lock = WorkspaceLock(
                    project_id=project.id,
                    workspace_id=workspace_id,
                    task_id=task_id,
                    session_id=session_id,
                    resource_path=normalized,
                    lock_type=lock_type,
                    lock_state="active",
                    pid=effective_pid,
                    acquired_at=now,
                    heartbeat_at=now,
                    expires_at=now + timedelta(seconds=lease),
                    metadata_json=dict(metadata or {}),
                )
                self.db.add(lock)
                self.db.flush()
                self._audit(
                    action="lock_acquired",
                    resource_id=lock.id,
                    result="active",
                    metadata={
                        "project_id": project.id,
                        "workspace_id": workspace_id,
                        "task_id": task_id,
                        "resource_path": normalized or "./",
                        "lock_type": lock_type,
                        "pid": effective_pid,
                    },
                )
                if caller_owned_txn:
                    self.db.flush()
                else:
                    self.db.commit()
                    self.db.refresh(lock)
                    _normalize_lock_timestamps(lock)
                return lock
            except OperationalError as exc:
                if not caller_owned_txn:
                    self.db.rollback()
                if "locked" in str(exc).lower() and time.monotonic() < deadline:
                    time.sleep(min(poll_interval_seconds, max(0.01, deadline - time.monotonic())))
                    continue
                raise LockConflictError(f"Database busy acquiring lock: {exc}") from exc

    def _finish(self, caller_owned_txn: bool) -> None:
        """Save lock changes without committing work the caller has not finished."""
        if caller_owned_txn:
            self.db.flush()
        else:
            self.db.commit()

    def renew(
        self,
        lock_id: str,
        *,
        task_id: str | None = None,
        lease_seconds: int | None = None,
    ) -> WorkspaceLock:
        caller_owned_txn = self.db.in_transaction()
        lock = self.db.get(WorkspaceLock, lock_id)
        if lock is None:
            raise ValueError(f"Lock not found: {lock_id}")
        if task_id is not None and lock.task_id != task_id:
            raise PermissionError("Cannot renew a lock held by another task")
        if lock.lock_state != "active":
            raise WorkspaceLockError(f"Cannot renew lock in state '{lock.lock_state}'")
        now = datetime.now(UTC)
        lease = max(1, lease_seconds if lease_seconds is not None else self.default_lease_seconds)
        lock.heartbeat_at = now
        lock.expires_at = now + timedelta(seconds=lease)
        self.db.add(lock)
        self._finish(caller_owned_txn)
        self.db.refresh(lock)
        _normalize_lock_timestamps(lock)
        return lock

    def release(
        self,
        lock_id: str,
        *,
        task_id: str | None = None,
        actor_id: str | None = None,
    ) -> WorkspaceLock:
        caller_owned_txn = self.db.in_transaction()
        lock = self.db.get(WorkspaceLock, lock_id)
        if lock is None:
            raise ValueError(f"Lock not found: {lock_id}")
        if task_id is not None and lock.task_id != task_id:
            raise PermissionError("Cannot release a lock held by another task")
        if lock.lock_state in ("released", "reclaimed"):
            # Duplicate release is safe and idempotent
            return lock
        now = datetime.now(UTC)
        lock.lock_state = "released"
        lock.released_at = now
        self.db.add(lock)
        self._audit(
            action="lock_released",
            resource_id=lock.id,
            result="released",
            actor_id=actor_id,
            metadata={
                "project_id": lock.project_id,
                "workspace_id": lock.workspace_id,
                "task_id": lock.task_id,
                "resource_path": lock.resource_path or "./",
            },
        )
        self._finish(caller_owned_txn)
        self.db.refresh(lock)
        return lock

    def detect_stale(self, project_id: str | None = None) -> list[WorkspaceLock]:
        now = datetime.now(UTC)
        query = self.db.query(WorkspaceLock).filter(WorkspaceLock.lock_state == "active")
        if project_id is not None:
            query = query.filter(WorkspaceLock.project_id == project_id)
        stale: list[WorkspaceLock] = []
        for lock in query.all():
            expires = _ensure_utc(lock.expires_at)
            if expires is not None and expires <= now:
                stale.append(lock)
        return stale

    def inspect_recovery_safety(self, lock_id: str) -> dict[str, object]:
        """Inspect task state, process liveness, workspace state, heartbeat, and checkpoint."""
        lock = self.db.get(WorkspaceLock, lock_id)
        if lock is None:
            raise ValueError(f"Lock not found: {lock_id}")
        now = datetime.now(UTC)
        expires = _ensure_utc(lock.expires_at)
        heartbeat = _ensure_utc(lock.heartbeat_at)
        expired = expires is not None and expires <= now
        heartbeat_age_seconds = (now - heartbeat).total_seconds() if heartbeat else None

        task = self.db.get(Task, lock.task_id)
        workspace = self.db.get(Workspace, lock.workspace_id)
        latest_checkpoint = (
            self.db.query(TaskCheckpoint)
            .filter(TaskCheckpoint.task_id == lock.task_id)
            .order_by(TaskCheckpoint.created_at.desc(), TaskCheckpoint.id.desc())
            .first()
        )

        pid_alive = _is_pid_alive(lock.pid)
        task_status = task.status if task is not None else None
        workspace_status = workspace.status if workspace is not None else None

        reasons: list[str] = []
        safe = True

        if lock.lock_state != "active":
            safe = False
            reasons.append(f"lock_not_active:{lock.lock_state}")
        if not expired:
            safe = False
            reasons.append("lease_not_expired")
        if pid_alive is True:
            safe = False
            reasons.append(f"process_alive:{lock.pid}")
        if task_status in ACTIVE_TASK_STATES and pid_alive is not False:
            # Do not steal a lock from an active task unless its process is confirmed dead
            safe = False
            reasons.append(f"task_active:{task_status}")
        if workspace_status == "dependency_conflict":
            # Keep conflict lock visible until resolved or checkpointed
            if latest_checkpoint is None:
                safe = False
                reasons.append("workspace_conflict_without_checkpoint")

        return {
            "lock_id": lock.id,
            "lock_state": lock.lock_state,
            "expired": expired,
            "safe_to_reclaim": safe,
            "reasons": reasons,
            "task_id": lock.task_id,
            "task_status": task_status,
            "workspace_id": lock.workspace_id,
            "workspace_status": workspace_status,
            "pid": lock.pid,
            "pid_alive": pid_alive,
            "heartbeat_at": heartbeat.isoformat() if heartbeat else None,
            "heartbeat_age_seconds": heartbeat_age_seconds,
            "expires_at": expires.isoformat() if expires else None,
            "recovery_checkpoint_id": latest_checkpoint.id if latest_checkpoint else None,
        }

    def reclaim_stale(
        self,
        lock_id: str,
        *,
        actor_id: str = "recovery",
        create_checkpoint: bool = True,
    ) -> dict[str, object]:
        """Safely reclaim an expired lock only after passing recovery safety checks."""
        caller_owned_txn = self.db.in_transaction()
        evidence = self.inspect_recovery_safety(lock_id)
        if not evidence["safe_to_reclaim"]:
            raise LockRecoveryError(
                f"Refusing to reclaim lock {lock_id}: {', '.join(evidence['reasons'])}"
            )

        self._begin_immediate(caller_owned_txn=caller_owned_txn)
        try:
            lock = self.db.get(WorkspaceLock, lock_id)
            if lock is None:
                raise ValueError(f"Lock not found: {lock_id}")
            now = datetime.now(UTC)
            checkpoint_id = evidence["recovery_checkpoint_id"]
            if create_checkpoint:
                checkpoint = TaskCheckpoint(
                    task_id=lock.task_id,
                    checkpoint_type="stale_lock_reclaimed",
                    payload_json={
                        "lock_id": lock.id,
                        "resource_path": lock.resource_path or "./",
                        "lock_type": lock.lock_type,
                        "evidence": evidence,
                    },
                )
                self.db.add(checkpoint)
                self.db.flush()
                checkpoint_id = checkpoint.id

            lock.lock_state = "reclaimed"
            lock.released_at = now
            lock.recovery_checkpoint_id = checkpoint_id  # type: ignore[assignment]
            self.db.add(lock)

            audit_evidence = dict(evidence)
            audit_evidence["recovery_checkpoint_id"] = checkpoint_id
            audit_evidence["reclaimed_at"] = now.isoformat()
            self._audit(
                action="stale_lock_reclaimed",
                resource_id=lock.id,
                result="reclaimed",
                actor_id=actor_id,
                metadata=audit_evidence,
            )
            if caller_owned_txn:
                self.db.flush()
            else:
                self.db.commit()
            return audit_evidence
        except Exception:
            if not caller_owned_txn:
                self.db.rollback()
            raise

    def recover_project(self, project_id: str) -> dict[str, list[dict[str, object]]]:
        """Inspect all expired locks in a project; reclaim only safe ones and report skipped."""
        reclaimed: list[dict[str, object]] = []
        skipped: list[dict[str, object]] = []
        for lock in self.detect_stale(project_id):
            evidence = self.inspect_recovery_safety(lock.id)
            if evidence["safe_to_reclaim"]:
                reclaimed.append(self.reclaim_stale(lock.id))
            else:
                skipped.append(evidence)
        return {"reclaimed": reclaimed, "skipped": skipped}

    def inspect_locks(
        self,
        *,
        project_id: str | None = None,
        workspace_id: str | None = None,
        include_inactive: bool = False,
    ) -> list[WorkspaceLock]:
        query = self.db.query(WorkspaceLock)
        if project_id is not None:
            query = query.filter(WorkspaceLock.project_id == project_id)
        if workspace_id is not None:
            query = query.filter(WorkspaceLock.workspace_id == workspace_id)
        if not include_inactive:
            query = query.filter(WorkspaceLock.lock_state == "active")
        return query.order_by(WorkspaceLock.acquired_at.asc(), WorkspaceLock.id.asc()).all()
