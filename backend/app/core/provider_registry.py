from collections.abc import Collection
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.database.models import Provider
from app.providers.capabilities import can_edit_files, declared_capabilities
from app.providers.discovery import ProviderDiscovery


class ProviderRegistry:
    def __init__(self, db: Session) -> None:
        self.db = db

    def ensure_mock_providers(self) -> list[Provider]:
        providers: list[Provider] = []
        for provider_type, display_name in (
            ("mock-a", "Mock Provider A"),
            ("mock-b", "Mock Provider B"),
        ):
            provider = db_get_or_create_provider(
                self.db,
                provider_type=provider_type,
                display_name=display_name,
            )
            providers.append(provider)
        self.db.commit()
        return providers

    def upsert_discovered(self, discovery: ProviderDiscovery) -> Provider:
        provider = db_get_or_create_provider(
            self.db,
            provider_type=discovery.provider_type,
            display_name=discovery.display_name,
        )
        provider.executable_path = discovery.executable_path
        provider.health_status = (
            "HEALTHY"
            if discovery.executable_path
            and (discovery.acp_supported or discovery.provider_type == "codex")
            else "OFFLINE"
        )
        provider.authentication_status = discovery.authentication
        is_codex = discovery.provider_type == "codex"
        is_copilot = discovery.provider_type == "copilot"
        is_agy = discovery.provider_type == "antigravity"
        usable = bool(discovery.executable_path and (discovery.acp_supported or is_codex))
        matrix = declared_capabilities(
            discovery.provider_type,
            available=usable,
            signed_in=discovery.authentication == "AUTHENTICATED",
        )
        noted = (provider.capabilities_json or {}).get("unavailable")
        provider.capabilities_json = {
            # Looking for the program again says nothing about a used-up quota.
            **({"unavailable": noted} if noted else {}),
            "category": "coding_agent",
            "transport": "codex_sdk" if is_codex else "acp_stdio",
            "acp_supported": discovery.acp_supported,
            "usage_supported": discovery.usage_supported,
            "version": discovery.version,
            "supports_file_edits": can_edit_files(discovery.provider_type, usable),
            "supports_command_execution": (
                False if is_copilot else (True if is_agy else None)
            ),
            "supports_cold_resume": is_codex,
            "capability_matrix": matrix.model_dump(mode="json"),
        }
        self.db.add(provider)
        return provider


def db_get_or_create_provider(db: Session, *, provider_type: str, display_name: str) -> Provider:
    provider = db.query(Provider).filter(Provider.provider_type == provider_type).one_or_none()
    if provider is None:
        provider = Provider(
            provider_type=provider_type,
            display_name=display_name,
            health_status="HEALTHY",
            authentication_status="AUTHENTICATED",
            capabilities_json={"mock": True},
            concurrency_limit=1,
            enabled=True,
        )
        db.add(provider)
        db.flush()
    return provider


SIGN_IN_CHECK_LASTS = timedelta(minutes=10)


def register_installed_agents(db: Session, agents: Collection[str]) -> None:
    """Make sure that every agent found on this Mac has a row with what it may do.

    Finding the program is cheap and done before each choice. A missing sign-in is only believed
    for a short time, because the person may have signed in since.
    """
    now = datetime.now(UTC)
    for agent in agents:
        row = db_get_or_create_provider(db, provider_type=agent, display_name=agent.title())
        known = dict(row.capabilities_json or {})
        matrix = declared_capabilities(agent, available=True)
        row.capabilities_json = {
            **known,
            "category": "coding_agent",
            "capability_matrix": matrix.model_dump(mode="json"),
        }
        row.health_status = "HEALTHY"
        checked = row.last_health_check
        if checked is not None and checked.tzinfo is None:
            checked = checked.replace(tzinfo=UTC)
        if row.authentication_status == "UNAUTHENTICATED" and (
            checked is None or now - checked > SIGN_IN_CHECK_LASTS
        ):
            row.authentication_status = "UNKNOWN"
    db.commit()
