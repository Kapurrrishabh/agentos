"""Finding installed coding agents."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.providers.discovery import discover_providers
from app.tests.fake_agent import install_fake_agent, read_log


async def test_nothing_installed_is_reported_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("importlib.util.find_spec", lambda _name: None)
    found = {item.provider_type: item for item in await discover_providers()}
    assert set(found) == {"antigravity", "copilot", "codex"}
    for item in found.values():
        assert item.executable_path is None
        assert item.version is None
        assert item.authentication == "UNKNOWN"


async def test_installed_agent_is_found_without_a_live_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = install_fake_agent(tmp_path, "copilot", [])
    monkeypatch.setenv("AGENTOS_PROVIDER_PATH", str(tmp_path))
    found = {item.provider_type: item for item in await discover_providers()}
    assert found["copilot"].executable_path == str(tmp_path / "copilot")
    assert found["copilot"].version == "fake 1.0"
    assert found["copilot"].authentication == "UNKNOWN", "not checked, so not claimed"
    assert not any("-p" in arguments for arguments in read_log(log, "argv"))


async def test_slow_agent_does_not_block_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = tmp_path / "agy"
    program.write_text("#!/bin/sh\nexec sleep 30\n")
    program.chmod(0o755)
    monkeypatch.setenv("AGENTOS_PROVIDER_PATH", str(tmp_path))
    from app.providers import discovery, process

    async def quick(executable: str, *args: str, **options):
        return await process.run_provider_command(executable, *args, **{**options, "timeout": 0.3})

    monkeypatch.setattr(discovery, "run_provider_command", quick)
    found = {item.provider_type: item for item in await discover_providers()}
    assert found["antigravity"].version is None
