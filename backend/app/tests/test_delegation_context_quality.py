"""Tests for DelegationService ContextBundle pipeline, quality gates, and Codex delta capture."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.provider_registry import db_get_or_create_provider
from app.database.models import Agent, AuditLog, Base, Project, Task, TaskCheckpoint, WorkerRun
from app.database.models import Session as SessionRow
from app.delegation.quality import WorkerOutputValidator, extract_json_object
from app.delegation.service import DelegationRequest, DelegationService
from app.inference.base import InferenceProvider
from app.inference.registry import InferenceModelRegistry
from app.inference.schemas.capability import (
    BillingStatus,
    CostClassification,
    ModelCapabilities,
)
from app.inference.schemas.model import InferenceHealth, ModelProfileInfo
from app.inference.schemas.request import InferenceRequest
from app.inference.schemas.response import InferenceResponse
from app.inference.schemas.usage import ModelUsage
from app.inference.worker_pool import InferenceWorkerPool
from app.models.provider import QuotaConfidence
from app.providers.antigravity.adapter import AntigravityACPProvider
from app.providers.codex.adapter import CodexSDKProvider
from app.providers.copilot.adapter import CopilotACPProvider


class _ScriptedInferenceProvider(InferenceProvider):
    provider_type = "ollama"

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.received_prompts: list[str] = []

    async def health_check(self) -> InferenceHealth:
        return InferenceHealth(
            provider_type=self.provider_type,
            status="HEALTHY",
            authenticated=True,
            sdk_installed=True,
            billing=BillingStatus(api_access_configured=True, free_tier_eligibility_known=True),
        )

    async def discover_models(self) -> list[ModelProfileInfo]:
        return [
            ModelProfileInfo(
                size_bytes=815_000_000,
                provider_type=self.provider_type,
                model_id="scripted-worker:1b",
                display_name="Scripted Worker",
                context_limit=8192,
                capabilities=ModelCapabilities(
                    tool_calling=False, structured_output=True, streaming=True, code_generation=True
                ),
                execution_location="local",
                cost_classification=CostClassification.FREE_LOCAL,
                privacy_tier="local",
            )
        ]

    async def get_capabilities(self, model: str) -> ModelCapabilities:
        return ModelCapabilities(
            tool_calling=False, structured_output=True, streaming=True, code_generation=True
        )

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        self.received_prompts.append(request.messages[-1].content)
        text = self._responses.pop(0) if self._responses else ""
        return InferenceResponse(
            request_id=request.request_id,
            provider_type=self.provider_type,
            model_id=request.model_id,
            content=text,
            duration_seconds=0.05,
            usage=ModelUsage(
                provider_type=self.provider_type,
                model_id=request.model_id,
                request_id=request.request_id,
                prompt_tokens=100,
                completion_tokens=20,
                total_tokens=120,
                confidence=QuotaConfidence.OBSERVED,
                usage_source="scripted",
            ),
        )

    async def stream(self, request: InferenceRequest):
        yield  # pragma: no cover

    async def get_usage(self, request_id: str) -> ModelUsage | None:
        return None

    async def close(self) -> None:
        return None


def _make_env(tmp_path: Path, responses: list[str]):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "target.py").write_text("def target():\n    return 42\n", encoding="utf-8")
    (repo / "src" / "unrelated.py").write_text(
        "UNRELATED_SECRET_SENTINEL = 'DO_NOT_DUMP'\n", encoding="utf-8"
    )

    eng = create_engine(
        f"sqlite:///{tmp_path / 'dq.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()

    project = Project(name="DQProj", root_path=str(repo), default_branch="main")
    db.add(project)
    db.flush()
    provider = db_get_or_create_provider(db, provider_type="mock-a", display_name="Mock A")
    agent = Agent(logical_role="implementer", display_name="Senior")
    db.add(agent)
    db.flush()
    parent = Task(
        project_id=project.id,
        name="Parent Architecture Task",
        description="Document selected MCP tool categories accurately.",
        role_required="implementer",
        status="RUNNING",
        acceptance_criteria=["Parent criterion preserved"],
    )
    db.add(parent)
    db.flush()
    session = SessionRow(
        agent_id=agent.id,
        provider_id=provider.id,
        project_id=project.id,
        task_id=parent.id,
        status="running",
    )
    db.add(session)
    db.commit()

    adapter = _ScriptedInferenceProvider(responses)
    reg = InferenceModelRegistry(db)
    return eng, db, project, parent, session, adapter, reg


@pytest.mark.asyncio
async def test_delegation_context_bundle_bounded_and_checksummed(tmp_path: Path) -> None:
    eng, db, _project, parent, session, adapter, reg = _make_env(
        tmp_path,
        [
            '```json\n{"summary": "Covers Delegation and Graph tools", '
            '"categories": ["Delegation", "Graph"], '
            '"criteria_results": [{"criterion": "Include Delegation and Graph accurately", '
            '"status": "PASS", '
            '"evidence_refs": ["output:Covers Delegation and Graph tools"]}]}\n```'
        ],
    )
    try:
        for m in await adapter.discover_models():
            reg.upsert_model(m)
        pool = InferenceWorkerPool(db, adapters={"ollama": adapter}, registry=reg)
        svc = DelegationService(db, worker_pool=pool)

        result = await svc.delegate_and_execute(
            DelegationRequest(
                parent_task_id=parent.id,
                caller_session_id=session.id,
                title="Summarize MCP categories",
                description="Return JSON summarizing Delegation and Graph categories.",
                task_type="documentation",
                complexity="low",
                relevant_files=["src/target.py"],
                supplied_context=(
                    "Categories: Delegation (delegate_subtask), Graph (get_graph_context)."
                ),
                acceptance_criteria=["Include Delegation and Graph accurately"],
                required_terms=["Delegation", "Graph"],
                expected_output_schema={
                    "type": "object",
                    "required": ["summary", "categories"],
                    "properties": {"summary": {"type": "string"}, "categories": {"type": "array"}},
                },
                privacy="local_only",
                max_input_tokens=4000,
            )
        )
        assert result["status"] == "COMPLETED"
        meta = result["result"]
        assert meta["bundle_checksum"]
        assert meta["estimated_context_tokens"] > 0
        assert meta["quality_report"]["passed"] is True
        assert meta["structured_output"] == {
            "summary": "Covers Delegation and Graph tools",
            "categories": ["Delegation", "Graph"],
            "criteria_results": [
                {
                    "criterion": "Include Delegation and Graph accurately",
                    "status": "PASS",
                    "evidence_refs": ["output:Covers Delegation and Graph tools"],
                }
            ],
        }

        prompt = adapter.received_prompts[0]
        assert "Parent Architecture Task" in prompt
        assert "src/target.py" in prompt
        assert "local_only" in prompt
        assert "rules" in prompt
        assert "UNRELATED_SECRET_SENTINEL" not in prompt
    finally:
        db.close()
        eng.dispose()


@pytest.mark.asyncio
async def test_delegation_quality_retry_recovers_on_second_attempt(tmp_path: Path) -> None:
    eng, db, _project, parent, session, adapter, reg = _make_env(
        tmp_path,
        [
            "Generic answer missing required details.",
            '{"summary":"Summary covers Delegation and Graph accurately from supplied context",'
            '"criteria_results":[{"criterion":"Mention Delegation and Graph",'
            '"status":"PASS","evidence_refs":["output:Summary covers Delegation and Graph"]}]}',
        ],
    )
    try:
        for m in await adapter.discover_models():
            reg.upsert_model(m)
        pool = InferenceWorkerPool(db, adapters={"ollama": adapter}, registry=reg)
        svc = DelegationService(db, worker_pool=pool)

        result = await svc.delegate_and_execute(
            DelegationRequest(
                parent_task_id=parent.id,
                caller_session_id=session.id,
                title="Retry test",
                description="Summarize Delegation and Graph.",
                task_type="documentation",
                supplied_context="Delegation & Graph context.",
                acceptance_criteria=["Mention Delegation and Graph"],
                required_terms=["Delegation", "Graph"],
                max_quality_retries=1,
            )
        )
        assert result["status"] == "COMPLETED"
        assert result["result"]["attempts"] == 2
        assert "PREVIOUS ATTEMPT QUALITY FEEDBACK" in adapter.received_prompts[1]
    finally:
        db.close()
        eng.dispose()


@pytest.mark.asyncio
async def test_delegation_escalates_after_exhausted_retries_and_high_risk(tmp_path: Path) -> None:
    eng, db, _project, parent, session, adapter, reg = _make_env(
        tmp_path,
        ["Still generic.", "Still missing terms."],
    )
    try:
        for m in await adapter.discover_models():
            reg.upsert_model(m)
        pool = InferenceWorkerPool(db, adapters={"ollama": adapter}, registry=reg)
        svc = DelegationService(db, worker_pool=pool)

        failed = await svc.delegate_and_execute(
            DelegationRequest(
                parent_task_id=parent.id,
                caller_session_id=session.id,
                title="Exhausted retries task",
                description="Summarize Delegation and Graph.",
                task_type="documentation",
                supplied_context="Delegation & Graph context.",
                required_terms=["Delegation", "Graph"],
                max_quality_retries=1,
            )
        )
        assert failed["status"] == "BLOCKED"
        assert failed["needs_senior_escalation"] is True
        assert (
            db.query(TaskCheckpoint).filter_by(checkpoint_type="delegation_escalated").count() >= 1
        )
        assert db.query(AuditLog).filter_by(action="delegation_escalated_to_senior").count() >= 1

        # Pre-execution guard blocks autonomous coding from small workers (0 new WorkerRuns)
        runs_before = db.query(WorkerRun).count()
        high_risk = await svc.delegate_and_execute(
            DelegationRequest(
                parent_task_id=parent.id,
                caller_session_id=session.id,
                title="Autonomous multi-file refactor",
                description="Refactor authentication across repository",
                task_type="autonomous_coding",
                complexity="high",
                required_capabilities=["autonomous_coding"],
            )
        )
        assert high_risk["status"] == "BLOCKED"
        assert high_risk["needs_senior_escalation"] is True
        assert db.query(WorkerRun).count() == runs_before
    finally:
        db.close()
        eng.dispose()


def test_validator_extracts_fenced_json_and_rejects_refusal() -> None:
    parsed = extract_json_object('Here you go:\n```json\n{"a": 1}\n```')
    assert parsed == {"a": 1}
    val = WorkerOutputValidator()
    refusal = val.validate(
        "I don't have access to the repository files.",
        acceptance_criteria=["Summarize files"],
        context_provided=True,
    )
    assert refusal.passed is False
    assert refusal.requires_escalation is True


def test_validator_requires_each_criterion_and_anchored_pass_evidence() -> None:
    validator = WorkerOutputValidator()
    criteria = ["Add bounded retry handling", "Preserve cancellation"]
    missing = validator.validate(
        '{"criteria_results":[{"criterion":"Add bounded retry handling",'
        '"status":"PASS","evidence_refs":["output:invented reference"]}]}',
        acceptance_criteria=criteria,
    )
    assert not missing.passed
    assert any("Missing result" in issue for issue in missing.issues)
    assert any("no evidence reference anchored" in issue for issue in missing.issues)


def test_validator_rejects_unknown_or_unsupported_criterion_claims() -> None:
    validator = WorkerOutputValidator()
    result = validator.validate(
        '{"criteria_results":[{"criterion":"Add bounded retry handling",'
        '"status":"UNKNOWN","evidence_refs":[]},'
        '{"criterion":"Unrequested criterion","status":"PASS",'
        '"evidence_refs":["output:Unrequested criterion"]}]}',
        acceptance_criteria=["Add bounded retry handling"],
    )
    assert not result.passed
    assert any("is UNKNOWN" in issue for issue in result.issues)
    assert any("undeclared acceptance criteria" in issue for issue in result.issues)


def test_security_implementation_escalates_before_worker_execution() -> None:
    escalate, reason = WorkerOutputValidator().should_escalate_before_execution(
        task_type="security_implementation", complexity="low"
    )
    assert escalate is True
    assert reason is not None and "senior coding agent" in reason


@pytest.mark.asyncio
async def test_codex_adapter_captures_delta_text_and_token_usage() -> None:
    class _FakeHandle:
        id = "turn-123"
        thread_id = "thr-123"

        async def stream(self):
            yield SimpleNamespace(
                method="item/agentMessage/delta", payload=SimpleNamespace(delta="Hello ")
            )
            yield SimpleNamespace(
                method="item/agentMessage/delta", payload=SimpleNamespace(delta="Codex!")
            )
            yield SimpleNamespace(
                method="thread/tokenUsage/updated",
                payload=SimpleNamespace(token_usage={"last": {"totalTokens": 42}}),
            )
            yield SimpleNamespace(
                method="turn/completed",
                payload=SimpleNamespace(turn=SimpleNamespace(final_response="", usage=None)),
            )

    class _FakeThread:
        async def turn(self, message: str, source: str = "ci"):
            return _FakeHandle()

    provider = CodexSDKProvider()
    provider._threads["thr-123"] = _FakeThread()
    res = await provider.send_message("thr-123", "Say hi")
    assert res.output == "Hello Codex!"
    assert res.provider_turn_id == "turn-123"
    assert res.usage is not None
    assert "42" in (res.usage.usage_value or "")
    assert res.usage.quota_confidence.value == "OBSERVED"
    events = await provider.get_events("thr-123")
    assert len(events) == len(res.events)


@pytest.mark.asyncio
async def test_codex_missing_usage_is_unknown_not_observed() -> None:
    class _Handle:
        id = "turn-no-usage"
        thread_id = "thread-no-usage"

        async def stream(self):
            yield SimpleNamespace(method="future/provider/event", payload={"opaque": "data"})
            yield SimpleNamespace(
                method="turn/completed",
                payload=SimpleNamespace(turn=SimpleNamespace(final_response="done", usage=None)),
            )

    class _Thread:
        async def turn(self, _message: str, source: str = "ci"):
            return _Handle()

    provider = CodexSDKProvider()
    provider._threads["thread-no-usage"] = _Thread()
    result = await provider.send_message("thread-no-usage", "task")
    assert result.usage is not None
    assert result.usage.usage_value is None
    assert result.usage.quota_confidence.value == "UNKNOWN"
    assert result.events[0].event_type == "future/provider/event"
    assert result.events[0].payload["normalized_type"] == "unknown"
    assert len(await provider.get_events("thread-no-usage")) == 2


@pytest.mark.asyncio
async def test_updated_provider_capabilities_registry_truthful() -> None:
    agy_caps = await AntigravityACPProvider(executable="/fake/agy").get_capabilities()
    assert agy_caps.transport == "acp_stdio"
    assert agy_caps.supports_file_edits is True
    assert agy_caps.supports_command_execution is True
    assert agy_caps.supports_cold_resume is False

    copilot_caps = await CopilotACPProvider(executable="/fake/copilot").get_capabilities()
    assert copilot_caps.transport == "acp_stdio"
    assert copilot_caps.supports_file_edits is True
    assert copilot_caps.supports_command_execution is False
    assert copilot_caps.supports_cold_resume is False

    codex_provider = CodexSDKProvider()
    codex_provider._sdk = object()
    codex_caps = await codex_provider.get_capabilities()
    assert codex_caps.transport == "codex_sdk"
    assert codex_caps.supports_cold_resume is True
