from sqlalchemy.orm import Session

from app.database.models import Provider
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
        from app.models.provider import CapabilityState, CodingAgentCapabilityMatrix

        is_codex = discovery.provider_type == "codex"
        is_copilot = discovery.provider_type == "copilot"
        is_agy = discovery.provider_type == "antigravity"
        usable = bool(discovery.executable_path and (discovery.acp_supported or is_codex))
        auth_state = (
            CapabilityState.VERIFIED
            if discovery.authentication == "AUTHENTICATED"
            else CapabilityState.UNKNOWN
        )
        matrix = CodingAgentCapabilityMatrix(
            authentication=auth_state,
            session_creation=CapabilityState.VERIFIED if usable else CapabilityState.UNSUPPORTED,
            streaming=CapabilityState.VERIFIED if usable else CapabilityState.UNKNOWN,
            file_read=CapabilityState.VERIFIED if usable else CapabilityState.UNKNOWN,
            file_write=CapabilityState.VERIFIED if usable else CapabilityState.UNKNOWN,
            tool_calling=CapabilityState.VERIFIED if usable else CapabilityState.UNKNOWN,
            shell_execution=(
                CapabilityState.BLOCKED_BY_POLICY
                if is_copilot
                else (CapabilityState.VERIFIED if is_agy else CapabilityState.SUPPORTED_UNTESTED)
            ),
            permission_requests=(
                CapabilityState.VERIFIED
                if (is_agy or is_copilot)
                else CapabilityState.SUPPORTED_UNTESTED
            ),
            structured_output=CapabilityState.SUPPORTED_UNTESTED,
            usage_reporting=(
                CapabilityState.VERIFIED
                if is_codex
                else (CapabilityState.SUPPORTED_UNTESTED if is_agy else CapabilityState.UNKNOWN)
            ),
            cancellation=CapabilityState.SUPPORTED_UNTESTED if usable else CapabilityState.UNKNOWN,
            session_resume=CapabilityState.VERIFIED if is_codex else CapabilityState.UNSUPPORTED,
            context_capacity=CapabilityState.VERIFIED if is_codex else CapabilityState.UNKNOWN,
            model_availability=CapabilityState.SUPPORTED_UNTESTED
            if usable
            else CapabilityState.UNKNOWN,
            workspace_support=CapabilityState.VERIFIED if usable else CapabilityState.UNKNOWN,
            sandbox_controls=CapabilityState.VERIFIED if usable else CapabilityState.UNKNOWN,
            context_window_tokens=258400 if is_codex else None,
        )
        provider.capabilities_json = {
            "category": "coding_agent",
            "transport": "codex_sdk" if is_codex else "acp_stdio",
            "acp_supported": discovery.acp_supported,
            "usage_supported": discovery.usage_supported,
            "version": discovery.version,
            "supports_file_edits": usable,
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
