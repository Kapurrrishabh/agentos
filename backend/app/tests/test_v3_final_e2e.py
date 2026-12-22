"""Part 19 final V3 end-to-end acceptance test: free-only routing, LadybugDB, Markdown, MCP, M5."""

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
    Base,
    IntegrationProposal,
    MemoryOutbox,
    Project,
    ProposalStatus,
    Task,
    WorkerRun,
)
from app.database.models import Session as SessionRow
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
from app.memory.coordinator import MemoryCoordinator, MemoryUpdateProposalInput
from app.memory.graph_store import ProjectGraphStore
from app.memory.indexer import ProjectIndexer
from app.memory.markdown_store import MarkdownMemoryStore
from app.memory.projector import Projector
from app.memory.session_bootstrap import SessionBootstrapEngine
from app.routing.coding_agent_router import CodingAgentRouter
from app.services.planner_service import PlannerService
from app.services.workspace_service import WorkspaceService
from app.verification.pipeline import VerificationPipeline
from app.verification.reviewer import IndependentReviewer
from app.verification.schemas import ReviewReport
from app.workspaces.integration import MainBranchProtectionError
from app.workspaces.ownership import FileOwnershipManager, OwnershipScope
from app.workspaces.proposals import IntegrationProposalService
from app.workspaces.verification import VerificationCommand


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def make_db(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


@pytest.mark.asyncio
async def test_v3_part19_full_free_only_graph_memory_e2e(tmp_path: Path):
    repo = tmp_path / "v3_auth_repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "agentos@example.test")
    git(repo, "config", "user.name", "AgentOS")
    (repo / "README.md").write_text("# V3 Auth Demo\n")
    (repo / "app_core.py").write_text("def base_ok():\n    return True\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "initial")
    base_commit = git(repo, "rev-parse", "main")

    db_path = tmp_path / "v3_e2e.db"
    eng, db = make_db(db_path)

    project = Project(name="V3Auth", root_path=str(repo), default_branch="main")
    db.add(project)
    db.commit()

    # 1. Native rules + Markdown memory + LadybugDB AST index (ignore runtime .agentos dir)
    (repo / ".gitignore").write_text(".agentos/\n__pycache__/\n*.pyc\n")
    md = MarkdownMemoryStore(repo)
    md.initialize(write_native_rules=True)
    assert (repo / "AGENTS.md").is_file()
    git(repo, "add", ".gitignore", "AGENTS.md", "GEMINI.md", ".github/copilot-instructions.md")
    git(repo, "commit", "-m", "add agentos native rule files")
    base_commit = git(repo, "rev-parse", "main")
    graph = ProjectGraphStore(repo)
    idx_res = ProjectIndexer(db, graph).index_project(project)
    assert idx_res["indexed_files"] >= 2

    # 2. Plan DAG & L1 senior agent selection
    senior_provider = db_get_or_create_provider(
        db, provider_type="mock-senior", display_name="Senior"
    )
    senior_agent = Agent(logical_role="implementer", display_name="Senior")
    db.add(senior_agent)
    db.commit()
    plan = PlannerService(db).create_plan(
        "Build a small authentication module with token validation, login UI, "
        "tests and documentation"
    )
    tasks = PlannerService(db).persist(project, plan)
    root_task = tasks[0]
    root_task_id = root_task.id
    assert (
        CodingAgentRouter(db).route(root_task).selected.provider_type
        == senior_provider.provider_type
    )
    senior_session = SessionRow(
        agent_id=senior_agent.id,
        provider_id=senior_provider.id,
        project_id=project.id,
        task_id=root_task.id,
        status="running",
    )
    db.add(senior_session)
    db.commit()

    # 3. Session bootstrap injects rules, graph, and acceptance criteria
    root_task.acceptance_criteria = ["Token validation rejects empty input"]
    db.add(root_task)
    db.commit()
    bundle = SessionBootstrapEngine(db).build_bundle(
        project_id=project.id,
        task_id=root_task.id,
        provider_id="ollama",
        graph_store=graph,
        relevant_file_paths=["app_core.py"],
    )
    assert "Token validation rejects empty input" in bundle.acceptance_criteria
    assert bundle.security_constraints

    # 4. FREE_ONLY pool selects free local model and strictly blocks paid model
    free_local = ModelProfileInfo(
        provider_type="ollama",
        model_id="gemma3:1b",
        display_name="gemma3:1b",
        context_limit=32768,
        max_output=1024,
        capabilities=ModelCapabilities(
            structured_output=True,
            streaming=True,
            code_generation=True,
            supported_profiles=(TaskProfile.TEST_GENERATION, TaskProfile.SMALL_WORKER),
        ),
        execution_location="local",
        cost_classification=CostClassification.FREE_LOCAL,
        privacy_tier="local",
        size_bytes=815_319_791,
    )
    paid_cloud = ModelProfileInfo(
        provider_type="openrouter",
        model_id="expensive/model",
        display_name="expensive",
        context_limit=128000,
        max_output=4096,
        capabilities=free_local.capabilities,
        execution_location="hosted",
        cost_classification=CostClassification.PAID,
        privacy_tier="hosted",
    )
    registry = InferenceModelRegistry(db)
    registry.upsert_model(free_local)
    registry.upsert_model(paid_cloud)
    worker = MockInferenceProvider("ollama", models=[free_local], response_text="test ok")
    pool = InferenceWorkerPool(
        db,
        adapters={"ollama": worker},
        registry=registry,
        config=InferenceConfig(
            default_mode=RoutingMode.FREE_ONLY,
            paid_api_usage=PaidApiUsageConfig(free_only=True, enabled=False),
        ),
    )

    # 5. Isolated worktree + ownership + MCP delegation + MCP memory proposal
    ws_svc = WorkspaceService(db)
    ws = ws_svc.create_or_resume(project, root_task)
    wt = Path(ws.worktree_path)
    FileOwnershipManager(db).claim(
        project_id=project.id,
        scope=OwnershipScope(
            task_id=root_task.id,
            workspace_id=ws.id,
            write_paths=["auth.py", "login.html", "test_auth.py", "docs/auth.md"],
        ),
    )
    from datetime import UTC, datetime, timedelta

    from app.database.models import ProviderCredential
    from app.mcp.auth import ALL_MCP_SCOPES, MCPClientContext

    _exp = datetime.now(UTC) + timedelta(hours=1)
    _ref = "keychain://mcp_client/v3-e2e-senior"
    db.add(
        ProviderCredential(
            provider_type="mcp_client",
            category="mcp",
            credential_name=f"v3-e2e-senior:{project.id}",
            credential_ref=_ref,
            auth_method="capability_token",
            connection_status="CONNECTED",
            expires_at=_exp,
            metadata_json={
                "client_id": "v3-e2e-senior",
                "project_id": project.id,
                "scopes": sorted(ALL_MCP_SCOPES),
                "token_sha256": "a" * 64,
                "expires_at": _exp.isoformat(),
                "revoked": False,
            },
        )
    )
    db.commit()
    mcp = AgentOSMCPServer(
        db,
        worker_pool=pool,
        auth_context=MCPClientContext(
            client_id="v3-e2e-senior",
            project_id=project.id,
            scopes=ALL_MCP_SCOPES,
            credential_ref=_ref,
            expires_at=_exp,
        ),
    )
    del_res = await mcp.call_tool(
        "agentos.delegate_subtask",
        {
            "parent_task_id": root_task.id,
            "title": "Draft auth tests",
            "description": "Write unit tests for token validation",
            "task_type": "test_generation",
            "caller_session_id": senior_session.id,
            "routing_mode": "free_only",
        },
    )
    assert del_res["isError"] is False
    assert del_res["structuredContent"]["provider_type"] == "ollama"

    # Memory proposal merged through central coordinator and projected to LadybugDB via outbox
    coord = MemoryCoordinator(db)
    _, base_hash = md.read_with_hash(".agentos/memory/DECISIONS.md")
    mem_prop = coord.submit_proposal(
        MemoryUpdateProposalInput(
            project_id=project.id,
            task_id=root_task.id,
            worker_run_id="e2e-1",
            target_file=".agentos/memory/DECISIONS.md",
            expected_hash=base_hash,
            proposed_content="## Auth Tokens\nUse SHA-256 token helper with empty-input guard.",
            evidence="auth.py",
        )
    )
    coord.merge_proposal(mem_prop.id)
    graph.close()
    assert Projector(db, project).run().processed >= 1
    graph = ProjectGraphStore(repo, project_id=project.id)

    # 6. Write code, UI, tests, docs in isolated worktree (main stays clean!)
    (wt / "auth.py").write_text("def validate_token(tok):\n    return bool(tok and tok.strip())\n")
    (wt / "login.html").write_text("<form><input name='user'/><input type='password'/></form>\n")
    (wt / "test_auth.py").write_text(
        "from auth import validate_token\n"
        "assert validate_token('tok123')\n"
        "assert not validate_token('')\n"
    )
    (wt / "docs").mkdir(exist_ok=True)
    (wt / "docs" / "auth.md").write_text("# Auth Docs\n")
    ws_svc.checkpoint_successful_changes(ws)
    assert git(repo, "rev-parse", "main") == base_commit

    # 7. Real tests + independent distinct-model review + M5 proposal + explicit protected merge
    async def review_ok(_diff, author_provider, _m):
        assert author_provider != "groq"
        return ReviewReport(
            reviewer_provider="groq",
            reviewer_model="reviewer",
            approved=True,
            summary="Verified auth module, login UI, tests, and docs.",
        )

    ver_cmd = VerificationCommand(check_type="unit_tests", command=f"{sys.executable} test_auth.py")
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

    pipeline = VerificationPipeline(db, reviewer=IndependentReviewer(db, review_fn=review_ok))
    ver = await pipeline.verify_and_correct(
        project=project,
        task=root_task,
        workspace=ws,
        author_provider="ollama",
        author_model="gemma3:1b",
        verification_commands=[ver_cmd],
    )
    assert ver.passed is True
    proposals = IntegrationProposalService(db)
    approved = proposals.approve(ver.proposal_id, actor="owner")
    with pytest.raises(MainBranchProtectionError):
        proposals.apply(approved.id, actor="owner", allow_protected=False)
    merged = proposals.apply(approved.id, actor="owner", allow_protected=True)
    assert merged.status == ProposalStatus.MERGED.value
    assert (repo / "auth.py").is_file()
    assert (repo / "login.html").is_file()

    # 8. Persist across close & reopen of BOTH SQLite and LadybugDB
    project_id = project.id
    graph_nodes_before = graph.stats()["nodes"]
    graph.close()
    db.close()
    eng.dispose()

    re_eng, re_db = make_db(db_path)
    re_graph = ProjectGraphStore(repo, project_id=project_id)
    assert re_graph.stats()["nodes"] == graph_nodes_before
    assert re_db.query(WorkerRun).filter(WorkerRun.provider_type == "ollama").count() == 1
    assert (
        re_db.query(MemoryOutbox).filter(MemoryOutbox.projection_state == "completed").count() == 1
    )
    assert (
        re_db.query(IntegrationProposal).filter(IntegrationProposal.status == "MERGED").count() == 1
    )
    assert re_db.get(Task, root_task_id) is not None
    re_graph.close()
    re_db.close()
    re_eng.dispose()
