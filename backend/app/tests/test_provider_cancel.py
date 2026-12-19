import pytest

from app.providers.copilot.adapter import CopilotACPProvider


@pytest.mark.asyncio
async def test_cancel_unknown_copilot_session_is_safe():
    provider = CopilotACPProvider(executable="/missing/copilot")
    await provider.cancel_session("unknown-session")
    await provider.close_session("unknown-session")
