# AgentOS MCP — Antigravity Tool-Naming Compatibility Fix

**Date:** 2026-12-20
**Status:** **Server fixed, rebuilt, reinstalled, and independently verified over stdio** — **Antigravity client-side acceptance remains pending app restart.**

---

## 1. Root Cause

Antigravity successfully loaded `~/.gemini/config/mcp_config.json`, started the `agentos` MCP server, completed MCP initialization, and retrieved all 21 tools via `tools/list`. However, Antigravity namespaces MCP tools as `mcp_<serverName>_<toolName>` and validates the resulting identifier against `^[a-zA-Z0-9_-]{1,64}$`.

Because all 21 AgentOS tools previously advertised dotted names (`agentos.<tool>`), Antigravity rejected every tool during registration:

```text
E1220 17:20:35.867051     392 mcp_client_session_instance.go:345] encountered invalid tool agentos.delegate_subtask: tool name mcp_agentos_agentos.delegate_subtask violates ^[a-zA-Z0-9_-]{1,64}$
...
E1220 17:20:35.867616     392 mcp_client_session_instance.go:345] encountered invalid tool agentos.get_routing_decision: tool name mcp_agentos_agentos.get_routing_decision violates ^[a-zA-Z0-9_-]{1,64}$
```

---

## 2. Changes Applied

- **[server.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/mcp/server.py):**
  - Introduced a single authoritative `TOOL_REGISTRY: dict[str, MCPToolSpec]` defining each tool's bare name, description, Pydantic input schema, and handler method name.
  - Derived `TOOL_SCHEMAS` directly from `TOOL_REGISTRY` (no duplicate registries).
  - Updated `list_tools()` to advertise **only** the 21 bare, dot-free names (no duplicate aliases).
  - Added `normalize_tool_name()` so `AgentOSMCPServer.call_tool()` seamlessly accepts both bare names (`delegate_subtask`) and legacy dotted aliases (`agentos.delegate_subtask`) and dispatches both to the exact same handler with full argument validation, `FileOwnershipManager`, and cross-project enforcement preserved.
  - Kept MCP server name as `agentos` and kept `notifications/*` silent per JSON-RPC 2.0.
- **[test_mcp_tool_naming.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_mcp_tool_naming.py):** Added tests covering all 11 compatibility and security scenarios (bare names, regex, `<= 64` char prefixed length, uniqueness, callable handlers, JSON schemas, bare dispatch, legacy `agentos.*` dispatch, ownership/cross-project enforcement, stdio `initialize` + `tools/list`, and harmless tool invocation over stdio).

---

## 3. Complete Tool-Name Mapping (All 21 Verified Names)

Every prefixed name matches `^[a-zA-Z0-9_-]{1,64}$`. Maximum prefixed length: **34** characters (`mcp_agentos_submit_for_integration`).

| # | Legacy Name (Alias Only) | Bare Advertised Name (`tools/list`) | Antigravity Prefixed Name | Prefixed Length | Regex Valid |
| --- | --- | --- | --- | --- | --- |
| 1 | `agentos.delegate_subtask` | `delegate_subtask` | `mcp_agentos_delegate_subtask` | 28 | YES |
| 2 | `agentos.get_delegation_status` | `get_delegation_status` | `mcp_agentos_get_delegation_status` | 33 | YES |
| 3 | `agentos.get_delegation_result` | `get_delegation_result` | `mcp_agentos_get_delegation_result` | 33 | YES |
| 4 | `agentos.await_delegation` | `await_delegation` | `mcp_agentos_await_delegation` | 28 | YES |
| 5 | `agentos.cancel_delegation` | `cancel_delegation` | `mcp_agentos_cancel_delegation` | 29 | YES |
| 6 | `agentos.get_task_context` | `get_task_context` | `mcp_agentos_get_task_context` | 28 | YES |
| 7 | `agentos.get_project_context` | `get_project_context` | `mcp_agentos_get_project_context` | 31 | YES |
| 8 | `agentos.search_project_files` | `search_project_files` | `mcp_agentos_search_project_files` | 32 | YES |
| 9 | `agentos.get_api_contract` | `get_api_contract` | `mcp_agentos_get_api_contract` | 28 | YES |
| 10 | `agentos.submit_patch` | `submit_patch` | `mcp_agentos_submit_patch` | 24 | YES |
| 11 | `agentos.submit_test_result` | `submit_test_result` | `mcp_agentos_submit_test_result` | 30 | YES |
| 12 | `agentos.request_review` | `request_review` | `mcp_agentos_request_review` | 26 | YES |
| 13 | `agentos.inspect_diff` | `inspect_diff` | `mcp_agentos_inspect_diff` | 24 | YES |
| 14 | `agentos.submit_for_integration` | `submit_for_integration` | `mcp_agentos_submit_for_integration` | 34 | YES |
| 15 | `agentos.get_task_status` | `get_task_status` | `mcp_agentos_get_task_status` | 27 | YES |
| 16 | `agentos.get_worker_result` | `get_worker_result` | `mcp_agentos_get_worker_result` | 29 | YES |
| 17 | `agentos.get_graph_context` | `get_graph_context` | `mcp_agentos_get_graph_context` | 29 | YES |
| 18 | `agentos.get_memory` | `get_memory` | `mcp_agentos_get_memory` | 22 | YES |
| 19 | `agentos.propose_memory_update` | `propose_memory_update` | `mcp_agentos_propose_memory_update` | 33 | YES |
| 20 | `agentos.get_model_capabilities` | `get_model_capabilities` | `mcp_agentos_get_model_capabilities` | 34 | YES |
| 21 | `agentos.get_routing_decision` | `get_routing_decision` | `mcp_agentos_get_routing_decision` | 32 | YES |

---

## 4. Backwards Compatibility & Security Evidence

- **Bare & legacy dispatch:** Verified both `get_model_capabilities` and `agentos.get_model_capabilities`, `search_project_files` and `agentos.search_project_files`, `submit_patch` and `agentos.submit_patch`, `delegate_subtask` and `agentos.delegate_subtask`, and `get_task_context` / `agentos.get_task_context`.
- **No duplicate advertisements:** `tools/list` returns exactly **21** entries, all dot-free and unique.
- **Authorization unchanged:** `FileOwnershipManager` rejected out-of-scope `src/auth.py` patch proposals and cross-project workspace access on **both** bare `submit_patch` and legacy `agentos.submit_patch`.
- **Unknown names:** Still rejected with `isError=True` and `"Unknown MCP tool: ..."`.

---

## 5. Verification Results (After Wheel Rebuild & Reinstall)

- **Wheel build & install into `backend/.venv`:**
  - Built `agentos-0.1.0-py3-none-any.whl` (`186,626` bytes, SHA-256 `bf08bde1c3eb9f2714ad971d241ef494a8f127cbc4bc45f8a4612b68a8730471`).
  - Installed with `.venv/bin/pip install --no-deps --force-reinstall ...`; temporary build dirs cleaned up.
- **Ruff:** `ruff check app alembic/versions/f6a4b1c3d507_add_v3_eligibility_and_memory.py` → **`All checks passed!`**
- **Pytest:** `.venv/bin/pytest -q` → **`78 passed, 2 skipped, 9 warnings in 16.86s`** (skipped: opt-in `AGENTOS_REAL_M4_TEST=1` and `AGENTOS_REAL_M6_OLLAMA_TEST=1`).
- **Installed runtime stdio verification (run from `/tmp` with minimal `PATH`+`HOME` and `env.AGENTOS_DATABASE_URL`):**
  - Exact `~/.gemini/config/mcp_config.json` command: **PASS** — `protocolVersion: "2025-11-25"`, `21` bare tools, max prefixed length `34`, `notifications/initialized` silent, `get_model_capabilities` == `agentos.get_model_capabilities` (`ollama:gemma3:1b`, `isError=False`).
  - Installed `backend/.venv/bin/agentos mcp serve`: **PASS** — identical result (`21` bare tools, max prefixed length `34`, `bare == legacy == True`, `ollama:gemma3:1b`).

---

## 6. Environment Preservation

- Unrelated `Desktop/` untouched.
- SQLite databases, backups (`backend/agentos.db.bak.20261219T172136Z`), memory files, provider configs, and `FREE_ONLY` policy unchanged.
- No commits or pushes executed.

---

## 7. Next Step: Restart Antigravity to Verify Client-Side Tool Registration

Antigravity client-side success is **not** claimed yet. To complete the live application test:

1. **Fully quit and restart Antigravity** (or reload the `agentos` server via **Additional Options (...) > MCP Servers**).
2. Confirm `~/.gemini/antigravity/mcp/agentos/` populates with all **21** tool definitions (no `violates ^[a-zA-Z0-9_-]{1,64}$` errors in `~/Library/Logs/Antigravity/language_server.log`).
3. Re-run the live MCP acceptance prompt using Antigravity's connected tools:
   - `get_model_capabilities` (exposed as `mcp_agentos_get_model_capabilities`)
   - `delegate_subtask` (`mcp_agentos_delegate_subtask`) on a harmless documentation-only child task
   - `get_delegation_status` & `get_delegation_result`
   - Confirm task ID, `WorkerRun` ID, provider (`ollama:gemma3:1b`), and output without merging or bypassing approvals.
