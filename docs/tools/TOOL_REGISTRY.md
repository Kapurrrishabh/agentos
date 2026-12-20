# Universal Tool Registry & Execution Fabric

AgentOS owns a single provider-independent tool registry (`backend/app/tools/`):

- `ToolRegistry` (`registry.py`): authoritative catalog storing `ToolSpec` + handler, exporting schemas for models (`export_tool_definitions`) and MCP (`export_mcp_schemas`).
- `ToolPolicyEngine` (`policy.py`): deterministic least-privilege, approval, and `FREE_ONLY` cost enforcement.
- `ToolExecutionService` (`broker.py`): Pydantic input/output validation, TTL caching + invalidation, timeouts, bounded retries, output truncation, secret redaction, `ToolUsageTracker`, and `ToolAuditService`.
- `ToolBroker` (`broker.py`): implements all three execution paths:
  1. **Path A (`native_tool_calling`):** only for models with verified `tool_calling is True`.
  2. **Path B (`agentos_mediated_structured`):** Pydantic-validated `StructuredToolRequest` restricted to an explicit `allowed_tools` set; never runs arbitrary shell commands.
  3. **Path C (`deterministic_retrieval`):** AgentOS executes the tool directly and supplies a compact context packet (used for small Ollama models without claiming tool-calling capability).
- **MCP compatibility:** `backend/app/tools/mcp_bridge.py` aligns canonical catalog inspection with all 21 existing Antigravity-verified dot-free MCP tools in `backend/app/mcp/server.py`.
