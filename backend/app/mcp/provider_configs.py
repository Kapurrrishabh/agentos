"""Truthful MCP client configuration generators for Antigravity, Codex, and Copilot."""

from __future__ import annotations

import sys
from pathlib import Path


def generate_mcp_config(provider: str, *, backend_cwd: str | None = None) -> dict[str, object]:
    """Generate a stdio MCP server config snippet without mutating global provider settings."""
    key = provider.lower()
    entry: dict[str, object] = {
        "command": sys.executable,
        "args": ["-m", "app", "mcp", "serve"],
    }

    if key == "antigravity":
        if backend_cwd:
            db_path = Path(backend_cwd).resolve() / "agentos.db"
            entry["env"] = {"AGENTOS_DATABASE_URL": f"sqlite:///{db_path}"}
        return {
            "provider": "antigravity",
            "transport": "stdio",
            "config_path": "~/.gemini/config/mcp_config.json",
            "config": {"mcpServers": {"agentos": entry}},
            "note": (
                "Write to ~/.gemini/config/mcp_config.json and restart Antigravity (or reload "
                "via Additional Options (...) > MCP Servers). Antigravity stdio MCP schema "
                "supports command, args, and env (not cwd); AGENTOS_DATABASE_URL pins the DB."
            ),
        }

    if backend_cwd:
        entry["cwd"] = backend_cwd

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
