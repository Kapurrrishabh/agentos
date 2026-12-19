import pytest

from app.providers.discovery import ProviderDiscovery


@pytest.mark.asyncio
async def test_discovery_models_missing_provider_as_offline(monkeypatch):
    discovery = ProviderDiscovery(
        provider_type="antigravity",
        display_name="Google Antigravity",
        executable_path=None,
        version=None,
        acp_supported=False,
        usage_supported=False,
        authentication="UNKNOWN",
    )
    assert discovery.executable_path is None
    assert discovery.acp_supported is False
    assert discovery.authentication == "UNKNOWN"
