"""Sub-Milestone 3A tests: Universal Tool Fabric, Policy Engine, Cache, and Paths A/B/C."""

from __future__ import annotations

import asyncio
from pathlib import Path

from pydantic import BaseModel, ConfigDict
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import AuditLog, Base
from app.inference.schemas.capability import CostClassification, ModelCapabilities
from app.inference.schemas.model import ModelProfileInfo
from app.inference.schemas.request import ToolCallProposal
from app.tools import (
    CallerKind,
    DataSensitivity,
    ToolAuditService,
    ToolBroker,
    ToolCallContext,
    ToolCostClass,
    ToolExecutionPath,
    ToolExecutionService,
    ToolPermissionClass,
    ToolProvenance,
    ToolRegistry,
    ToolSpec,
)


class _EchoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


class _EchoOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    echoed: str


class _EmptyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _SimpleOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str


def _build_fixture_registry():
    reg = ToolRegistry()
    calls = {"echo": 0, "flaky": 0}

    def echo_handler(args: _EchoIn, _ctx: ToolCallContext) -> _EchoOut:
        calls["echo"] += 1
        return _EchoOut(echoed=args.text)

    def shell_handler(_args: _EmptyIn, _ctx: ToolCallContext) -> _SimpleOut:
        return _SimpleOut(value="ran")

    def paid_handler(_args: _EmptyIn, _ctx: ToolCallContext) -> _SimpleOut:
        return _SimpleOut(value="paid_ok")

    def flaky_handler(_args: _EmptyIn, _ctx: ToolCallContext) -> _SimpleOut:
        calls["flaky"] += 1
        if calls["flaky"] == 1:
            raise RuntimeError("transient glitch")
        return _SimpleOut(value="recovered")

    def cred_handler(_args: _EmptyIn, _ctx: ToolCallContext) -> _SimpleOut:
        return _SimpleOut(value="ok")

    reg.register(
        ToolSpec(
            id="tool.echo",
            name="echo_text",
            description="Echo text safely with TTL cache.",
            input_schema=_EchoIn,
            output_schema=_EchoOut,
            permission_class=ToolPermissionClass.READ_ONLY,
            data_sensitivity=DataSensitivity.PUBLIC,
            cost_class=ToolCostClass.FREE_LOCAL,
            cache_ttl_seconds=60,
            max_output_bytes=128,
            category="utility",
            provenance=ToolProvenance(source="unit_test", untrusted_output=True),
        ),
        echo_handler,
    )
    reg.register(
        ToolSpec(
            id="tool.shell",
            name="run_shell",
            description="Consequential shell command.",
            input_schema=_EmptyIn,
            output_schema=_SimpleOut,
            permission_class=ToolPermissionClass.COMMAND_EXEC,
            cost_class=ToolCostClass.FREE_LOCAL,
            category="dev",
        ),
        shell_handler,
    )
    reg.register(
        ToolSpec(
            id="tool.paid",
            name="paid_api",
            description="Paid metered tool.",
            input_schema=_EmptyIn,
            output_schema=_SimpleOut,
            permission_class=ToolPermissionClass.EXTERNAL_REQUEST,
            cost_class=ToolCostClass.PAID_METERED,
            estimated_cost_per_call_usd=0.05,
            category="research",
        ),
        paid_handler,
    )
    reg.register(
        ToolSpec(
            id="tool.flaky",
            name="flaky_read",
            description="Succeeds on retry.",
            input_schema=_EmptyIn,
            output_schema=_SimpleOut,
            permission_class=ToolPermissionClass.READ_ONLY,
            max_retries=1,
            cost_class=ToolCostClass.FREE_LOCAL,
            category="utility",
        ),
        flaky_handler,
    )
    reg.register(
        ToolSpec(
            id="tool.cred",
            name="inspect_creds",
            description="Credential op restricted to orchestrator/CLI.",
            input_schema=_EmptyIn,
            output_schema=_SimpleOut,
            permission_class=ToolPermissionClass.CREDENTIAL_OPS,
            data_sensitivity=DataSensitivity.RESTRICTED,
            cost_class=ToolCostClass.FREE_LOCAL,
            category="security",
        ),
        cred_handler,
    )
    return reg, calls


def test_registry_discovery_and_canonical_exports() -> None:
    reg, _ = _build_fixture_registry()
    all_tools = reg.list_tools()
    assert len(all_tools) == 5

    # Inference workers cannot discover command_exec or credential_ops tools.
    worker_tools = reg.list_tools(caller_kind=CallerKind.INFERENCE_WORKER)
    worker_names = {t.name for t in worker_tools}
    assert "run_shell" not in worker_names
    assert "inspect_creds" not in worker_names
    assert "echo_text" in worker_names

    defs = reg.export_tool_definitions(caller_kind=CallerKind.INFERENCE_WORKER)
    assert any(d.name == "echo_text" for d in defs)
    mcp = reg.export_mcp_schemas(category="utility")
    assert len(mcp) == 2
    assert all("inputSchema" in item for item in mcp)


def test_three_execution_paths_cache_truncation_policy_and_audit(tmp_path: Path) -> None:
    eng = create_engine(f"sqlite:///{tmp_path / 'audit.db'}")
    Base.metadata.create_all(eng)
    session = sessionmaker(bind=eng)()
    reg, calls = _build_fixture_registry()
    audit = ToolAuditService(session)
    executor = ToolExecutionService(reg, audit_service=audit)
    broker = ToolBroker(reg, executor=executor)

    tool_model = ModelProfileInfo(
        context_limit=32768,
        provider_type="groq",
        model_id="tool-capable",
        display_name="Tool Model",
        execution_location="hosted",
        cost_classification=CostClassification.FREE_TIER_VERIFIED,
        capabilities=ModelCapabilities(tool_calling=True, structured_output=True),
    )
    small_model = ModelProfileInfo(
        size_bytes=815_000_000,
        context_limit=32768,
        provider_type="ollama",
        model_id="gemma3:1b",
        display_name="Small Model",
        execution_location="local",
        cost_classification=CostClassification.FREE_LOCAL,
        capabilities=ModelCapabilities(tool_calling=False, structured_output=False),
    )

    async def _run() -> None:
        base_ctx = ToolCallContext(caller_kind=CallerKind.SENIOR_AGENT, caller_id="agent-1")

        # Path A succeeds for verified tool-calling model and caches duplicate call.
        res_a = await broker.execute_native_tool_calls(
            tool_model,
            [ToolCallProposal(call_id="c1", name="echo_text", arguments={"text": "hello"})],
            base_ctx,
        )
        assert res_a[0].status == "ok"
        assert res_a[0].execution_path == ToolExecutionPath.NATIVE_TOOL_CALLING
        assert "[UNTRUSTED_EXTERNAL_DATA" in res_a[0].normalized_text
        assert calls["echo"] == 1

        res_cached = await broker.execute_deterministic_retrieval(
            "echo_text", {"text": "hello"}, base_ctx
        )
        assert res_cached.cached is True
        assert calls["echo"] == 1

        # Cache invalidation forces re-execution.
        assert executor.invalidate_cache("echo_text") == 1
        res_after = await broker.execute_deterministic_retrieval(
            "echo_text", {"text": "hello"}, base_ctx
        )
        assert res_after.cached is False
        assert calls["echo"] == 2

        # Output truncation triggers when payload exceeds max_output_bytes (128).
        res_big = await broker.execute_deterministic_retrieval(
            "echo_text", {"text": "A" * 300}, base_ctx
        )
        assert res_big.output_truncated is True

        # Path A refuses non-tool-capable model.
        denied_a = await broker.execute_native_tool_calls(
            small_model,
            [ToolCallProposal(call_id="c2", name="echo_text", arguments={"text": "hi"})],
            base_ctx,
        )
        assert denied_a[0].status == "denied"

        # Path B works for structured-output model and blocks tools outside allowed_tools.
        res_b = await broker.execute_mediated_structured(
            tool_model,
            {"tool_name": "echo_text", "arguments": {"text": "mediated"}},
            allowed_tools={"echo_text"},
            context=base_ctx,
        )
        assert res_b.status == "ok"
        assert res_b.execution_path == ToolExecutionPath.AGENTOS_MEDIATED_STRUCTURED

        denied_b = await broker.execute_mediated_structured(
            tool_model,
            {"tool_name": "run_shell", "arguments": {}},
            allowed_tools={"echo_text"},
            context=base_ctx,
        )
        assert denied_b.status == "denied"

        # Path C works cleanly for small model without claiming tool_calling capability.
        res_c = await broker.execute_deterministic_retrieval("flaky_read", {}, base_ctx)
        assert res_c.status == "ok"
        assert res_c.retries_used == 1
        assert res_c.execution_path == ToolExecutionPath.DETERMINISTIC_RETRIEVAL

        # Policy checks: shell requires approval; inference worker denied shell unconditionally.
        no_appr = await executor.execute("run_shell", {}, base_ctx)
        assert no_appr.status == "denied"
        worker_ctx = ToolCallContext(
            caller_kind=CallerKind.INFERENCE_WORKER,
            caller_id="w-1",
            approved_actions={"run_shell", "command_exec"},
        )
        worker_shell = await executor.execute("run_shell", {}, worker_ctx)
        assert worker_shell.status == "denied"

        # Credential isolation blocks senior agent.
        cred_denied = await executor.execute("inspect_creds", {}, base_ctx)
        assert cred_denied.status == "denied"

        # FREE_ONLY blocks paid tool; explicit opt-in within budget allows it.
        paid_blocked = await executor.execute("paid_api", {}, base_ctx)
        assert paid_blocked.status == "denied"
        paid_ctx = base_ctx.model_copy(
            update={"allow_paid_tools": True, "max_cost_usd": 0.10}
        )
        paid_ok = await executor.execute("paid_api", {}, paid_ctx)
        assert paid_ok.status == "ok"

        # Invalid schema rejected.
        bad_in = await executor.execute("echo_text", {"unknown": 1}, base_ctx)
        assert bad_in.status == "error"

    asyncio.run(_run())
    summary = executor.usage.summary()
    assert summary.total_calls >= 10
    assert summary.total_cache_hits == 1
    assert summary.total_denied >= 4
    assert session.query(AuditLog).count() >= 10
    session.close()
    eng.dispose()
