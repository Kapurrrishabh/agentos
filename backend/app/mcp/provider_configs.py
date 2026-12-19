"""Truthful MCP client configuration generators for Antigravity, Codex, and Copilot."""

from __future__ import annotations

import sys


def generate_mcp_config(provider: str, *, backend_cwd: str | None = None) -> dict[str, object]:
    """Generate a stdio MCP server config snippet without mutating global provider settings."""
    key = provider.lower()
    entry: dict[str, object] = {
        "command": sys.executable,
        "args": ["-m", "app", "mcp", "serve"],
    }
    if backend_cwd:
        entry["cwd"] = backend_cwd

    if key == "antigravity":
        return {
            "provider": "antigravity",
            "transport": "stdio",
            "config": {"mcpServers": {"agentos": entry}},
            "note": (
                "Apply in Antigravity MCP config if enabled. AgentOS retains central "
                "orchestration fallback if provider command policy blocks MCP calls."
            ),
        }
    if key == "codex":
        return {
            "provider": "codex",
            "transport": "stdio",
            "config": {"mcp_servers": {"agentos": entry}},
            "note": "Configure via Codex MCP settings. Central orchestration remains the fallback.",
        }
    if key == "copilot":
        return {
            "provider": "copilot",
            "transport": "stdio",
            "config": {"mcpServers": {"agentos": {"type": "stdio", **entry}}},
            "note": "Configure via Copilot CLI MCP config where supported by installed version.",
        }
    raise ValueError(f"Unknown coding-agent provider: {provider}")
