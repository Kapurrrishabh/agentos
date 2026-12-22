"""Cancelling and closing a coding-agent session."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from app.providers.antigravity.adapter import AntigravityACPProvider
from app.providers.copilot.adapter import CopilotACPProvider
from app.tests.fake_agent import install_fake_agent


@pytest.mark.parametrize("kind", [AntigravityACPProvider, CopilotACPProvider])
async def test_unknown_session_is_ignored(kind: type) -> None:
    provider = kind(executable="/missing/agent")
    await provider.cancel_session("unknown")
    await provider.close_session("unknown")


@pytest.mark.parametrize("kind", [AntigravityACPProvider, CopilotACPProvider])
async def test_closing_during_a_turn_ends_the_process(kind: type, tmp_path: Path) -> None:
    log = install_fake_agent(tmp_path, "agent", [{"sleep": 60}])
    provider = kind(executable=str(tmp_path / "agent"))
    session = await provider.create_session(
        {"agentos_session_id": "a", "cwd": str(tmp_path), "permission_mode": "READ_ONLY"}
    )
    identifier = session.provider_session_id
    turn = asyncio.create_task(provider.send_message(identifier, "go"))
    for _ in range(200):
        if Path(f"{log}.sleeping").exists():
            break
        await asyncio.sleep(0.05)
    process = provider._transports[identifier][0].process
    assert process is not None and process.returncode is None
    await provider.cancel_session(identifier)
    await asyncio.wait_for(provider.close_session(identifier), timeout=8)
    with pytest.raises(ProcessLookupError):
        os.kill(process.pid, 0)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
