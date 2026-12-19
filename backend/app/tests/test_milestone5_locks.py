"""Unit and concurrency tests for Milestone 5 WorkspaceLockManager."""

import concurrent.futures
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.database.models import AuditLog, Base, Project, Task, TaskCheckpoint, TaskStatus, Workspace
from app.workspaces.locks import (
    LockConflictError,
    LockRecoveryError,
    WorkspaceLockManager,
)


def make_engine(db_path: Path):
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 5},
    )

    @event.listens_for(engine, "connect")
    def _configure(connection, _record) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA journal_mode=WAL")

    return engine


def make_fixture(tmp_path: Path):
    db_path = tmp_path / "locks.db"
    engine = make_engine(db_path)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()

    root = tmp_path / "repo"
    (root / "backend" / "auth").mkdir(parents=True)
    (root / "backend" / "auth" / "service.py").write_text("x = 1\n")

    project = Project(name="LockTest", root_path=str(root))
    db.add(project)
    db.commit()

    task_a = Task(project_id=project.id, name="A", description="A", role_required="implementer")
    task_b = Task(project_id=project.id, name="B", description="B", role_required="implementer")
    db.add_all([task_a, task_b])
    db.commit()

    ws_a = Workspace(
        project_id=project.id,
        task_id=task_a.id,
        branch_name="agentos/a",
        worktree_path=str(root),
        status="active",
    )
    ws_b = Workspace(
        project_id=project.id,
        task_id=task_b.id,
        branch_name="agentos/b",
        worktree_path=str(root),
        status="active",
    )
    db.add_all([ws_a, ws_b])
    db.commit()
    return db_path, engine, db, project, task_a, ws_a, task_b, ws_b


def test_simultaneous_exclusive_write_requests_only_one_wins(tmp_path: Path):
    db_path, _engine, db, project, task_a, ws_a, task_b, ws_b = make_fixture(tmp_path)
    project_id = project.id
    pairs = [(task_a.id, ws_a.id), (task_b.id, ws_b.id)]
    db.close()

    def attempt(args: tuple[str, str]):
        t_id, w_id = args
        eng = make_engine(db_path)
        sess = sessionmaker(bind=eng)()
        try:
            lock = WorkspaceLockManager(sess).acquire(
                project_id=project_id,
                workspace_id=w_id,
                task_id=t_id,
                resource_path="backend/auth/",
                lock_type="write",
            )
            return ("ok", lock.id)
        except LockConflictError:
            return ("conflict", None)
        finally:
            sess.close()
            eng.dispose()

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, pairs))

    outcomes = sorted(r[0] for r in results)
    assert outcomes == ["conflict", "ok"]


def test_shared_reads_and_read_write_conflict(tmp_path: Path):
    _db_path, _engine, db, project, task_a, ws_a, task_b, ws_b = make_fixture(tmp_path)
    manager = WorkspaceLockManager(db)

    lock_a = manager.acquire(
        project_id=project.id,
        workspace_id=ws_a.id,
        task_id=task_a.id,
        resource_path="backend/auth/",
        lock_type="read",
    )
    lock_b = manager.acquire(
        project_id=project.id,
        workspace_id=ws_b.id,
        task_id=task_b.id,
        resource_path="backend/auth/service.py",
        lock_type="read",
    )
    assert lock_a.lock_state == "active"
    assert lock_b.lock_state == "active"

    # Write lock conflicts with existing read lock
    with pytest.raises(LockConflictError):
        manager.acquire(
            project_id=project.id,
            workspace_id=ws_b.id,
            task_id=task_b.id,
            resource_path="backend/auth/service.py",
            lock_type="write",
        )

    # Duplicate release is idempotent
    manager.release(lock_a.id)
    assert manager.release(lock_a.id).lock_state == "released"
    manager.release(lock_b.id)

    # Now write lock succeeds
    write_lock = manager.acquire(
        project_id=project.id,
        workspace_id=ws_b.id,
        task_id=task_b.id,
        resource_path="backend/auth/service.py",
        lock_type="write",
    )
    assert write_lock.lock_type == "write"


def test_heartbeat_renewal_and_safe_stale_recovery(tmp_path: Path):
    db_path, engine, db, project, task_a, ws_a, _task_b, _ws_b = make_fixture(tmp_path)
    manager = WorkspaceLockManager(db)

    # Simulate an active task owned by THIS live process
    task_a.status = TaskStatus.RUNNING.value
    db.add(task_a)
    db.commit()

    lock = manager.acquire(
        project_id=project.id,
        workspace_id=ws_a.id,
        task_id=task_a.id,
        resource_path="backend/auth/",
        lock_type="write",
        lease_seconds=10,
        pid=os.getpid(),
    )
    old_expires = lock.expires_at
    renewed = manager.renew(lock.id, task_id=task_a.id, lease_seconds=60)
    assert renewed.expires_at >= old_expires

    # Force expiry while process is still alive -> MUST refuse to reclaim!
    renewed.expires_at = datetime.now(UTC) - timedelta(seconds=30)
    db.add(renewed)
    db.commit()

    safety = manager.inspect_recovery_safety(renewed.id)
    assert safety["expired"] is True
    assert safety["safe_to_reclaim"] is False
    assert any(r.startswith("process_alive") for r in safety["reasons"])

    with pytest.raises(LockRecoveryError):
        manager.reclaim_stale(renewed.id)

    # Simulate process crash (non-existent PID) and reopen SQLite
    project_id = project.id
    lock_id = renewed.id
    renewed.pid = 99999999
    db.add(renewed)
    db.commit()
    db.close()
    engine.dispose()

    reopened_engine = make_engine(db_path)
    reopened_db = sessionmaker(bind=reopened_engine)()
    reopened_manager = WorkspaceLockManager(reopened_db)

    recovery = reopened_manager.recover_project(project_id)
    assert len(recovery["reclaimed"]) == 1
    assert recovery["skipped"] == []

    evidence = recovery["reclaimed"][0]
    assert evidence["pid_alive"] is False
    assert evidence["recovery_checkpoint_id"] is not None

    assert (
        reopened_db.query(TaskCheckpoint)
        .filter(TaskCheckpoint.id == evidence["recovery_checkpoint_id"])
        .count()
        == 1
    )
    assert (
        reopened_db.query(AuditLog)
        .filter(AuditLog.action == "stale_lock_reclaimed", AuditLog.resource_id == lock_id)
        .count()
        == 1
    )
    reopened_db.close()
    reopened_engine.dispose()
