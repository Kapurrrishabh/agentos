import asyncio

import pytest

from app.providers.mock_provider import MockProvider


@pytest.mark.asyncio
async def test_two_mock_sessions_execute_concurrently():
    providers = [MockProvider(), MockProvider()]
    sessions = await asyncio.gather(
        *(
            provider.create_session({"agentos_session_id": f"agentos-{index}"})
            for index, provider in enumerate(providers)
        )
    )
    results = await asyncio.gather(
        *(
            provider.send_message(session.provider_session_id or "", f"task-{index}")
            for index, (provider, session) in enumerate(zip(providers, sessions, strict=True))
        )
    )
    assert len(results) == 2
    assert all(result.output for result in results)
