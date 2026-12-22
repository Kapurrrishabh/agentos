"""Final Part J end-to-end acceptance test spanning Milestones 0–10 on a disposable Git repo."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.provider_registry import db_get_or_create_provider
from app.database.models import (
    Agent,
    Approval,
    Artifact,
    Base,
    IntegrationCheck,
    IntegrationProposal,
    Message,
    Project,
    ProposalStatus,
    RoutingDecision,
    Task,
    WorkerRun,
)
from app.database.models import Session as SessionRow
from app.delegation.service import DelegationService
from app.inference.config import InferenceConfig, PaidApiUsageConfig
from app.inference.mock_provider import MockInferenceProvider
from app.inference.registry import InferenceModelRegistry
from app.inference.schemas.capability import (
    CostClassification,
    ModelCapabilities,
    RoutingMode,
    TaskProfile,
)
from app.inference.schemas.model import ModelProfileInfo
from app.inference.worker_pool import InferenceWorkerPool
from app.mcp.server import AgentOSMCPServer
from app.routing.coding_agent_router import CodingAgentRouter
from app.services.planner_service import PlannerService
from app.services.workspace_service import WorkspaceService
from app.verification.pipeline import VerificationPipeline
from app.verification.reviewer import IndependentReviewer
from app.verification.schemas import ReviewReport
from app.workspaces.integration import MainBranchProtectionError
from app.workspaces.locks import WorkspaceLockManager
from app.workspaces.ownership import FileOwnershipManager, OwnershipScope
from app.workspaces.proposals import IntegrationProposalService
from app.workspaces.verification import VerificationCommand


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def make_db(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


@pytest.mark.asyncio
async def test_final_end_to_end_multi_tier_engineering_workflow(tmp_path: Path):
    # 1. Disposable Git repository with initial baseline
    repo = tmp_path / "auth_repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "agentos@example.test")
    git(repo, "config", "user.name", "AgentOS")
    (repo / "README.md").write_text("# Auth Demo\n")
    git(repo, "add", "README.md")
    git(repo, "commit", "-m", "initial baseline")
    base_commit = git(repo, "rev-parse", "main")

    db_path = tmp_path / "e2e.db"
    eng, db = make_db(db_path)

    project = Project(
        name="AuthDemo",
        root_path=str(repo),
        default_branch="main",
        project_summary="Authentication module demo",
    )
    db.add(project)
    db.commit()

    # Register coding agent (L1) and economical inference worker (L2) separately
    senior_provider = db_get_or_create_provider(
        db, provider_type="mock-senior", display_name="Mock Senior Coding Agent"
    )
    senior_agent = Agent(logical_role="implementer", display_name="Senior Engineer")
    db.add(senior_agent)
    db.commit()

    # 2. Plan validated DAG
    plan = PlannerService(db).create_plan(
        "Build a small authentication module with login validation, token utilities, "
        "unit tests and documentation"
    )
    tasks = PlannerService(db).persist(project, plan)
    assert len(tasks) >= 2
    root_task = tasks[0]

    # 3. CodingAgentRouter selects L1 senior agent (excludes inference-only providers)
    worker_info = ModelProfileInfo(
        provider_type="ollama",
        model_id="gemma3:1b",
        display_name="gemma3:1b",
        context_limit=32768,
        max_output=1024,
        capabilities=ModelCapabilities(
            tool_calling=False,
            structured_output=True,
            streaming=True,
            code_generation=True,
            supported_profiles=(
                TaskProfile.SMALL_WORKER,
                TaskProfile.TEST_GENERATION,
                TaskProfile.DOCUMENTATION,
            ),
        ),
        execution_location="local",
        cost_classification=CostClassification.FREE_LOCAL,
        privacy_tier="local",
        size_bytes=815_319_791,
    )
    registry = InferenceModelRegistry(db)
    registry.upsert_model(worker_info)
    ca_plan = CodingAgentRouter(db).route(root_task)
    assert ca_plan.selected is not None
    assert ca_plan.selected.provider_type == senior_provider.provider_type

    senior_session = SessionRow(
        agent_id=senior_agent.id,
        provider_id=senior_provider.id,
        project_id=project.id,
        task_id=root_task.id,
        status="running",
    )
    db.add(senior_session)
    db.commit()

    # 4. Isolated worktree, file ownership, and atomic workspace lock
    ws_svc = WorkspaceService(db)
    ws = ws_svc.create_or_resume(project, root_task)
    wt = Path(ws.worktree_path)
    ownership = FileOwnershipManager(db)
    ownership.claim(
        project_id=project.id,
        scope=OwnershipScope(
            task_id=root_task.id,
            workspace_id=ws.id,
            write_paths=["auth.py", "test_auth.py", "docs/auth.md"],
        ),
    )
    lock_mgr = WorkspaceLockManager(db)
    lock = lock_mgr.acquire(
        project_id=project.id,
        workspace_id=ws.id,
        task_id=root_task.id,
        resource_path="auth.py",
        lock_type="write",
    )

    # 5. Senior agent delegates bounded subtask via MCP server to L2 worker pool (paid disabled!)
    mock_worker = MockInferenceProvider(
        provider_type="ollama",
        models=[worker_info],
        response_text="def test_login():\n    assert validate_login('user', 'secret')\n",
    )
    pool = InferenceWorkerPool(
        db,
        adapters={"ollama": mock_worker},
        registry=registry,
        config=InferenceConfig(
            default_mode=RoutingMode.BALANCED,
            paid_api_usage=PaidApiUsageConfig(enabled=False),
        ),
    )
    from datetime import UTC, datetime, timedelta

    from app.database.models import ProviderCredential
    from app.mcp.auth import ALL_MCP_SCOPES, MCPClientContext

    _exp = datetime.now(UTC) + timedelta(hours=1)
    _ref = "keychain://mcp_client/e2e-senior"
    db.add(
        ProviderCredential(
            provider_type="mcp_client",
            category="mcp",
            credential_name=f"e2e-senior:{project.id}",
            credential_ref=_ref,
            auth_method="capability_token",
            connection_status="CONNECTED",
            expires_at=_exp,
            metadata_json={
                "client_id": "e2e-senior",
                "project_id": project.id,
                "scopes": sorted(ALL_MCP_SCOPES),
                "token_sha256": "a" * 64,
                "expires_at": _exp.isoformat(),
                "revoked": False,
            },
        )
    )
    db.commit()
    mcp_server = AgentOSMCPServer(
        db,
        worker_pool=pool,
        auth_context=MCPClientContext(
            client_id="e2e-senior",
            project_id=project.id,
            scopes=ALL_MCP_SCOPES,
            credential_ref=_ref,
            expires_at=_exp,
        ),
    )
    del_res = await mcp_server.call_tool(
        "agentos.delegate_subtask",
        {
            "parent_task_id": root_task.id,
            "title": "Generate auth unit tests",
            "description": "Write unit tests for validate_login and issue_token",
            "task_type": "test_generation",
            "caller_session_id": senior_session.id,
        },
    )
    assert del_res["isError"] is False
    child_id = del_res["structuredContent"]["task_id"]
    can_close, open_children = DelegationService(db).can_complete_parent(root_task.id)
    assert can_close is True and open_children == []

    # 6. Apply changes in isolated worktree (main stays untouched!)
    (wt / "auth.py").write_text(
        "import hashlib\n"
        "def validate_login(username, password):\n"
        "    return bool(username) and len(password) >= 6\n"
        "def issue_token(username):\n"
        "    return hashlib.sha256(username.encode()).hexdigest()[:16]\n"
    )
    (wt / "test_auth.py").write_text(
        "from auth import issue_token, validate_login\n"
        "assert validate_login('alice', 'secret123')\n"
        "assert not validate_login('alice', '123')\n"
        "assert len(issue_token('alice')) == 16\n"
    )
    (wt / "docs").mkdir(exist_ok=True)
    (wt / "docs" / "auth.md").write_text(
        "# Authentication\nUse `validate_login` and `issue_token`.\n"
    )
    ws_svc.checkpoint_successful_changes(ws)
    lock_mgr.release(lock.id, task_id=root_task.id)
    assert git(repo, "rev-parse", "main") == base_commit

    # 7. Real verification pipeline + distinct-model independent review
    async def independent_review(_diff, author_provider, _author_model):
        assert author_provider != "groq"
        return ReviewReport(
            reviewer_provider="groq",
            reviewer_model="review-model",
            approved=True,
            summary="Auth module, tests, and docs verified.",
        )

    ver_cmd = VerificationCommand(
        check_type="unit_tests",
        command=f"{sys.executable} test_auth.py",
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
    pending = app_svc.request_approval(binding, task_id=root_task.id, requested_by="test")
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
        pending.id, approved_by="owner", confirmation=confirmation, actor_type="human_cli"
    )

    pipeline = VerificationPipeline(
        db, reviewer=IndependentReviewer(db, review_fn=independent_review)
    )
    ver_res = await pipeline.verify_and_correct(
        project=project,
        task=root_task,
        workspace=ws,
        author_provider="ollama",
        author_model="gemma3:1b",
        verification_commands=[ver_cmd],
    )
    assert ver_res.passed is True
    assert ver_res.proposal_id is not None
    assert ver_res.proposal_status == ProposalStatus.READY_FOR_REVIEW.value

    # 8. Main stays protected until explicit approval AND explicit protected apply
    proposals = IntegrationProposalService(db)
    approved = proposals.approve(ver_res.proposal_id, actor="owner", note="Verified E2E")
    with pytest.raises(MainBranchProtectionError):
        proposals.apply(approved.id, actor="owner", allow_protected=False)
    assert git(repo, "rev-parse", "main") == base_commit

    merged = proposals.apply(approved.id, actor="owner", allow_protected=True)
    assert merged.status == ProposalStatus.MERGED.value
    assert (repo / "auth.py").is_file()
    assert (repo / "test_auth.py").is_file()
    assert (repo / "docs" / "auth.md").is_file()

    # 9. Verify full persistence across SQLite close & reopen
    root_task_id = root_task.id
    db.close()
    eng.dispose()
    re_eng, re_db = make_db(db_path)
    assert re_db.get(Task, child_id).parent_task_id == root_task_id
    assert re_db.query(WorkerRun).filter(WorkerRun.execution_status == "completed").count() == 1
    assert re_db.query(RoutingDecision).count() >= 2
    assert re_db.query(Message).filter(Message.message_type == "artifact_ready").count() == 1
    assert (
        re_db.query(IntegrationProposal).filter(IntegrationProposal.status == "MERGED").count() == 1
    )
    assert re_db.query(IntegrationCheck).filter(IntegrationCheck.exit_code == 0).count() == 1
    assert re_db.query(Approval).filter(Approval.approval_status == "approved").count() == 1
    assert re_db.query(Artifact).filter(Artifact.artifact_type == "review_report").count() == 1
    re_db.close()
    re_eng.dispose()
