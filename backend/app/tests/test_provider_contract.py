import pytest

from app.models.provider import QuotaConfidence
from app.providers.codex.adapter import CodexSDKProvider


@pytest.mark.asyncio
async def test_missing_codex_sdk_health_is_offline(monkeypatch):
    provider = CodexSDKProvider()
    monkeypatch.setattr(provider, "_load_sdk", lambda: None)
    health = await provider.health_check()
    assert health.status == "OFFLINE"


@pytest.mark.asyncio
async def test_codex_usage_does_not_invent_remaining_quota():
    provider = CodexSDKProvider()
    usage = await provider.get_usage()
    assert usage.quota_remaining is None
    assert usage.quota_confidence == QuotaConfidence.UNKNOWN
