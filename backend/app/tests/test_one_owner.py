"""Two windows never own the same file, and nobody keeps one for good by crashing (F-321)."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.liveness import process_token
from app.database.models import (
    AuditLog,
    FileOwnership,
    Project,
    Task,
    TaskCheckpoint,
    Workspace,
)
from app.database.session import create_session_factory
from app.tests.test_workflow_end_to_end import git
from app.workspaces.ownership import (
    FileOwnershipManager,
    OwnershipConflictError,
    OwnershipScope,
)


@pytest.fixture
def project(production_db: Session, tmp_path: Path) -> Project:
    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "a.py").write_text("x = 1\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "start")
    row = Project(name="p", root_path=str(root), default_branch="main")
    production_db.add(row)
    production_db.commit()
    return row


def step(db: Session, project: Project, name: str, status: str = "READY") -> OwnershipScope:
    """A step with a copy of its own, as every changing step has one."""
    root = Path(project.root_path)
    copy = root.parent / f"copy-{name}"
    git(root, "worktree", "add", "-q", "-b", name, str(copy))
    head = git(copy, "rev-parse", "HEAD").strip()
    task = Task(project_id=project.id, name=f"[w:x] {name}", description="d", status=status,
                role_required="backend_developer")  # fmt: skip
    db.add(task)
    db.flush()
    space = Workspace(
        project_id=project.id,
        task_id=task.id,
        branch_name=name,
        worktree_path=str(copy),
        file_ownership_json={"base_commit": head},
    )
    db.add(space)
    db.commit()
    return OwnershipScope(task_id=task.id, workspace_id=space.id, write_paths=["a.py"])


def claim(db: Session, project: Project, scope: OwnershipScope) -> list[FileOwnership]:
    return FileOwnershipManager(db).claim(project_id=project.id, scope=scope)


def active(db: Session) -> list[FileOwnership]:
    db.expire_all()
    return db.query(FileOwnership).filter_by(status="active").all()


@pytest.mark.parametrize("paths", [["a.py"], ["a.py", "src/"], ["*.py"]])
def test_of_many_windows_exactly_one_gets_the_file(
    paths: list[str], production_db: Session, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Looking and claiming were two steps, and both windows saw the file as free."""
    scopes = [
        step(production_db, project, f"w{number}").model_copy(update={"write_paths": paths})
        for number in range(4)
    ]
    sessions = create_session_factory(production_db.get_bind())  # type: ignore[arg-type]
    look, start = FileOwnershipManager._conflicts_with, threading.Barrier(len(scopes))

    def slowly(self: FileOwnershipManager, *args: object, **more: object) -> list:
        found = look(self, *args, **more)
        time.sleep(0.15)  # Between looking and claiming, where the other one came in.
        return found

    monkeypatch.setattr(FileOwnershipManager, "_conflicts_with", slowly)
    said: list[str] = []

    def window(scope: OwnershipScope) -> None:
        with sessions() as db:
            start.wait()
            try:
                claim(db, project, scope)
                said.append("got it")
            except OwnershipConflictError as exc:
                said.append(str(exc))

    threads = [threading.Thread(target=window, args=(scope,)) for scope in scopes]
    [thread.start() for thread in threads]
    [thread.join(30) for thread in threads]
    assert len(said) == 4 and said.count("got it") == 1, said
    owners = {row.task_id for row in active(production_db)}
    assert len(owners) == 1
    refused = [line for line in said if line != "got it"]
    assert all("belongs to 'w" in line and "/cancel" in line for line in refused), refused
    audit = production_db.query(AuditLog).filter_by(action="ownership_conflict_rejected")
    assert audit.count() == 3, "each refusal is on record"


def test_a_busy_database_is_said_in_plain_words(
    production_db: Session, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    scope = step(production_db, project, "one")
    sessions = create_session_factory(production_db.get_bind())  # type: ignore[arg-type]
    production_db.execute(text("PRAGMA busy_timeout=50"))
    with sessions() as other:
        other.execute(text("BEGIN IMMEDIATE"))
        with pytest.raises(OwnershipConflictError, match="Another window of AgentOS is saving"):
            claim(production_db, project, scope)
        other.rollback()
    assert len(claim(production_db, project, scope)) == 1, "and then it works"


def test_an_error_while_claiming_keeps_nobody_from_writing(
    production_db: Session, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    scope = step(production_db, project, "one")
    with monkeypatch.context() as broken:
        broken.setattr(FileOwnershipManager, "_sync_workspace_summary", None)
        with pytest.raises(TypeError):
            claim(production_db, project, scope)
    assert active(production_db) == [], "half a claim is none"
    sessions = create_session_factory(production_db.get_bind())  # type: ignore[arg-type]
    with sessions() as other:
        assert len(claim(other, project, scope)) == 1


@pytest.mark.parametrize(
    ("status", "work", "owner", "freed"),
    [
        ("COMPLETED", None, None, True),
        ("CANCELLED", "file", None, True),
        ("FAILED", None, None, True),
        ("INTERRUPTED", None, None, True),
        ("FAILED", "file", None, False),
        ("INTERRUPTED", "commit", None, False),
        ("INTERRUPTED", "gone", None, True),
        ("INTERRUPTED", "gone, with a commit", None, False),
        ("INTERRUPTED", "hidden file", None, False),
        ("INTERRUPTED", "ignored file", None, False),
        ("INTERRUPTED", "filter", None, False),
        ("INTERRUPTED", "only a cache", None, True),
        ("RUNNING", None, "dead", True),
        ("RUNNING", None, "alive", False),
        ("RUNNING", None, None, False),
        ("RUNNING", "file", "dead", False),
        ("VERIFYING", None, None, False),
        ("PAUSED", None, None, False),
        ("PAUSED", None, "dead", True),
        ("PAUSED", "file", "dead", False),
        ("READY", None, None, False),
        ("READY", None, "dead", True),
        ("READY", None, "alive", False),
        ("QUEUED", None, "dead", True),
    ],
)
def test_what_is_left_behind_is_freed_and_work_is_not(
    status: str, work: str | None, owner: str | None, freed: bool,
    production_db: Session, project: Project,
) -> None:  # fmt: skip
    old, new = step(production_db, project, "old"), step(production_db, project, "new")
    claim(production_db, project, old)
    holder = production_db.get(Task, old.task_id)
    holder.status = status
    if owner is not None:
        token = process_token() if owner == "alive" else "999999@Thu Jan 1 00:00:00 1970"
        production_db.add(TaskCheckpoint(task_id=holder.id, checkpoint_type="coding_run_started",
                                         payload_json={"owner": token}))  # fmt: skip
    production_db.commit()
    copy = Path(production_db.get(Workspace, old.workspace_id).worktree_path)
    ran = copy.parent / "the-filter-ran"
    if work in {"file", "commit", "gone, with a commit"}:
        (copy / "a.py").write_text("x = 2\n")
    if work in {"commit", "gone, with a commit"}:
        git(copy, "commit", "-qam", "half done")
    if work in {"gone", "gone, with a commit"}:
        git(Path(project.root_path), "worktree", "remove", "--force", str(copy))
    if work == "hidden file":
        git(copy, "config", "status.showUntrackedFiles", "no")
        (copy / "new.py").write_text("y = 1\n")
    if work == "ignored file":
        (copy / ".gitignore").write_text("*.out\n.gitignore\n")
        (copy / "result.out").write_text("42\n")
    if work == "only a cache":
        (copy / "__pycache__").mkdir()
        (copy / "__pycache__" / "a.cpython-313.pyc").write_bytes(b"x")
    if work == "filter":
        (copy / "clean.sh").write_text(f"#!/bin/sh\ntouch '{ran}'\ncat\n")
        (copy / "clean.sh").chmod(0o755)
        git(copy, "config", "filter.x.clean", "./clean.sh")
        (copy / ".gitattributes").write_text("*.py filter=x\n")
    if freed:
        claim(production_db, project, new)
        assert [row.task_id for row in active(production_db)] == [new.task_id]
        kept = production_db.query(AuditLog).filter_by(action="ownership_recovered").one()
        assert kept.metadata_json["task_status"] == status
        return
    with pytest.raises(OwnershipConflictError) as refused:
        claim(production_db, project, new)
    said = str(refused.value)
    assert f"a.py belongs to 'old' ({old.task_id[:8]}) since " in said
    assert f"which is {status}" in said and f"/cancel {old.task_id[:8]}" in said
    assert [row.task_id for row in active(production_db)] == [old.task_id]
    assert not ran.exists(), "looking at a copy runs nothing of it"


def test_a_step_that_goes_on_meanwhile_keeps_its_files(
    production_db: Session, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Looking into the copy takes a moment. In that moment the step was started again."""
    old, new = step(production_db, project, "old"), step(production_db, project, "new")
    claim(production_db, project, old)
    production_db.get(Task, old.task_id).status = "FAILED"
    production_db.commit()
    sessions = create_session_factory(production_db.get_bind())  # type: ignore[arg-type]

    def begins(*_args: object) -> bool:
        with sessions() as other:
            other.get(Task, old.task_id).status = "READY"
            other.commit()
        return True

    monkeypatch.setattr("app.workspaces.ownership._is_untouched", begins)
    with pytest.raises(OwnershipConflictError):
        claim(production_db, project, new)
    assert [row.task_id for row in active(production_db)] == [old.task_id]


def test_no_answer_about_a_process_is_no_proof_that_it_is_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import subprocess

    from app.core.liveness import is_owner_alive

    parent = process_token(os.getppid())
    assert process_token(), "known before nobody answers any more"

    def hangs(*_args: object, **_more: object) -> None:
        raise subprocess.TimeoutExpired("ps", 5)

    monkeypatch.setattr("app.core.liveness.subprocess.run", hangs)
    assert is_owner_alive(parent) and is_owner_alive(process_token())
    assert not is_owner_alive(f"{os.getpid()}@some other time"), "this one is known without asking"
    assert not is_owner_alive("999999@Thu Jan 1 00:00:00 1970") and not is_owner_alive("x")


def test_a_step_gets_its_files_back_when_it_goes_on(
    production_db: Session, project: Project
) -> None:
    from app.services.coding_run_service import CodingRunService

    old = step(production_db, project, "old", "FAILED")
    claim(production_db, project, old)
    assert FileOwnershipManager(production_db).release_left_behind(project.id) == ["old"]
    run = object.__new__(CodingRunService)
    run.db = production_db
    task = production_db.get(Task, old.task_id)
    assert run.scope_before(task) == ["a.py"], "nobody has to be asked again"
    claim(production_db, project, old)
    assert run.scope_before(task) == ["a.py"] and len(active(production_db)) == 1


def test_a_transfer_happens_once(production_db: Session, project: Project) -> None:
    old, new = step(production_db, project, "old"), step(production_db, project, "new")
    row = claim(production_db, project, old)[0]
    manager = FileOwnershipManager(production_db)
    manager.transfer(row.id, to_task_id=new.task_id, to_workspace_id=new.workspace_id)
    with pytest.raises(ValueError, match="Only active"):
        manager.transfer(row.id, to_task_id=new.task_id, to_workspace_id=new.workspace_id)
    assert [item.task_id for item in active(production_db)] == [new.task_id]


@pytest.mark.parametrize(
    ("one", "other"),
    [("Notes.md", "notes.md"), ("caf\u00e9.md", "cafe\u0301.md"), ("a.py", "link.py")],
)
def test_other_spellings_of_a_file_are_the_same_file(
    one: str, other: str, production_db: Session, project: Project
) -> None:
    """On a Mac these are one file. The second owner only found out at the merge."""
    (Path(project.root_path) / "link.py").symlink_to("a.py")
    first, second = step(production_db, project, "first"), step(production_db, project, "second")
    claim(production_db, project, first.model_copy(update={"write_paths": [one]}))
    with pytest.raises(OwnershipConflictError, match="belongs to 'first'"):
        claim(production_db, project, second.model_copy(update={"write_paths": [other]}))


def test_the_guided_terminal_says_who_holds_the_file(
    production_db: Session, project: Project
) -> None:
    """It said "a change waits for your decision", and there was none."""
    from app.services.coding_run_service import CodingRunError
    from app.tui.guided import GuidedWork

    first, second = step(production_db, project, "first"), step(production_db, project, "second")
    claim(production_db, project, first)
    guided = object.__new__(GuidedWork)
    guided.db, told = production_db, []
    guided._error = lambda text: told.append(str(text))
    guided._say = lambda text, **_more: told.append(str(text))
    for change, words in (([], "belongs to 'first'"), ([first], "waits for your decision")):
        waiting = [type("C", (), {"id": "c" * 36, "task_id": item.task_id}) for item in change]
        guided._open_changes = lambda found=waiting: found
        try:
            claim(production_db, project, second)
        except OwnershipConflictError as exc:
            problem = CodingRunError("SCOPE_IN_USE", str(exc))
            problem.__cause__ = exc
            guided._say_files_wait(problem)
        assert words in told[0]
        told.clear()


def test_an_error_while_freeing_keeps_nobody_from_writing(
    production_db: Session, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = step(production_db, project, "old"), step(production_db, project, "new")
    claim(production_db, project, old)
    production_db.get(Task, old.task_id).status = "FAILED"
    production_db.commit()
    with monkeypatch.context() as broken:
        broken.setattr(FileOwnershipManager, "_sync_workspace_summary", None)
        with pytest.raises(TypeError):
            FileOwnershipManager(production_db).release_left_behind(project.id)
    sessions = create_session_factory(production_db.get_bind())  # type: ignore[arg-type]
    with sessions() as other:
        assert claim(other, project, new), "the database is free, and so are the files"


def test_a_file_behind_a_linked_folder_is_the_same_file(
    production_db: Session, project: Project
) -> None:
    root = Path(project.root_path)
    (root / "src").mkdir()
    (root / "src" / "b.py").write_text("x = 1\n")
    (root / "link").symlink_to("src")
    first, second = step(production_db, project, "first"), step(production_db, project, "second")
    claim(production_db, project, first.model_copy(update={"write_paths": ["src/b.py"]}))
    with pytest.raises(OwnershipConflictError, match="belongs to 'first'"):
        claim(production_db, project, second.model_copy(update={"write_paths": ["link/b.py"]}))

