"""Truthful MCP client configuration generators for Antigravity, Codex, and Copilot."""

from __future__ import annotations

import sys
from pathlib import Path


def generate_mcp_config(
    provider: str,
    *,
    backend_cwd: str | None = None,
    credential_ref: str | None = None,
    database_url: str | None = None,
) -> dict[str, object]:
    """Generate a stdio MCP server config snippet containing only non-secret references."""
    from app.paths import resolve_database_url

    key = provider.lower()
    entry: dict[str, object] = {
        "command": sys.executable,
        "args": ["-P", "-m", "app", "mcp", "serve"],
    }
    # Works from any folder, including one with an ``app`` package of its own.
    env: dict[str, str] = {"PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    if credential_ref:
        env["AGENTOS_MCP_CREDENTIAL_REF"] = credential_ref

    resolved_url, _resolved_path = resolve_database_url(cli_database=database_url)

    if key == "antigravity":
        env["AGENTOS_DATABASE_URL"] = resolved_url
        if env:
            entry["env"] = env
        return {
            "provider": "antigravity",
            "transport": "stdio",
            "config_path": "~/.gemini/config/mcp_config.json",
            "config": {"mcpServers": {"agentos": entry}},
            "note": (
                "Write to ~/.gemini/config/mcp_config.json and restart Antigravity (or reload "
                "via Additional Options (...) > MCP Servers). Antigravity stdio MCP schema "
                "supports command, args, and env (not cwd). The config holds only a reference; "
                "the token stays in your Keychain and is read when the server starts."
            ),
        }

    if backend_cwd:
        entry["cwd"] = backend_cwd
    if env:
        entry["env"] = env

    if key == "codex":
        return {
            "provider": "codex",
            "transport": "stdio",
            "config": {"mcp_servers": {"agentos": entry}},
            "note": (
                "Add this to Codex's MCP settings. The config holds only a reference; the token "
                "stays in your Keychain and is read when the server starts."
            ),
        }
    if key == "copilot":
        return {
            "provider": "copilot",
            "transport": "stdio",
            "config": {"mcpServers": {"agentos": {"type": "stdio", **entry}}},
            "note": (
                "Add this to the Copilot CLI's MCP config. The config holds only a reference; the "
                "token stays in your Keychain and is read when the server starts."
            ),
        }
    raise ValueError(f"Unknown coding-agent provider: {provider}")
