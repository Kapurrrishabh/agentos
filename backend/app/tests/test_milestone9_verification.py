"""Integration tests for Milestone 9 verification, independent review, and bounded correction."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Artifact, Base, Project, ProposalStatus, Task
from app.services.workspace_service import WorkspaceService
from app.verification.pipeline import VerificationPipeline
from app.verification.reviewer import IndependentReviewer
from app.verification.schemas import ReviewFinding, ReviewReport
from app.workspaces.ownership import FileOwnershipManager, OwnershipScope
from app.workspaces.verification import VerificationCommand


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "agentos@example.test")
    git(repo, "config", "user.name", "AgentOS")
    (repo / "README.md").write_text("init\n")
    (repo / "auth.py").write_text("def check(tok):\n    return False\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "init")


def make_db(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


@pytest.mark.asyncio
async def test_verification_pipeline_bounded_self_correction_succeeds(tmp_path: Path):
    repo = tmp_path / "repo"
    init_repo(repo)
    eng, db = make_db(tmp_path / "m9_fix.db")
    project = Project(name="M9", root_path=str(repo), default_branch="main")
    db.add(project)
    db.commit()
    task = Task(
        project_id=project.id, name="Fix auth", description="Fix", role_required="implementer"
    )
    db.add(task)
    db.commit()

    ws_svc = WorkspaceService(db)
    ws = ws_svc.create_or_resume(project, task)
    wt = Path(ws.worktree_path)
    FileOwnershipManager(db).claim(
        project_id=project.id,
        scope=OwnershipScope(task_id=task.id, workspace_id=ws.id, write_paths=["auth.py"]),
    )

    # Initial broken edit
    (wt / "auth.py").write_text("def check(tok):\n    return False\n")
    ws_svc.checkpoint_successful_changes(ws)

    async def primary_fix(_idx, _role, _failed, _review):
        (wt / "auth.py").write_text("def check(tok):\n    return bool(tok)\n")
        git(wt, "add", "auth.py")
        git(wt, "commit", "-m", "fix auth")
        return {"provider_type": "ollama", "model_id": "gemma3:1b", "tokens_used": 42}

    async def distinct_review(_diff, author_provider, _author_model):
        assert author_provider == "ollama"
        return ReviewReport(
            reviewer_provider="groq",
            reviewer_model="review-model",
            approved=True,
            summary="Clean fix verified.",
            findings=[
                ReviewFinding(
                    severity="info",
                    file="auth.py",
                    line_range="1-2",
                    explanation="Handles empty token.",
                    evidence="return bool(tok)",
                    review_model="review-model",
                    verification_result="confirmed",
                )
            ],
        )

    ver_cmd = VerificationCommand(
        check_type="unit_tests",
        command=f"{sys.executable} -c 'import auth; assert auth.check(\"abc\")'",
    )
    # Stage 0.2: explicitly approve verification command before execution.
    import hashlib
    import json
    import shlex

    from app.security.redaction import SecretRedactor
    from app.workspaces.verification_approval import (
        VerificationApprovalService,
        VerificationCommandBinding,
    )

    cfg_sha = hashlib.sha256(
        json.dumps([ver_cmd.model_dump(mode="json")], sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    binding = VerificationCommandBinding.create(
        canonical_repo_root=str(wt.resolve()),
        config_sources=("explicit",),
        config_sha256=cfg_sha,
        executable_path=str(Path(sys.executable).resolve()),
        argv=shlex.split(ver_cmd.command or ""),
        canonical_working_dir=str(wt.resolve()),
        scopes=("unit_tests",),
        redactor=SecretRedactor(),
    )
    from types import SimpleNamespace
    from unittest.mock import patch

    from app.workspaces import verification_approval as va_module
    from app.workspaces.verification_approval import prompt_verification_approval

    app_svc = VerificationApprovalService(db)
    pending = app_svc.request_approval(binding, task_id=task.id, requested_by="test")
    fake_tty = SimpleNamespace(
        stdin=SimpleNamespace(isatty=lambda: True, readline=lambda: "y\n"),
        stdout=SimpleNamespace(
            isatty=lambda: True, write=lambda _s: len(_s), flush=lambda: None
        ),
    )
    with patch.object(va_module, "sys", fake_tty):
        confirmation = prompt_verification_approval(pending)
    assert confirmation is not None
    app_svc.grant_approval(
        pending.id, approved_by="reviewer", confirmation=confirmation, actor_type="human_cli"
    )

    pipeline = VerificationPipeline(db, reviewer=IndependentReviewer(db, review_fn=distinct_review))
    res = await pipeline.verify_and_correct(
        project=project,
        task=task,
        workspace=ws,
        author_provider="ollama",
        author_model="gemma3:1b",
        verification_commands=[ver_cmd],
        worker_fix_fn=primary_fix,
    )
    assert res.passed is True
    assert res.escalated_to_senior is False
    assert len(res.attempts) == 2
    assert res.proposal_status == ProposalStatus.READY_FOR_REVIEW.value
    assert db.query(Artifact).filter(Artifact.artifact_type == "review_report").count() == 1
    assert db.query(Artifact).filter(Artifact.artifact_type == "correction_attempt").count() == 2
    db.close()
    eng.dispose()


@pytest.mark.asyncio
async def test_verification_pipeline_exhaustion_escalates_and_docs_skip_review(tmp_path: Path):
    repo = tmp_path / "repo"
    init_repo(repo)
    eng, db = make_db(tmp_path / "m9_esc.db")
    project = Project(name="M9Esc", root_path=str(repo), default_branch="main")
    db.add(project)
    db.commit()
    task = Task(project_id=project.id, name="Broken", description="B", role_required="implementer")
    db.add(task)
    db.commit()

    ws_svc = WorkspaceService(db)
    ws = ws_svc.create_or_resume(project, task)

    async def noop_fix(_idx, role, _failed, _review):
        return {
            "provider_type": "groq" if role == "alt_worker" else "ollama",
            "model_id": "m",
        }

    fail_cmd = VerificationCommand(
        check_type="unit_tests",
        command=f"{sys.executable} -c 'import sys; sys.exit(1)'",
    )
    import hashlib
    import json
    import shlex

    from app.security.redaction import SecretRedactor
    from app.workspaces.verification_approval import (
        VerificationApprovalService,
        VerificationCommandBinding,
    )

    cfg_sha = hashlib.sha256(
        json.dumps(
            [fail_cmd.model_dump(mode="json")], sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    wt_esc = Path(ws.worktree_path).resolve()
    binding = VerificationCommandBinding.create(
        canonical_repo_root=str(wt_esc),
        config_sources=("explicit",),
        config_sha256=cfg_sha,
        executable_path=str(Path(sys.executable).resolve()),
        argv=shlex.split(fail_cmd.command or ""),
        canonical_working_dir=str(wt_esc),
        scopes=("unit_tests",),
        redactor=SecretRedactor(),
    )
    from types import SimpleNamespace
    from unittest.mock import patch

    from app.workspaces import verification_approval as va_module
    from app.workspaces.verification_approval import prompt_verification_approval

    app_svc = VerificationApprovalService(db)
    pending = app_svc.request_approval(binding, task_id=task.id, requested_by="test")
    fake_tty = SimpleNamespace(
        stdin=SimpleNamespace(isatty=lambda: True, readline=lambda: "y\n"),
        stdout=SimpleNamespace(
            isatty=lambda: True, write=lambda _s: len(_s), flush=lambda: None
        ),
    )
    with patch.object(va_module, "sys", fake_tty):
        confirmation = prompt_verification_approval(pending)
    assert confirmation is not None
    app_svc.grant_approval(
        pending.id, approved_by="reviewer", confirmation=confirmation, actor_type="human_cli"
    )

    pipeline = VerificationPipeline(db, max_worker_corrections=2, max_alt_workers=1)
    res = await pipeline.verify_and_correct(
        project=project,
        task=task,
        workspace=ws,
        author_provider="ollama",
        author_model="gemma3:1b",
        verification_commands=[fail_cmd],
        worker_fix_fn=noop_fix,
        alt_worker_fix_fn=noop_fix,
    )
    assert res.passed is False
    assert res.escalated_to_senior is True
    assert len(res.attempts) == 4  # initial + 2 primary + 1 alt worker
    assert res.proposal_status == ProposalStatus.CHECKS_FAILED.value

    # Docs-only low-risk change skips multi-model review cleanly
    reviewer = IndependentReviewer(db)
    doc_review = await reviewer.review(
        project=project,
        task=task,
        diff_text="+ docs",
        changed_files=["README.md"],
        author_provider="ollama",
        author_model="gemma3:1b",
        task_type="documentation",
        risk_level="low",
    )
    assert doc_review.approved is True
    assert doc_review.skipped_reason == "docs_only_low_risk"
    db.close()
    eng.dispose()
