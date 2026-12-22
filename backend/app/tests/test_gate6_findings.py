"""What the Gate 6 review found: audit rows as policy, and abilities nobody has checked."""

from __future__ import annotations

import io

import pytest
from rich.console import Console
from sqlalchemy.orm import Session

from app.core.provider_registry import ProviderRegistry
from app.credentials.onboarding import ProviderOnboardingService, _load_routing_mode
from app.database.models import AuditLog
from app.inference.schemas.capability import RoutingMode
from app.models.provider import CapabilityState
from app.providers.antigravity.adapter import AntigravityACPProvider
from app.providers.codex.adapter import CodexSDKProvider
from app.providers.copilot.adapter import CopilotACPProvider
from app.providers.discovery import ProviderDiscovery
from app.security.policy_service import PolicyService
from app.tui.render import print_diff

AGENTS = ("antigravity", "copilot", "codex")


def forge(db: Session, mode: str) -> None:
    db.add(
        AuditLog(
            actor_type="user",
            actor_id="tui",
            action="routing_mode_changed",
            resource_type="inference_config",
            resource_id="default",
            result=mode,
            metadata_json={"mode": mode},
        )
    )
    db.commit()


@pytest.mark.parametrize("mode", ["balanced", "maximum_quality", "premium_escalation"])
async def test_an_audit_row_never_changes_what_setup_reports(
    mode: str, production_db: Session
) -> None:
    forge(production_db, mode)
    report = await ProviderOnboardingService(production_db).discover_all()
    assert report.routing_mode.value == "free_only"
    assert report.free_only_enforced is True


def test_only_the_saved_policy_decides(production_db: Session) -> None:
    """The same value decides whether a paid check may run at all."""
    forge(production_db, "balanced")
    assert _load_routing_mode() is RoutingMode.FREE_ONLY
    service = PolicyService()
    service.save(service.load().model_copy(update={"routing_mode": "LOCAL_ONLY"}))
    assert _load_routing_mode() is RoutingMode.LOCAL_ONLY


def adapter_for(name: str):
    if name == "codex":
        adapter = CodexSDKProvider()
        adapter._load_sdk = lambda: object()  # type: ignore[method-assign]
        return adapter
    kind = {"antigravity": AntigravityACPProvider, "copilot": CopilotACPProvider}[name]
    adapter = kind()
    adapter.executable = "/bin/echo"
    return adapter


@pytest.mark.parametrize("name", AGENTS)
async def test_being_installed_verifies_nothing(name: str) -> None:
    matrix = await adapter_for(name).get_capability_matrix()
    assert CapabilityState.VERIFIED not in matrix.model_dump().values()


@pytest.mark.parametrize("name", AGENTS)
async def test_registry_and_adapter_say_the_same(name: str, production_db: Session) -> None:
    adapter = adapter_for(name)
    row = ProviderRegistry(production_db).upsert_discovered(
        ProviderDiscovery(
            provider_type=name,
            display_name=name,
            executable_path="/bin/echo",
            version="1",
            acp_supported=name != "codex",
            usage_supported=True,
            authentication="UNKNOWN",
        )
    )
    saved = row.capabilities_json
    matrix = await adapter.get_capability_matrix()
    assert saved["capability_matrix"] == matrix.model_dump(mode="json")
    capabilities = await adapter.get_capabilities()
    assert saved["supports_file_edits"] == capabilities.supports_file_edits == (name != "codex")
    editable = matrix.file_write is CapabilityState.SUPPORTED_UNTESTED
    assert editable == capabilities.supports_file_edits


def test_markup_in_a_diff_is_shown_and_not_interpreted() -> None:
    out = io.StringIO()
    text = "diff --git a/x b/x\n@@ -1 +1 @@\n-[red]a[/red]\n+[bold]b[/] [link=x]\n"
    print_diff(Console(file=out, width=80, force_terminal=False), "Change [i]", text)
    for part in ("Change [i]", "-[red]a[/red]", "+[bold]b[/] [link=x]"):
        assert part in out.getvalue()
