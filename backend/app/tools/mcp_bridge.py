"""Read-only bridge aligning canonical ToolRegistry schemas with the 21 Antigravity MCP tools."""

from __future__ import annotations

from app.mcp.server import ANTIGRAVITY_TOOL_NAME_RE, MCP_SERVER_NAME, TOOL_REGISTRY
from app.tools.registry import ToolRegistry


def get_canonical_mcp_catalog(registry: ToolRegistry) -> dict[str, object]:
    """Return both the preserved 21 Antigravity MCP tools and dynamic ToolRegistry exports."""
    mcp_tools = [
        {
            "name": spec.name,
            "prefixed": f"mcp_{MCP_SERVER_NAME}_{spec.name}",
            "description": spec.description,
            "antigravity_valid": bool(
                ANTIGRAVITY_TOOL_NAME_RE.match(f"mcp_{MCP_SERVER_NAME}_{spec.name}")
            ),
        }
        for spec in TOOL_REGISTRY.values()
    ]
    return {
        "antigravity_mcp_count": len(mcp_tools),
        "antigravity_mcp_tools": mcp_tools,
        "fabric_tool_count": len(registry.list_tools()),
        "fabric_tools": registry.export_mcp_schemas(),
    }
