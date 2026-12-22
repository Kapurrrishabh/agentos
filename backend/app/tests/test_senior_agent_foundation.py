"""Unit tests for Phase 1 Final unified senior coding-agent foundation (1A–1G)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.provider_registry import ProviderRegistry
from app.database.models import (
    Agent,
    AuditLog,
    Base,
    Project,
    Provider,
    ProviderTurn,
    Task,
    TaskCheckpoint,
)
from app.database.models import Session as SessionRow
from app.models.provider import (
    CapabilityState,
    CodingAgentCapabilityMatrix,
    NormalizedAgentEventType,
    ProviderAvailability,
    ProviderCapabilities,
    ProviderExecutionResult,
    ProviderHealth,
    ProviderSession,
    ProviderUsage,
)
from app.providers.acp_client import ACPTransport
from app.providers.base import AgentProvider, CodingAgentBackend, SeniorAgentInterface
from app.providers.discovery import ProviderDiscovery
from app.providers.events import normalize_provider_event
from app.routing.coding_agent_router import CodingAgentRouter, CodingTaskRequirement
from app.services.session_service import SessionService


def _make_db(db_path: Path):
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    return eng, sessionmaker(bind=eng)()


class _FakeSeniorBackend(AgentProvider):
    def __init__(self, *, supports_cold_resume: bool, fail_resume: bool = False) -> None:
        self.supports_cold_resume = supports_cold_resume
        self.fail_resume = fail_resume
        self.created_count = 0
        self.resumed_ids: list[str] = []

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(status="HEALTHY")

    async def authenticate_status(self) -> bool:
        return True

    async def get_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            supports_sessions=True,
            supports_resume=True,
            supports_cold_resume=self.supports_cold_resume,
            supports_file_edits=True,
        )

    async def get_availability(self) -> ProviderAvailability:
        return ProviderAvailability(
            healthy=True, authenticated=True, active_sessions=0, available_slots=1
        )

    async def create_session(self, config: dict[str, Any]) -> ProviderSession:
        self.created_count += 1
        return ProviderSession(
            agentos_session_id=str(config["agentos_session_id"]),
            provider_session_id=f"new-prov-sess-{self.created_count}",
            status="created",
        )

    async def resume_session(self, provider_session_id: str) -> ProviderSession:
        self.resumed_ids.append(provider_session_id)
        if self.fail_resume:
            raise RuntimeError("Native process not attached")
        return ProviderSession(
            agentos_session_id="existing",
            provider_session_id=provider_session_id,
            status="running",
        )

    async def send_message(self, provider_session_id: str, message: str) -> ProviderExecutionResult:
        return ProviderExecutionResult(output="ok")

    async def get_events(self, provider_session_id: str):
        yield {}  # pragma: no cover

    async def cancel_session(self, provider_session_id: str) -> None:
        return None

    async def close_session(self, provider_session_id: str) -> None:
        return None

    async def get_usage(self) -> ProviderUsage:
        return ProviderUsage(usage_source="fake")


def test_aliases_and_all_normalized_event_types() -> None:
    assert SeniorAgentInterface is AgentProvider
    assert CodingAgentBackend is AgentProvider
    assert len(NormalizedAgentEventType) == 15

    cases = [
        ("codex", "thread/started", {}, NormalizedAgentEventType.SESSION_STARTED),
        ("codex", "turn/started", {}, NormalizedAgentEventType.TURN_STARTED),
        ("codex", "item/agentMessage/delta", {}, NormalizedAgentEventType.TEXT_DELTA),
        ("acp", "tool_call", {}, NormalizedAgentEventType.TOOL_REQUESTED),
        ("acp", "permission_request", {}, NormalizedAgentEventType.PERMISSION_REQUESTED),
        (
            "acp",
            "permission_result",
            {"outcome": "selected"},
            NormalizedAgentEventType.PERMISSION_GRANTED,
        ),
        (
            "acp",
            "permission_result",
            {"outcome": "cancelled"},
            NormalizedAgentEventType.PERMISSION_REJECTED,
        ),
        ("acp", "tool_call_update", {"kind": "edit"}, NormalizedAgentEventType.FILE_CHANGED),
        ("acp", "tool_call", {"kind": "execute"}, NormalizedAgentEventType.COMMAND_STARTED),
        (
            "codex",
            "item/completed",
            {"summary": "CommandExecution"},
            NormalizedAgentEventType.COMMAND_COMPLETED,
        ),
        ("codex", "thread/tokenUsage/updated", {}, NormalizedAgentEventType.USAGE_UPDATED),
        ("codex", "turn/completed", {}, NormalizedAgentEventType.TURN_COMPLETED),
        ("codex", "error", {}, NormalizedAgentEventType.ERROR),
        ("acp", "session/cancel", {}, NormalizedAgentEventType.CANCELLATION),
        ("codex", "new/unrecognized/event", {}, NormalizedAgentEventType.UNKNOWN),
    ]
    seen = set()
    for provider, raw, payload, expected in cases:
        got = normalize_provider_event(provider, raw, payload)
        assert got == expected, f"{raw} mapped to {got}, expected {expected}"
        seen.add(got)
    assert seen == set(NormalizedAgentEventType)


def test_capability_matrix_persisted_separately_from_health(tmp_path: Path) -> None:
    eng, db = _make_db(tmp_path / "caps.db")
    try:
        reg = ProviderRegistry(db)
        prov = reg.upsert_discovered(
            ProviderDiscovery(
                provider_type="copilot",
                display_name="GitHub Copilot",
                executable_path="/opt/homebrew/bin/copilot",
                version="1.0.129",
                acp_supported=True,
                usage_supported=True,
                authentication="AUTHENTICATED",
            )
        )
        db.commit()
        assert prov.health_status == "HEALTHY"
        matrix = CodingAgentCapabilityMatrix.model_validate(
            prov.capabilities_json["capability_matrix"]
        )
        assert matrix.file_write == CapabilityState.SUPPORTED_UNTESTED
        assert matrix.authentication == CapabilityState.VERIFIED
        assert matrix.shell_execution == CapabilityState.BLOCKED_BY_POLICY
        assert matrix.session_resume == CapabilityState.UNSUPPORTED
        assert matrix.usage_reporting == CapabilityState.SUPPORTED_UNTESTED
    finally:
        db.close()
        eng.dispose()


def test_coding_agent_router_respects_capabilities_context_and_reliability(tmp_path: Path) -> None:
    eng, db = _make_db(tmp_path / "router.db")
    try:
        project = Project(name="P1F", root_path=str(tmp_path))
        agent = Agent(logical_role="senior", display_name="Senior")
        p_copilot = Provider(
            provider_type="copilot",
            display_name="Copilot",
            health_status="HEALTHY",
            authentication_status="AUTHENTICATED",
            concurrency_limit=1,
            capabilities_json={
                "category": "coding_agent",
                "capability_matrix": CodingAgentCapabilityMatrix(
                    file_write=CapabilityState.VERIFIED,
                    shell_execution=CapabilityState.BLOCKED_BY_POLICY,
                    context_window_tokens=64000,
                ).model_dump(mode="json"),
            },
        )
        p_agy = Provider(
            provider_type="antigravity",
            display_name="Antigravity",
            health_status="HEALTHY",
            authentication_status="AUTHENTICATED",
            concurrency_limit=1,
            capabilities_json={
                "category": "coding_agent",
                "capability_matrix": CodingAgentCapabilityMatrix(
                    file_write=CapabilityState.VERIFIED,
                    shell_execution=CapabilityState.VERIFIED,
                    context_window_tokens=200000,
                ).model_dump(mode="json"),
            },
        )
        p_readonly = Provider(
            provider_type="readonly-agent",
            display_name="ReadOnly",
            health_status="HEALTHY",
            authentication_status="AUTHENTICATED",
            concurrency_limit=1,
            capabilities_json={
                "category": "coding_agent",
                "capability_matrix": CodingAgentCapabilityMatrix(
                    file_write=CapabilityState.UNSUPPORTED,
                    shell_execution=CapabilityState.UNSUPPORTED,
                ).model_dump(mode="json"),
            },
        )
        db.add_all([project, agent, p_copilot, p_agy, p_readonly])
        db.flush()
        task = Task(
            project_id=project.id, name="Build", description="Code + tests", role_required="senior"
        )
        db.add(task)
        db.flush()

        # Seed a completed turn for antigravity so reliability bonus applies
        s_agy = SessionRow(
            agent_id=agent.id, provider_id=p_agy.id, project_id=project.id, status="completed"
        )
        db.add(s_agy)
        db.flush()
        # Long enough ago not to count as recent use of its quota.
        earlier = datetime.now(UTC) - timedelta(days=3)
        db.add(
            ProviderTurn(
                session_id=s_agy.id, status="completed", final_output="ok", started_at=earlier
            )
        )
        db.commit()

        router = CodingAgentRouter(db)

        # Shell required & NO external verifier -> copilot excluded, antigravity selected
        plan1 = router.route(
            task,
            requirement=CodingTaskRequirement(
                requires_file_write=True,
                requires_shell=True,
                agentos_can_verify_externally=False,
                min_context_tokens=100000,
                preferred_provider_types=["copilot", "antigravity"],
            ),
        )
        assert plan1.selected is not None
        assert plan1.selected.provider_type == "antigravity"
        excl = {e["provider"]: e["reason"] for e in plan1.excluded}
        assert excl["readonly-agent"] == "capability_file_write:UNSUPPORTED"
        assert excl["copilot"] == "shell_unavailable_and_no_external_verifier"

        # Shell required WITH external verifier -> copilot remains eligible!
        plan2 = router.route(
            task,
            requirement=CodingTaskRequirement(
                requires_file_write=True,
                requires_shell=True,
                agentos_can_verify_externally=True,
            ),
        )
        assert {c.provider_type for c in plan2.ranked} == {"antigravity", "copilot"}
        assert plan2.selected is not None
        assert plan2.selected.provider_type == "antigravity"
    finally:
        db.close()
        eng.dispose()


@pytest.mark.asyncio
async def test_session_continuation_native_vs_context_reconstruction(tmp_path: Path) -> None:
    eng, db = _make_db(tmp_path / "sess.db")
    try:
        project = Project(name="SProj", root_path=str(tmp_path))
        agent = Agent(logical_role="senior", display_name="Senior")
        prov = Provider(provider_type="mock-senior", display_name="Mock Senior")
        db.add_all([project, agent, prov])
        db.flush()
        task = Task(
            project_id=project.id,
            name="Parent",
            description="Do work",
            role_required="senior",
            acceptance_criteria=["Keep criteria"],
        )
        db.add(task)
        db.flush()
        svc = SessionService(db)
        sess = svc.create(
            agent_id=agent.id,
            provider_id=prov.id,
            project_id=project.id,
            task_id=task.id,
            provider_session_id="old-prov-id",
            workspace_id="ws-123",
        )

        # Case 1: Native cold resume succeeds
        native_backend = _FakeSeniorBackend(supports_cold_resume=True, fail_resume=False)
        native_rec = await svc.continue_session(sess.id, backend=native_backend, cwd=str(tmp_path))
        assert native_rec.continuation_mode == "native_resume"
        assert native_rec.provider_session_id == "old-prov-id"
        assert native_backend.created_count == 0

        # Case 2: Cold resume unsupported -> honest context reconstruction
        cold_backend = _FakeSeniorBackend(supports_cold_resume=False)
        recon_rec = await svc.continue_session(sess.id, backend=cold_backend, cwd=str(tmp_path))
        assert recon_rec.continuation_mode == "context_reconstructed"
        assert recon_rec.provider_session_id == "new-prov-sess-1"
        assert recon_rec.agentos_session_id != sess.id
        assert recon_rec.bundle_checksum
        assert cold_backend.created_count == 1
        assert (
            db.query(TaskCheckpoint).filter_by(checkpoint_type="session_reconstructed").count() == 1
        )
        assert db.query(AuditLog).filter_by(action="session_context_reconstructed").count() == 1
    finally:
        db.close()
        eng.dispose()


@pytest.mark.asyncio
async def test_acp_permission_resolver_allow_and_reject() -> None:
    sent: list[dict[str, Any]] = []

    class _FakeWriter:
        def write(self, data: bytes) -> None:
            sent.append(__import__("json").loads(data.decode("utf-8")))

        async def drain(self) -> None:
            return None

    class _FakeProc:
        stdin = _FakeWriter()

    async def _allow(params: dict[str, Any]) -> dict[str, Any]:
        return {"outcome": "selected", "optionId": "allow"}

    transport = ACPTransport("agy", ("acp",), approval_resolver=_allow)
    transport.process = _FakeProc()  # type: ignore[assignment]
    await transport._handle_message({"id": 7, "method": "session/request_permission", "params": {}})
    assert sent[-1]["result"]["outcome"] == {"outcome": "selected", "optionId": "allow"}

    # Deny-by-default when no resolver is set
    transport.approval_resolver = None
    await transport._handle_message({"id": 8, "method": "session/request_permission", "params": {}})
    assert sent[-1]["result"]["outcome"] == {"outcome": "cancelled"}
