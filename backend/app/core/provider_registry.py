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
        provider.capabilities_json = {
            "acp_supported": discovery.acp_supported,
            "usage_supported": discovery.usage_supported,
            "version": discovery.version,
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
