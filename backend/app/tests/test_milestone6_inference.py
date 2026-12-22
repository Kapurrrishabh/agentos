"""Comprehensive offline unit & integration tests for Milestone 6 inference ecosystem."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from typer.testing import CliRunner

import app.inference.worker_pool as worker_pool_module
from alembic import command
from app import cli
from app.database.models import (
    Base,
    ModelUsageSnapshot,
    Project,
    RateLimitEvent,
    RoutingDecision,
    Task,
    WorkerRun,
    Workspace,
)
from app.inference.base import InferenceError
from app.inference.budget_manager import BudgetManager
from app.inference.config import InferenceConfig, OllamaConfig, PaidApiUsageConfig
from app.inference.context_manager import ContextManager
from app.inference.discovery import discover_inference_ecosystem
from app.inference.mock_provider import MockInferenceProvider
from app.inference.providers.gemini.adapter import GeminiInferenceProvider
from app.inference.providers.groq.adapter import GroqInferenceProvider
from app.inference.providers.groq.mapper import parse_groq_rate_limit_headers
from app.inference.providers.ollama.adapter import OllamaInferenceProvider
from app.inference.queue import InferenceQueue
from app.inference.rate_limiter import RateLimiter
from app.inference.registry import InferenceModelRegistry
from app.inference.router import InferenceRouter
from app.inference.schemas.capability import (
    BillingStatus,
    BudgetPolicy,
    CostClassification,
    ModelCapabilities,
    PrivacyPolicy,
    RoutingMode,
    TaskProfile,
)
from app.inference.schemas.model import ModelProfileInfo
from app.inference.schemas.request import (
    ChatMessage,
    InferenceRequest,
    RoutingRequirement,
    ToolCallProposal,
    ToolDefinition,
)
from app.inference.schemas.response import InferenceErrorInfo
from app.inference.tools import InferenceToolExecutor
from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError
from app.models.provider import QuotaConfidence
from app.workspaces.ownership import FileOwnershipManager, OwnershipScope


def make_db(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


def _model_info(
    provider_type: str,
    model_id: str,
    *,
    location: str = "hosted",
    cost: CostClassification = CostClassification.UNKNOWN,
    tool_calling: bool | None = None,
    structured_output: bool | None = True,
    context_limit: int = 8192,
    size_bytes: int | None = None,
    quality_score: float | None = None,
) -> ModelProfileInfo:
    return ModelProfileInfo(
        provider_type=provider_type,
        model_id=model_id,
        display_name=model_id,
        context_limit=context_limit,
        max_output=2048,
        size_bytes=size_bytes or (500_000_000 if location == "local" else None),
        capabilities=ModelCapabilities(
            tool_calling=tool_calling,
            structured_output=structured_output,
            streaming=True,
            code_generation=True,
            supported_profiles=(
                TaskProfile.SMALL_WORKER,
                TaskProfile.CODE_GENERATION,
                TaskProfile.TEST_GENERATION,
            ),
        ),
        execution_location=location,  # type: ignore[arg-type]
        cost_classification=cost,
        privacy_tier=location,  # type: ignore[arg-type]
        quality_score=quality_score,
        billing=BillingStatus(
            api_access_configured=True,
            model_available=True,
            free_tier_eligibility_known=(cost == CostClassification.FREE_LOCAL),
            paid_usage_authorized=False,
        ),
        verified_at=datetime.now(UTC),
    )


@pytest.mark.asyncio
async def test_ollama_adapter_discovery_capabilities_streaming_and_tool_guard():
    sent_chat_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.40.19"})
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "gemma3:1b",
                            "size": 815_319_791,
                            "details": {"parameter_size": "1B", "quantization_level": "Q4_K_M"},
                            "capabilities": ["completion"],
                        }
                    ]
                },
            )
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                json={
                    "capabilities": ["completion"],
                    "model_info": {"gemma3.context_length": 32768},
                },
            )
        if request.url.path == "/api/chat":
            body = json.loads(request.content.decode())
            sent_chat_bodies.append(body)
            if body.get("stream"):
                lines = [
                    json.dumps({"message": {"content": '{"ok": '}, "done": False}),
                    json.dumps(
                        {
                            "message": {"content": "true}"},
                            "done": True,
                            "done_reason": "stop",
                            "prompt_eval_count": 10,
                            "eval_count": 5,
                        }
                    ),
                ]
                return httpx.Response(200, text="\n".join(lines) + "\n")
            return httpx.Response(
                200,
                json={
                    "message": {"content": '{"status": "ok"}'},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 12,
                    "eval_count": 6,
                },
            )
        return httpx.Response(404)

    async def _plenty() -> float:
        return 4096.0

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://127.0.0.1:11434"
    ) as client:
        adapter = OllamaInferenceProvider(
            config=OllamaConfig(max_prompt_chars=2000), client=client, memory_probe=_plenty
        )
        health = await adapter.health_check()
        assert health.status == "HEALTHY"
        models = await adapter.discover_models()
        assert len(models) == 1
        assert models[0].capabilities.tool_calling is False
        assert models[0].context_limit == 32768

        # Unverified/unsupported tool schema is omitted from provider request.
        await adapter.generate(
            InferenceRequest(
                model_id="gemma3:1b",
                messages=[ChatMessage(role="user", content="hi")],
                tools=[ToolDefinition(name="read_file", description="read")],
            )
        )
        assert "tools" not in sent_chat_bodies[-1]

        # Structured output works
        resp = await adapter.generate(
            InferenceRequest(
                model_id="gemma3:1b",
                messages=[ChatMessage(role="user", content="json")],
                response_format="json",
            )
        )
        assert resp.structured_output == {"status": "ok"}
        assert resp.usage.total_tokens == 18
        assert resp.usage.confidence == QuotaConfidence.OBSERVED

        # Streaming works
        chunks = [
            chunk
            async for chunk in adapter.stream(
                InferenceRequest(
                    model_id="gemma3:1b",
                    messages=[ChatMessage(role="user", content="stream")],
                    stream=True,
                )
            )
        ]
        assert "".join(c.delta for c in chunks) == '{"ok": true}'
        assert chunks[-1].usage is not None
        assert chunks[-1].usage.total_tokens == 15


@pytest.mark.asyncio
async def test_groq_adapter_headers_429_and_gemini_adapter_billing_truth():
    headers = {
        "x-ratelimit-limit-requests": "1000",
        "x-ratelimit-remaining-requests": "999",
        "x-ratelimit-limit-tokens": "6000",
        "x-ratelimit-remaining-tokens": "5900",
        "x-ratelimit-reset-requests": "1m24s",
        "x-ratelimit-reset-tokens": "7.5s",
    }
    snap = parse_groq_rate_limit_headers(headers)
    assert snap is not None
    assert snap.rpd_remaining == 999
    assert snap.tpm_limit == 6000

    class FakeRawResp:
        def __init__(self):
            self.headers = headers

        def parse(self):
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content='{"ok": true}', tool_calls=None),
                        finish_reason="stop",
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=8, completion_tokens=4, total_tokens=12),
            )

    class FakeGroqClient:
        def __init__(self):
            self.models = SimpleNamespace(list=self._list_models)
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(
                    with_raw_response=SimpleNamespace(create=self._create_raw)
                )
            )

        async def _list_models(self):
            return SimpleNamespace(data=[SimpleNamespace(id="llama-test", context_window=8192)])

        async def _create_raw(self, **_kwargs):
            return FakeRawResp()

    groq = GroqInferenceProvider(api_key="test-key", client=FakeGroqClient())
    groq_models = await groq.discover_models()
    assert groq_models[0].cost_classification == CostClassification.UNKNOWN
    assert groq_models[0].capabilities.tool_calling is None
    resp = await groq.generate(
        InferenceRequest(
            model_id="llama-test",
            messages=[ChatMessage(role="user", content="hello")],
            response_format="json",
        )
    )
    assert resp.structured_output == {"ok": True}
    assert resp.rate_limit is not None
    assert resp.usage.total_tokens == 12

    # Gemini adapter with mock client preserves truthful billing status
    class FakeGeminiModels:
        async def list(self):
            async def _gen():
                yield SimpleNamespace(
                    name="models/gemini-test",
                    display_name="Gemini Test",
                    input_token_limit=32768,
                    output_token_limit=4096,
                    supported_actions=["generateContent"],
                )

            return _gen()

        async def generate_content(self, **_kwargs):
            return SimpleNamespace(
                text="gemini hello",
                function_calls=[],
                usage_metadata=SimpleNamespace(
                    prompt_token_count=5, candidates_token_count=3, total_token_count=8
                ),
            )

    fake_gemini_client = SimpleNamespace(aio=SimpleNamespace(models=FakeGeminiModels()))
    gemini = GeminiInferenceProvider(api_key="test-key", client=fake_gemini_client)
    gem_models = await gemini.discover_models()
    assert gem_models[0].billing.free_tier_eligibility_known is False
    assert gem_models[0].billing.paid_usage_authorized is False
    assert gem_models[0].billing.remaining_quota_known is False
    g_resp = await gemini.generate(
        InferenceRequest(
            model_id="gemini-test",
            messages=[ChatMessage(role="user", content="hi")],
        )
    )
    assert g_resp.content == "gemini hello"
    assert g_resp.usage.total_tokens == 8


def test_router_modes_budget_memory_privacy_and_explanations(tmp_path: Path):
    eng, db = make_db(tmp_path / "router.db")
    cfg = InferenceConfig(
        default_mode=RoutingMode.BALANCED,
        ollama=OllamaConfig(max_model_bytes=2_000_000_000),
        paid_api_usage=PaidApiUsageConfig(enabled=False),
    )
    router = InferenceRouter(db, config=cfg)

    small_local = _model_info(
        "ollama",
        "gemma3:1b",
        location="local",
        cost=CostClassification.FREE_LOCAL,
        tool_calling=False,
        size_bytes=815_000_000,
    )
    large_local = _model_info(
        "ollama",
        "llama3:8b",
        location="local",
        cost=CostClassification.FREE_LOCAL,
        tool_calling=True,
        size_bytes=4_660_000_000,
    )
    hosted_tools = _model_info(
        "groq",
        "hosted-tools",
        location="hosted",
        cost=CostClassification.FREE_TIER_VERIFIED,
        tool_calling=True,
        quality_score=88.0,
    )
    paid_model = _model_info(
        "gemini",
        "paid-pro",
        location="hosted",
        cost=CostClassification.PAID,
        tool_calling=True,
        quality_score=96.0,
    )
    candidates = [small_local, large_local, hosted_tools, paid_model]

    # 1. Local privacy excludes hosted; memory guard excludes llama3:8b
    plan_local = router.route(
        RoutingRequirement(
            task_type="test_generation",
            privacy=PrivacyPolicy.LOCAL_ONLY,
            required_capabilities=["structured_output"],
        ),
        models=candidates,
    )
    assert plan_local.selected is not None
    assert plan_local.selected.model_id == "gemma3:1b"
    assert any(
        e["model"] == "llama3:8b" and "exceeds_local_memory_limit" in e["reason"]
        for e in plan_local.excluded
    )

    # 2. Requiring tool_calling skips gemma3:1b and picks hosted_tools (paid excluded!)
    plan_tools = router.route(
        RoutingRequirement(
            task_type="code_generation",
            required_capabilities=["tool_calling"],
            budget_policy=BudgetPolicy.FREE_ONLY,
        ),
        models=candidates,
    )
    assert plan_tools.selected is not None
    assert plan_tools.selected.model_id == "hosted-tools"
    assert any(e["model"] == "paid-pro" and "paid" in e["reason"] for e in plan_tools.excluded)

    # 3. Persisted routing decision explanation
    assert db.query(RoutingDecision).count() == 2

    # 4. Budget manager rejects paid model by default
    budget = BudgetManager(db, PaidApiUsageConfig(enabled=False))
    allowed, reason = budget.check_model_allowed(
        paid_model, budget_policy=BudgetPolicy.ALLOW_PAID, requested_tokens=500
    )
    assert allowed is False
    assert reason == "paid_api_usage_disabled"
    db.close()
    eng.dispose()


def test_context_budget_uses_conservative_utf8_estimate_and_denies_unknown_window(
    tmp_path: Path,
):
    manager = ContextManager()
    assert manager.estimate_tokens("é") == 3  # two UTF-8 bytes plus 10% rounded up

    eng, db = make_db(tmp_path / "context-window.db")
    router = InferenceRouter(db, config=InferenceConfig())
    unknown = _model_info(
        "ollama",
        "unknown-window",
        location="local",
        cost=CostClassification.FREE_LOCAL,
        context_limit=None,  # type: ignore[arg-type]
        size_bytes=500_000_000,
    )
    plan_unknown = router.route(
        RoutingRequirement(input_tokens_estimate=1, max_output_tokens=1), models=[unknown]
    )
    assert plan_unknown.selected is None
    assert any(item["reason"] == "CONTEXT_LIMIT_UNKNOWN" for item in plan_unknown.excluded)

    bounded = _model_info(
        "ollama",
        "bounded-window",
        location="local",
        cost=CostClassification.FREE_LOCAL,
        context_limit=1024,
        size_bytes=500_000_000,
    )
    at_boundary = router.route(
        RoutingRequirement(input_tokens_estimate=512, max_output_tokens=1), models=[bounded]
    )
    over_boundary = router.route(
        RoutingRequirement(input_tokens_estimate=513, max_output_tokens=1), models=[bounded]
    )
    assert at_boundary.selected is not None
    assert over_boundary.selected is None
    db.close()
    eng.dispose()


@pytest.mark.asyncio
async def test_worker_pool_rate_limit_cooldown_fallback_and_restart_recovery(tmp_path: Path):
    db_path = tmp_path / "pool.db"
    eng, db = make_db(db_path)
    registry = InferenceModelRegistry(db)
    m_primary = _model_info(
        "groq",
        "primary",
        location="hosted",
        cost=CostClassification.FREE_TIER_VERIFIED,
        tool_calling=True,
        quality_score=90.0,
    )
    m_fallback = _model_info(
        "ollama",
        "gemma3:1b",
        location="local",
        cost=CostClassification.FREE_LOCAL,
        tool_calling=True,
        size_bytes=815_000_000,
        quality_score=70.0,
    )
    registry.upsert_model(m_primary)
    registry.upsert_model(m_fallback)

    rate_limited_adapter = MockInferenceProvider(
        provider_type="groq",
        models=[m_primary],
        fail_with=InferenceErrorInfo(
            provider_type="groq",
            code="rate_limited",
            message="429 too many requests",
            status_code=429,
            retryable=True,
            rate_limited=True,
            retry_after_seconds=0.01,
        ),
    )
    fallback_adapter = MockInferenceProvider(
        provider_type="ollama",
        models=[m_fallback],
        response_text="fallback succeeded",
    )

    limiter = RateLimiter(db)
    pool = InferenceWorkerPool(
        db,
        adapters={"groq": rate_limited_adapter, "ollama": fallback_adapter},
        rate_limiter=limiter,
        registry=registry,
        config=InferenceConfig(default_mode=RoutingMode.BALANCED),
    )
    resp, _plan = await pool.execute_routed(
        requirement=RoutingRequirement(task_type="code_generation", complexity="high"),
        messages=[ChatMessage(role="user", content="write hello")],
        request_id="req-fallback-1",
    )
    assert resp.content == "fallback succeeded"
    assert resp.provider_type == "ollama"
    assert len(rate_limited_adapter.calls) == 3  # Typed transient 429: 3 attempts total.
    assert limiter.is_available("groq", "primary")[0] is False
    assert db.query(RateLimitEvent).count() == 1
    assert db.query(ModelUsageSnapshot).count() == 1
    assert db.query(WorkerRun).filter(WorkerRun.execution_status == "completed").count() == 1

    # Queue priority & cancellation
    q = InferenceQueue(max_size=5)
    q.enqueue(
        InferenceRequest(request_id="low", model_id="m", messages=[]),
        provider_type="ollama",
        priority=1,
    )
    q.enqueue(
        InferenceRequest(request_id="high", model_id="m", messages=[]),
        provider_type="ollama",
        priority=10,
    )
    assert q.pop_next().request.request_id == "high"
    assert q.cancel("low") is True
    assert q.pop_next() is None

    # No eligible model raises cleanly in PREMIUM_ESCALATION mode
    with pytest.raises(NoEligibleModelError) as exc:
        await pool.execute_routed(
            requirement=RoutingRequirement(
                mode=RoutingMode.PREMIUM_ESCALATION,
                required_capabilities=["nonexistent_cap"],
            ),
            messages=[ChatMessage(role="user", content="x")],
        )
    assert exc.value.route_plan is not None
    assert exc.value.route_plan.escalate_to_coding_agent is True

    # SQLite reopen preserves records
    db.close()
    eng.dispose()
    re_eng, re_db = make_db(db_path)
    assert re_db.query(WorkerRun).count() >= 2
    assert re_db.query(RoutingDecision).count() >= 2
    re_db.close()
    re_eng.dispose()


@pytest.mark.asyncio
async def test_worker_pool_releases_semaphore_before_retry_sleep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    eng, db = make_db(tmp_path / "retry-locks.db")
    model = _model_info(
        "groq", "retry-model", cost=CostClassification.FREE_TIER_VERIFIED
    )

    class FailOnceProvider(MockInferenceProvider):
        def __init__(self) -> None:
            super().__init__(provider_type="groq", models=[model], response_text="recovered")
            self.failed_once = False

        async def generate(self, request: InferenceRequest):
            if not self.failed_once:
                self.failed_once = True
                raise InferenceError(
                    InferenceErrorInfo(
                        provider_type="groq",
                        code="temporary_unavailable",
                        message="transient transport failure",
                        status_code=503,
                        retryable=True,
                    )
                )
            return await super().generate(request)

    adapter = FailOnceProvider()
    pool = InferenceWorkerPool(
        db,
        adapters={"groq": adapter},
        config=InferenceConfig(retries={"max_attempts": 2, "base_delay_seconds": 0.25}),
    )
    acquired_during_sleep = False

    async def inspect_available_capacity(_delay: float) -> None:
        nonlocal acquired_during_sleep
        provider_sem = pool._provider_semaphore("groq")
        await asyncio.wait_for(provider_sem.acquire(), timeout=0.1)
        acquired_during_sleep = True
        provider_sem.release()

    monkeypatch.setattr(worker_pool_module.asyncio, "sleep", inspect_available_capacity)
    response = await pool._execute_single(
        adapter=adapter,
        request=InferenceRequest(
            model_id="retry-model", messages=[ChatMessage(role="user", content="retry")]
        ),
        routing_mode="free_first",
    )
    assert response.content == "recovered"
    assert acquired_during_sleep is True
    assert pool._active_counts["groq"] == 0
    db.close()
    eng.dispose()


def test_context_manager_cache_invalidation_and_tool_executor_ownership(tmp_path: Path):
    eng, db = make_db(tmp_path / "ctx.db")
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "docs").mkdir(parents=True)
    target_file = repo / "src" / "main.py"
    target_file.write_text("def hello():\n    return 1\n")

    ctx = ContextManager()
    p1 = ctx.build_packet(
        task_description="Update hello",
        acceptance_criteria=["returns 2"],
        project_root=repo,
        relevant_file_paths=["src/main.py"],
    )
    assert p1.relevant_files[0]["cached"] == "false"
    p2 = ctx.build_packet(
        task_description="Update hello",
        acceptance_criteria=["returns 2"],
        project_root=repo,
        relevant_file_paths=["src/main.py"],
    )
    assert p2.relevant_files[0]["cached"] == "true"
    assert ctx.is_duplicate_request(p1.packet_hash) is False
    assert ctx.is_duplicate_request(p2.packet_hash) is True

    # File modification invalidates hash cache automatically
    target_file.write_text("def hello():\n    return 2\n")
    p3 = ctx.build_packet(
        task_description="Update hello",
        acceptance_criteria=["returns 2"],
        project_root=repo,
        relevant_file_paths=["src/main.py"],
    )
    assert p3.relevant_files[0]["cached"] == "false"

    # Tool executor denies arbitrary shell and out-of-scope file writes
    project = Project(name="ToolProj", root_path=str(repo))
    db.add(project)
    db.commit()
    task = Task(project_id=project.id, name="T", description="T", role_required="implementer")
    db.add(task)
    db.commit()
    ws = Workspace(
        project_id=project.id,
        task_id=task.id,
        branch_name="agentos/t",
        worktree_path=str(repo),
        status="active",
    )
    db.add(ws)
    db.commit()
    FileOwnershipManager(db).claim(
        project_id=project.id,
        scope=OwnershipScope(task_id=task.id, workspace_id=ws.id, write_paths=["docs/"]),
    )

    executor = InferenceToolExecutor(db)
    shell_res = executor.execute(
        ToolCallProposal(name="run_shell", arguments={"cmd": "rm -rf /"}),
        project_id=project.id,
        task_id=task.id,
        workspace_id=ws.id,
    )
    assert shell_res.status == "denied"

    unowned_write = executor.execute(
        ToolCallProposal(name="propose_patch", arguments={"path": "src/main.py", "patch": "x"}),
        project_id=project.id,
        task_id=task.id,
        workspace_id=ws.id,
    )
    assert unowned_write.status == "denied"

    owned_write = executor.execute(
        ToolCallProposal(
            name="submit_documentation", arguments={"path": "docs/guide.md", "content": "hi"}
        ),
        project_id=project.id,
        task_id=task.id,
        workspace_id=ws.id,
    )
    assert owned_write.status == "ok"
    db.close()
    eng.dispose()


@pytest.mark.asyncio
async def test_m6_cli_and_alembic_upgrade_downgrade(monkeypatch, tmp_path: Path):
    backend_dir = Path(__file__).resolve().parents[2]
    db_path = tmp_path / "alembic_m6.db"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")

    command.upgrade(cfg, "head")
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    tables_up = set(inspect(eng).get_table_names())
    for table in (
        "model_profiles",
        "worker_runs",
        "rate_limit_events",
        "routing_decisions",
        "model_usage_snapshots",
    ):
        assert table in tables_up

    command.downgrade(cfg, "d4e2f8a1b305")
    tables_down = set(inspect(eng).get_table_names())
    assert "model_profiles" not in tables_down
    command.upgrade(cfg, "head")

    SessionFactory = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(cli, "SessionLocal", SessionFactory)

    db = SessionFactory()
    registry = InferenceModelRegistry(db)
    await discover_inference_ecosystem(
        registry=registry,
        providers={"ollama": MockInferenceProvider("ollama")},
    )
    db.close()

    runner = CliRunner()
    for args in (
        ["models"],
        ["models", "status"],
        ["models", "inspect", "ollama-small"],
        ["routing", "status"],
        ["routing", "mode", "local_only"],
        ["routing", "simulate", "--task-type", "test_generation"],
        ["queue"],
        ["usage"],
        ["usage", "providers"],
        ["providers", "configure", "groq"],
        ["providers", "configure", "gemini"],
        ["providers", "configure", "ollama"],
    ):
        res = runner.invoke(cli.app, args)
        assert res.exit_code == 0, f"{args} failed: {res.output}"
    eng.dispose()


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.environ.get("AGENTOS_REAL_M6_OLLAMA_TEST") != "1",
    reason="Set AGENTOS_REAL_M6_OLLAMA_TEST=1 to run a real local Ollama gemma3:1b smoke test",
)
async def test_real_ollama_gemma3_1b_smoke(tmp_path: Path):
    """Opt-in tiny real inference test against already-installed local gemma3:1b (releases RAM)."""
    eng, db = make_db(tmp_path / "real_ollama.db")
    adapter = OllamaInferenceProvider(config=OllamaConfig(keep_alive=0, max_output_tokens=64))
    try:
        health = await adapter.health_check()
        assert health.status == "HEALTHY"
        models = await adapter.discover_models()
        names = {m.model_id for m in models}
        assert "gemma3:1b" in names

        registry = InferenceModelRegistry(db)
        registry.upsert_provider_health(health)
        for m in models:
            registry.upsert_model(m)

        pool = InferenceWorkerPool(db, adapters={"ollama": adapter}, registry=registry)
        resp, plan = await pool.execute_routed(
            requirement=RoutingRequirement(
                task_type="small_worker",
                complexity="low",
                privacy=PrivacyPolicy.LOCAL_ONLY,
                max_output_tokens=32,
            ),
            messages=[ChatMessage(role="user", content="Reply with exactly: AgentOS M6 OK")],
        )
        assert resp.content.strip()
        assert resp.usage.total_tokens is not None and resp.usage.total_tokens > 0
        assert plan.selected is not None and plan.selected.model_id == "gemma3:1b"
        await adapter.unload_model("gemma3:1b")
    finally:
        await adapter.close()
        db.close()
        eng.dispose()


@pytest.mark.asyncio
async def test_worker_pool_omits_tools_when_capability_is_unknown(tmp_path: Path) -> None:
    db_path = tmp_path / "tools-unknown.db"
    engine, db = make_db(db_path)
    model = _model_info(
        "mock",
        "unknown-tools",
        location="local",
        cost=CostClassification.FREE_LOCAL,
        tool_calling=None,
    )
    registry = InferenceModelRegistry(db)
    registry.upsert_model(model)
    adapter = MockInferenceProvider(provider_type="mock", models=[model], response_text="ok")
    pool = InferenceWorkerPool(
        db,
        adapters={"mock": adapter},
        registry=registry,
        config=InferenceConfig(default_mode=RoutingMode.FREE_ONLY),
    )
    try:
        await pool.execute_routed(
            requirement=RoutingRequirement(mode=RoutingMode.FREE_ONLY),
            messages=[ChatMessage(role="user", content="run")],
            tools=[ToolDefinition(name="danger", description="must be omitted")],
        )
        assert len(adapter.calls) == 1
        assert adapter.calls[0].tools == []
    finally:
        db.close()
        engine.dispose()
