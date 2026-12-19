"""Unit tests for Milestone 5 FileOwnershipManager."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import AuditLog, Base, Project, Task, Workspace
from app.workspaces.ownership import (
    FileOwnershipManager,
    InvalidOwnershipPathError,
    OwnershipConflictError,
    OwnershipScope,
    normalize_project_path,
)


def make_db(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'ownership.db'}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def make_project_with_tasks(tmp_path: Path, db, name: str = "proj"):
    root = tmp_path / name
    (root / "backend" / "auth").mkdir(parents=True)
    (root / "backend" / "database").mkdir(parents=True)
    (root / "frontend" / "auth").mkdir(parents=True)
    (root / "shared" / "contracts").mkdir(parents=True)
    (root / "backend" / "auth" / "service.py").write_text("x = 1\n")
    (root / "frontend" / "auth" / "login.tsx").write_text("export {}\n")

    project = Project(name=name, root_path=str(root))
    db.add(project)
    db.commit()

    task_a = Task(
        project_id=project.id, name="Task A", description="A", role_required="implementer"
    )
    task_b = Task(
        project_id=project.id, name="Task B", description="B", role_required="implementer"
    )
    db.add_all([task_a, task_b])
    db.commit()

    ws_a = Workspace(
        project_id=project.id,
        task_id=task_a.id,
        branch_name="agentos/task-a",
        worktree_path=str(root),
        status="active",
    )
    ws_b = Workspace(
        project_id=project.id,
        task_id=task_b.id,
        branch_name="agentos/task-b",
        worktree_path=str(root),
        status="active",
    )
    db.add_all([ws_a, ws_b])
    db.commit()
    return project, root, task_a, ws_a, task_b, ws_b


def test_overlapping_file_and_nested_directory_conflicts(tmp_path: Path):
    db = make_db(tmp_path)
    project, _root, task_a, ws_a, task_b, ws_b = make_project_with_tasks(tmp_path, db)
    manager = FileOwnershipManager(db)

    manager.claim(
        project_id=project.id,
        scope=OwnershipScope(
            task_id=task_a.id,
            workspace_id=ws_a.id,
            write_paths=["backend/auth/"],
        ),
    )

    with pytest.raises(OwnershipConflictError) as exc:
        manager.claim(
            project_id=project.id,
            scope=OwnershipScope(
                task_id=task_b.id,
                workspace_id=ws_b.id,
                write_paths=["backend/auth/service.py"],
            ),
        )
    assert exc.value.conflicts
    assert exc.value.conflicts[0]["existing_task_id"] == task_a.id

    # Parent directory write also conflicts with child write
    with pytest.raises(OwnershipConflictError):
        manager.claim(
            project_id=project.id,
            scope=OwnershipScope(
                task_id=task_b.id,
                workspace_id=ws_b.id,
                write_paths=["backend/"],
            ),
        )

    assert db.query(AuditLog).filter(AuditLog.action == "ownership_conflict_rejected").count() == 2


def test_non_overlapping_ownership_and_multiple_readers(tmp_path: Path):
    db = make_db(tmp_path)
    project, _root, task_a, ws_a, task_b, ws_b = make_project_with_tasks(tmp_path, db)
    manager = FileOwnershipManager(db)

    manager.claim(
        project_id=project.id,
        scope=OwnershipScope(
            task_id=task_a.id,
            workspace_id=ws_a.id,
            write_paths=["backend/auth/"],
            read_paths=["shared/contracts/"],
        ),
    )
    manager.claim(
        project_id=project.id,
        scope=OwnershipScope(
            task_id=task_b.id,
            workspace_id=ws_b.id,
            write_paths=["frontend/auth/"],
            read_paths=["shared/contracts/"],
        ),
    )

    assert len(manager.inspect_workspace(ws_a.id)) == 2
    assert len(manager.inspect_workspace(ws_b.id)) == 2


def test_read_write_conflict_and_glob_handling(tmp_path: Path):
    db = make_db(tmp_path)
    project, _root, task_a, ws_a, task_b, ws_b = make_project_with_tasks(tmp_path, db)
    manager = FileOwnershipManager(db)

    manager.claim(
        project_id=project.id,
        scope=OwnershipScope(
            task_id=task_a.id,
            workspace_id=ws_a.id,
            write_paths=["backend/auth/*.py"],
        ),
    )

    with pytest.raises(OwnershipConflictError):
        manager.claim(
            project_id=project.id,
            scope=OwnershipScope(
                task_id=task_b.id,
                workspace_id=ws_b.id,
                read_paths=["backend/auth/service.py"],
            ),
        )

    # Non-matching extension does not conflict
    claims = manager.claim(
        project_id=project.id,
        scope=OwnershipScope(
            task_id=task_b.id,
            workspace_id=ws_b.id,
            read_paths=["backend/database/schema.sql"],
        ),
    )
    assert len(claims) == 1


def test_invalid_paths_and_symlink_escape_rejected(tmp_path: Path):
    db = make_db(tmp_path)
    project, root, task_a, ws_a, _task_b, _ws_b = make_project_with_tasks(tmp_path, db)
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("secret\n")
    symlink = root / "backend" / "escape.txt"
    symlink.symlink_to(outside)

    for bad_path in [
        "../outside_secret.txt",
        "backend/../../outside_secret.txt",
        str(outside),
        "/etc/passwd",
        "",
        "   ",
        "backend/\x00file.py",
        "backend/escape.txt",
    ]:
        with pytest.raises(InvalidOwnershipPathError):
            normalize_project_path(bad_path, root)

    manager = FileOwnershipManager(db)
    with pytest.raises(InvalidOwnershipPathError):
        manager.claim(
            project_id=project.id,
            scope=OwnershipScope(
                task_id=task_a.id,
                workspace_id=ws_a.id,
                write_paths=["backend/escape.txt"],
            ),
        )


def test_ownership_release_expiry_and_transfer(tmp_path: Path):
    db = make_db(tmp_path)
    project, _root, task_a, ws_a, task_b, ws_b = make_project_with_tasks(tmp_path, db)
    manager = FileOwnershipManager(db)

    claims = manager.claim(
        project_id=project.id,
        scope=OwnershipScope(
            task_id=task_a.id,
            workspace_id=ws_a.id,
            write_paths=["backend/auth/service.py"],
        ),
    )
    claim = claims[0]

    # Transfer to task_b
    transferred = manager.transfer(claim.id, to_task_id=task_b.id, to_workspace_id=ws_b.id)
    assert transferred.task_id == task_b.id
    assert transferred.workspace_id == ws_b.id
    assert transferred.status == "active"
    assert manager.inspect_task(task_a.id) == []
    assert [c.id for c in manager.inspect_task(task_b.id)] == [transferred.id]

    # Unauthorized release by wrong task rejected
    with pytest.raises(PermissionError):
        manager.release(transferred.id, task_id=task_a.id)

    # Release by owner succeeds and allows task_a to reclaim
    manager.release(transferred.id, task_id=task_b.id)
    reclaimed = manager.claim(
        project_id=project.id,
        scope=OwnershipScope(
            task_id=task_a.id,
            workspace_id=ws_a.id,
            write_paths=["backend/auth/service.py"],
        ),
    )[0]
    assert reclaimed.task_id == task_a.id

    # Expiry releases stale claim automatically
    reclaimed.expires_at = datetime.now(UTC) - timedelta(seconds=10)
    db.add(reclaimed)
    db.commit()
    assert manager.expire_stale(project.id) == 1
    assert manager.inspect_task(task_a.id) == []


def test_cross_project_ownership_rejected(tmp_path: Path):
    db = make_db(tmp_path)
    proj_a, _root_a, task_a, ws_a, _task_a2, _ws_a2 = make_project_with_tasks(
        tmp_path, db, name="proj_a"
    )
    proj_b, _root_b, task_b, ws_b, _task_b2, _ws_b2 = make_project_with_tasks(
        tmp_path, db, name="proj_b"
    )
    manager = FileOwnershipManager(db)

    # Claiming with task/workspace from another project fails
    with pytest.raises(PermissionError):
        manager.claim(
            project_id=proj_a.id,
            scope=OwnershipScope(
                task_id=task_b.id,
                workspace_id=ws_b.id,
                write_paths=["backend/auth/"],
            ),
        )

    claim_a = manager.claim(
        project_id=proj_a.id,
        scope=OwnershipScope(
            task_id=task_a.id,
            workspace_id=ws_a.id,
            write_paths=["backend/auth/"],
        ),
    )[0]

    # Transferring across projects fails
    with pytest.raises(PermissionError):
        manager.transfer(claim_a.id, to_task_id=task_b.id, to_workspace_id=ws_b.id)

    # Same relative path in a different project does NOT conflict
    claim_b = manager.claim(
        project_id=proj_b.id,
        scope=OwnershipScope(
            task_id=task_b.id,
            workspace_id=ws_b.id,
            write_paths=["backend/auth/"],
        ),
    )[0]
    assert claim_b.status == "active"
