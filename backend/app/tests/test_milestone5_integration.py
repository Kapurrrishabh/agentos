"""Integration tests for Git integration, verification, proposals, approvals, and migrations."""

import subprocess
import sys
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from alembic import command
from app.database.models import (
    Approval,
    Artifact,
    AuditLog,
    Base,
    IntegrationApprovalHistory,
    IntegrationCheck,
    Project,
    ProposalStatus,
    Task,
)
from app.services.workspace_service import WorkspaceService
from app.workspaces.integration import (
    GitBaselineError,
    GitIntegrationManager,
    MainBranchProtectionError,
)
from app.workspaces.ownership import FileOwnershipManager, OwnershipScope
from app.workspaces.proposals import (
    IntegrationProposalService,
    InvalidProposalTransitionError,
    StaleProposalError,
)
from app.workspaces.verification import VerificationCommand


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def init_disposable_repo(repo: Path, branch: str = "main") -> str:
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-b", branch)
    git(repo, "config", "user.email", "agentos@example.test")
    git(repo, "config", "user.name", "AgentOS")
    (repo / "README.md").write_text("initial\n")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("VALUE = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "initial baseline")
    return git(repo, "rev-parse", "HEAD")


def make_db(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


def test_empty_repo_raises_baseline_error(tmp_path: Path):
    empty_repo = tmp_path / "empty_repo"
    empty_repo.mkdir()
    git(empty_repo, "init", "-b", "main")
    _eng, db = make_db(tmp_path / "baseline.db")
    project = Project(name="Empty", root_path=str(empty_repo), default_branch="main")
    db.add(project)
    db.commit()

    with pytest.raises(GitBaselineError, match="no commit history"):
        GitIntegrationManager(db).verify_repository_and_baseline(project)


def test_diff_evidence_verification_pass_and_fail(tmp_path: Path):
    repo = tmp_path / "repo"
    init_disposable_repo(repo)
    db_path = tmp_path / "m5.db"
    engine, db = make_db(db_path)

    project = Project(name="VerifyProj", root_path=str(repo), default_branch="main")
    db.add(project)
    db.commit()
    task = Task(
        project_id=project.id, name="Add feature", description="Add", role_required="implementer"
    )
    db.add(task)
    db.commit()

    ws_service = WorkspaceService(db)
    ws = ws_service.create_or_resume(project, task)
    FileOwnershipManager(db).claim(
        project_id=project.id,
        scope=OwnershipScope(
            task_id=task.id,
            workspace_id=ws.id,
            write_paths=["src/feature.py"],
        ),
    )
    wt = Path(ws.worktree_path)
    (wt / "src" / "feature.py").write_text("def greet():\n    return 'hello'\n")
    ws_service.checkpoint_successful_changes(ws)

    proposals = IntegrationProposalService(db)

    import hashlib
    import json
    import shlex

    from app.security.redaction import SecretRedactor
    from app.workspaces.verification_approval import (
        VerificationApprovalService,
        VerificationCommandBinding,
        prompt_verification_approval,
    )

    def _approve_ver_cmd(cmd: VerificationCommand) -> None:
        cfg_sha = hashlib.sha256(
            json.dumps([cmd.model_dump(mode="json")], sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest()
        binding = VerificationCommandBinding.create(
            canonical_repo_root=str(wt.resolve()),
            config_sources=("explicit",),
            config_sha256=cfg_sha,
            executable_path=str(Path(sys.executable).resolve()),
            argv=shlex.split(cmd.command or ""),
            canonical_working_dir=str(wt.resolve()),
            scopes=("unit_tests",),
            redactor=SecretRedactor(),
        )
        from types import SimpleNamespace
        from unittest.mock import patch

        from app.workspaces import verification_approval as va_module

        svc = VerificationApprovalService(db)
        req = svc.request_approval(binding, task_id=task.id, requested_by="test")
        fake_tty = SimpleNamespace(
            stdin=SimpleNamespace(isatty=lambda: True, readline=lambda: "y\n"),
            stdout=SimpleNamespace(
                isatty=lambda: True, write=lambda _s: len(_s), flush=lambda: None
            ),
        )
        with patch.object(va_module, "sys", fake_tty):
            confirmation = prompt_verification_approval(req)
        assert confirmation is not None
        svc.grant_approval(
            req.id, approved_by="reviewer", confirmation=confirmation, actor_type="human_cli"
        )

    fail_cmd = VerificationCommand(
        check_type="unit_tests",
        command=(
            f"{sys.executable} -c "
            "'import sys; print(\"boom\", file=sys.stderr); sys.exit(2)'"
        ),
    )
    _approve_ver_cmd(fail_cmd)

    # Failed check blocks proposal
    failed = proposals.create_proposal(
        project_id=project.id,
        task_id=task.id,
        workspace_id=ws.id,
        verification_commands=[fail_cmd],
    )
    assert failed.status == ProposalStatus.CHECKS_FAILED.value
    assert failed.verification_json["tests"] == "failed"
    checks = proposals.get_checks(failed.id)
    assert len(checks) == 1
    assert checks[0].exit_code == 2
    assert "boom" in checks[0].stderr

    # Cannot approve a CHECKS_FAILED proposal
    with pytest.raises(InvalidProposalTransitionError):
        proposals.approve(failed.id, actor="reviewer")

    pass_cmd = VerificationCommand(
        check_type="unit_tests",
        command=f"{sys.executable} -c 'print(\"ok\")'",
    )
    _approve_ver_cmd(pass_cmd)

    # Passing check marks READY_FOR_REVIEW and persists diff artifact
    passed = proposals.refresh_proposal(
        failed.id,
        verification_commands=[pass_cmd],
    )
    assert passed.status == ProposalStatus.READY_FOR_REVIEW.value
    assert passed.verification_json["tests"] == "passed"
    assert passed.verification_json["lint"] == "not_run"
    assert "src/feature.py" in passed.changed_files_json
    assert db.query(Artifact).filter(Artifact.artifact_type == "integration_diff").count() == 1
    assert db.query(IntegrationCheck).filter(IntegrationCheck.proposal_id == passed.id).count() == 2

    # SQLite reopen preserves proposal and evidence
    pid = passed.id
    diff_hash = passed.diff_hash
    db.close()
    engine.dispose()

    re_eng, re_db = make_db(db_path)
    reloaded = IntegrationProposalService(re_db).get_proposal(pid)
    assert reloaded.status == ProposalStatus.READY_FOR_REVIEW.value
    assert reloaded.diff_hash == diff_hash
    re_db.close()
    re_eng.dispose()


def test_approve_apply_protected_branch_and_no_auto_merge(tmp_path: Path):
    repo = tmp_path / "repo"
    base_commit = init_disposable_repo(repo)
    _eng, db = make_db(tmp_path / "apply.db")

    project = Project(name="ApplyProj", root_path=str(repo), default_branch="main")
    db.add(project)
    db.commit()
    task = Task(
        project_id=project.id, name="Implement", description="Impl", role_required="implementer"
    )
    db.add(task)
    db.commit()

    ws_service = WorkspaceService(db)
    ws = ws_service.create_or_resume(project, task)
    FileOwnershipManager(db).claim(
        project_id=project.id,
        scope=OwnershipScope(
            task_id=task.id,
            workspace_id=ws.id,
            write_paths=["src/new_mod.py"],
        ),
    )
    wt = Path(ws.worktree_path)
    (wt / "src" / "new_mod.py").write_text("ANSWER = 42\n")
    ws_service.checkpoint_successful_changes(ws)

    proposals = IntegrationProposalService(db)
    proposal = proposals.create_proposal(
        project_id=project.id,
        task_id=task.id,
        workspace_id=ws.id,
        run_verification=False,
    )
    # Main branch must remain untouched after proposal creation
    assert git(repo, "rev-parse", "main") == base_commit
    assert proposal.status == ProposalStatus.READY_FOR_REVIEW.value

    approved = proposals.approve(
        proposal.id, actor="alice", note="LGTM", accept_unverified=True
    )
    assert approved.status == ProposalStatus.APPROVED.value
    assert approved.approved_diff_hash == approved.diff_hash
    assert approved.approved_by == "alice"
    assert db.query(Approval).filter(Approval.approval_status == "approved").count() == 1

    # Main branch is STILL untouched until explicit apply
    assert git(repo, "rev-parse", "main") == base_commit

    # Protected branch refusal when allow_protected=False
    with pytest.raises(MainBranchProtectionError):
        proposals.apply(approved.id, actor="alice", allow_protected=False)
    assert git(repo, "rev-parse", "main") == base_commit

    # Explicit apply with allow_protected=True merges safely
    merged = proposals.apply(approved.id, actor="alice", allow_protected=True)
    assert merged.status == ProposalStatus.MERGED.value
    assert merged.merge_commit is not None
    assert git(repo, "rev-parse", "main") == merged.merge_commit
    assert (repo / "src" / "new_mod.py").read_text() == "ANSWER = 42\n"


def test_diff_hash_change_invalidates_approval_and_rejection_flow(tmp_path: Path):
    repo = tmp_path / "repo"
    init_disposable_repo(repo)
    _eng, db = make_db(tmp_path / "stale.db")

    project = Project(name="StaleProj", root_path=str(repo), default_branch="main")
    db.add(project)
    db.commit()
    task = Task(
        project_id=project.id, name="Change", description="Change", role_required="implementer"
    )
    db.add(task)
    db.commit()

    ws_service = WorkspaceService(db)
    ws = ws_service.create_or_resume(project, task)
    FileOwnershipManager(db).claim(
        project_id=project.id,
        scope=OwnershipScope(
            task_id=task.id,
            workspace_id=ws.id,
            write_paths=["src/app.py"],
        ),
    )
    wt = Path(ws.worktree_path)
    (wt / "src" / "app.py").write_text("VALUE = 2\n")
    ws_service.checkpoint_successful_changes(ws)

    proposals = IntegrationProposalService(db)
    proposal = proposals.create_proposal(
        project_id=project.id,
        task_id=task.id,
        workspace_id=ws.id,
        run_verification=False,
    )
    proposals.approve(proposal.id, actor="alice", accept_unverified=True)

    # Mutate branch AFTER approval!
    (wt / "src" / "app.py").write_text("VALUE = 999\n")
    git(wt, "add", "src/app.py")
    git(wt, "commit", "-m", "post-approval drift")

    with pytest.raises(StaleProposalError):
        proposals.apply(proposal.id, actor="alice", allow_protected=True)

    db.refresh(proposal)
    assert proposal.status == ProposalStatus.READY_FOR_REVIEW.value
    assert proposal.approved_diff_hash is None
    assert proposal.version == 2
    assert (
        db.query(IntegrationApprovalHistory)
        .filter(
            IntegrationApprovalHistory.proposal_id == proposal.id,
            IntegrationApprovalHistory.action == "invalidated",
        )
        .count()
        == 1
    )

    # Rejection flow records audit + history
    rejected = proposals.reject(proposal.id, actor="bob", reason="Unexpected change")
    assert rejected.status == ProposalStatus.REJECTED.value
    assert rejected.rejected_by == "bob"
    assert (
        db.query(AuditLog)
        .filter(
            AuditLog.action == "integration_proposal_rejected",
            AuditLog.resource_id == proposal.id,
        )
        .count()
        == 1
    )


def test_merge_conflict_detection_and_failed_work_preservation(tmp_path: Path):
    repo = tmp_path / "repo"
    init_disposable_repo(repo)
    _eng, db = make_db(tmp_path / "conflict.db")

    project = Project(name="ConflictProj", root_path=str(repo), default_branch="main")
    db.add(project)
    db.commit()
    task_a = Task(
        project_id=project.id, name="Task A", description="A", role_required="implementer"
    )
    db.add(task_a)
    db.commit()

    ws_service = WorkspaceService(db)
    ws_a = ws_service.create_or_resume(project, task_a)
    FileOwnershipManager(db).claim(
        project_id=project.id,
        scope=OwnershipScope(task_id=task_a.id, workspace_id=ws_a.id, write_paths=["src/app.py"]),
    )
    wt_a = Path(ws_a.worktree_path)
    (wt_a / "src" / "app.py").write_text("VALUE = 100\n")
    ws_service.preserve_failed_changes(ws_a)
    assert (wt_a / "src" / "app.py").read_text() == "VALUE = 100\n"

    # Advance main with conflicting edit
    (repo / "src" / "app.py").write_text("VALUE = 200\n")
    git(repo, "add", "src/app.py")
    git(repo, "commit", "-m", "main conflicting edit")

    git_mgr = GitIntegrationManager(db)
    conflict_info = git_mgr.detect_merge_conflicts(project, ws_a.branch_name, "main")
    assert conflict_info["has_conflicts"] is True

    # Proposal creation marks CHECKS_FAILED due to merge conflict
    proposal = IntegrationProposalService(db).create_proposal(
        project_id=project.id,
        task_id=task_a.id,
        workspace_id=ws_a.id,
        run_verification=False,
    )
    assert proposal.status == ProposalStatus.CHECKS_FAILED.value
    # Failed work remains preserved on the task branch
    assert (wt_a / "src" / "app.py").read_text() == "VALUE = 100\n"


def test_ownership_violation_blocks_integration_proposal(tmp_path: Path):
    repo = tmp_path / "repo"
    init_disposable_repo(repo)
    _eng, db = make_db(tmp_path / "own_block.db")

    project = Project(name="OwnProj", root_path=str(repo), default_branch="main")
    db.add(project)
    db.commit()
    task = Task(project_id=project.id, name="Task", description="T", role_required="implementer")
    db.add(task)
    db.commit()

    ws_service = WorkspaceService(db)
    ws = ws_service.create_or_resume(project, task)
    FileOwnershipManager(db).claim(
        project_id=project.id,
        scope=OwnershipScope(task_id=task.id, workspace_id=ws.id, write_paths=["docs/"]),
    )
    wt = Path(ws.worktree_path)
    (wt / "src" / "app.py").write_text("VALUE = 77\n")
    ws_service.checkpoint_successful_changes(ws)

    proposal = IntegrationProposalService(db).create_proposal(
        project_id=project.id,
        task_id=task.id,
        workspace_id=ws.id,
        run_verification=False,
    )
    assert proposal.status == ProposalStatus.CHECKS_FAILED.value
    assert "ownership violations" in (proposal.error_message or "")


def test_alembic_m5_migration_upgrade_and_downgrade(tmp_path: Path):
    backend_dir = Path(__file__).resolve().parents[2]
    db_path = tmp_path / "alembic_m5.db"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")

    command.upgrade(cfg, "head")
    eng = create_engine(f"sqlite:///{db_path}")
    tables_up = set(inspect(eng).get_table_names())
    for table in (
        "file_ownerships",
        "workspace_locks",
        "integration_proposals",
        "integration_checks",
        "integration_approval_history",
    ):
        assert table in tables_up

    command.downgrade(cfg, "c9d2a730f114")
    tables_down = set(inspect(eng).get_table_names())
    for table in (
        "file_ownerships",
        "workspace_locks",
        "integration_proposals",
        "integration_checks",
        "integration_approval_history",
    ):
        assert table not in tables_down

    # Re-upgrade cleanly
    command.upgrade(cfg, "head")
    eng.dispose()
