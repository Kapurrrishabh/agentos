"""CLI tests for Milestone 5 workspaces, ownership, locks, and integration commands."""

import subprocess
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from typer.testing import CliRunner

from app import cli
from app.database.models import Base, Project, Task
from app.services.workspace_service import WorkspaceService
from app.workspaces.locks import WorkspaceLockManager
from app.workspaces.ownership import FileOwnershipManager, OwnershipScope
from app.workspaces.proposals import IntegrationProposalService

runner = CliRunner()


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_m5_cli_commands_end_to_end(monkeypatch, tmp_path: Path):
    db_path = tmp_path / "cli_m5.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    monkeypatch.setattr(cli, "engine", engine)
    monkeypatch.setattr(cli, "SessionLocal", SessionFactory)

    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "agentos@example.test")
    git(repo, "config", "user.name", "AgentOS")
    (repo / "README.md").write_text("hello\n")
    git(repo, "add", "README.md")
    git(repo, "commit", "-m", "init")

    db = SessionFactory()
    project = Project(name="CLIProj", root_path=str(repo), default_branch="main")
    db.add(project)
    db.commit()
    task = Task(
        project_id=project.id, name="CLI Task", description="T", role_required="implementer"
    )
    db.add(task)
    db.commit()

    ws_service = WorkspaceService(db)
    ws = ws_service.create_or_resume(project, task)
    FileOwnershipManager(db).claim(
        project_id=project.id,
        scope=OwnershipScope(task_id=task.id, workspace_id=ws.id, write_paths=["README.md"]),
    )
    WorkspaceLockManager(db).acquire(
        project_id=project.id,
        workspace_id=ws.id,
        task_id=task.id,
        resource_path="README.md",
        lock_type="write",
    )
    (Path(ws.worktree_path) / "README.md").write_text("hello world\n")
    ws_service.checkpoint_successful_changes(ws)

    proposal = IntegrationProposalService(db).create_proposal(
        project_id=project.id,
        task_id=task.id,
        workspace_id=ws.id,
        run_verification=False,
    )
    ws_id, task_id, prop_id = ws.id, task.id, proposal.id
    db.close()

    for args in (
        ["workspaces"],
        ["workspaces", "inspect", ws_id],
        ["workspaces", "locks"],
        ["workspaces", "ownership", ws_id],
        ["tasks", "ownership", task_id],
        ["integration", "proposals"],
        ["integration", "inspect", prop_id],
        ["integration", "diff", prop_id],
    ):
        result = runner.invoke(cli.app, args)
        assert result.exit_code == 0, f"{args} failed: {result.output}"

    # Approve non-interactively
    approve_res = runner.invoke(
        cli.app, ["integration", "approve", prop_id, "--yes", "--actor", "cli-tester"]
    )
    assert approve_res.exit_code == 0, approve_res.output
    assert "APPROVED" in approve_res.output

    # Apply without --allow-protected fails on main
    blocked_res = runner.invoke(cli.app, ["integration", "apply", prop_id, "--yes"])
    assert blocked_res.exit_code == 1
    assert "protected" in blocked_res.output

    # Apply with --allow-protected succeeds
    apply_res = runner.invoke(
        cli.app, ["integration", "apply", prop_id, "--yes", "--allow-protected"]
    )
    assert apply_res.exit_code == 0, apply_res.output
    assert "MERGED" in apply_res.output
    assert (repo / "README.md").read_text() == "hello world\n"
    engine.dispose()
