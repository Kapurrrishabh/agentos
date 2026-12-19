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
    mcp = AgentOSMCPServer(db, worker_pool=pool)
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
    assert coord.process_outbox(project.id, graph_store=graph)["processed"] == 1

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

    pipeline = VerificationPipeline(db, reviewer=IndependentReviewer(db, review_fn=review_ok))
    ver = await pipeline.verify_and_correct(
        project=project,
        task=root_task,
        workspace=ws,
        author_provider="ollama",
        author_model="gemma3:1b",
        verification_commands=[
            VerificationCommand(check_type="unit_tests", command=f"{sys.executable} test_auth.py")
        ],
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
    graph_nodes_before = graph.stats()["nodes"]
    graph.close()
    db.close()
    eng.dispose()

    re_eng, re_db = make_db(db_path)
    re_graph = ProjectGraphStore(repo)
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
