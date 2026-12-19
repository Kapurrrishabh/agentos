import pytest

from app.models.provider import QuotaConfidence
from app.providers.antigravity.adapter import AntigravityACPProvider


@pytest.mark.asyncio
async def test_antigravity_usage_is_unknown_when_missing():
    provider = AntigravityACPProvider(executable="/missing/agy")
    usage = await provider.get_usage()
    assert usage.quota_remaining is None
    assert usage.quota_confidence == QuotaConfidence.UNKNOWN
