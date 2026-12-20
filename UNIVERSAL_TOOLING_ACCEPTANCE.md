# Universal Tooling, Research, Reasoning & Delegation — Phase 3 Acceptance Report

**Date:** 2026-12-20
**Status:** **COMPLETE** (local-first; zero paid API calls; native TUI not started)
**Database revision:** `a7b5c2d4e608` (unchanged; 31 tables, `PRAGMA integrity_check == ok` read-only)
**Baseline commit:** `391973a` (working tree intentionally uncommitted pending user review; no push performed)

---

## 1. Sub-Milestones Delivered

### 3A — Universal Tool Fabric (`backend/app/tools/`)
- `schemas.py`: `ToolSpec`, `ToolCallContext`, `ToolInvocationResult`, `ToolPermissionClass` (7 classes), `DataSensitivity`, `ToolCostClass`, `ToolExecutionPath`, `CallerKind`, `ToolUsageSummary`.
- `registry.py`: single authoritative `ToolRegistry` with dynamic discovery, `export_tool_definitions()`, and `export_mcp_schemas()`.
- `policy.py`: `ToolPolicyEngine` enforcing credential isolation, unconditional `INFERENCE_WORKER` sandbox against `command_exec`/`file_mutation`, explicit approval gating, `FREE_ONLY` cost blocking (`PAID_METERED` / `UNKNOWN`), and per-task cost budgets.
- `broker.py`: `ToolResultNormalizer`, `ToolUsageTracker`, `ToolAuditService` (reusing `audit_logs`), `ToolExecutionService` (validation, TTL cache + invalidation, timeouts, bounded retries), and `ToolBroker` implementing all 3 execution paths:
  - **Path A (`native_tool_calling`):** verified `tool_calling is True` models only.
  - **Path B (`agentos_mediated_structured`):** Pydantic-validated `StructuredToolRequest` restricted to `allowed_tools`.
  - **Path C (`deterministic_retrieval`):** AgentOS executes tools directly and passes compact evidence packets without falsely claiming tool-calling support.

### 3B — Web Search, Browser Retrieval & Research Engine (`backend/app/research/`)
- `schemas.py`: 7 `ResearchType` modes, `SearchQuery`, `SearchResult`, `SearchResponse`, `PageRetrievalResult`, `ResearchClaim`, `SourceDisagreement`, `ResearchBrief`.
- `search.py`: `WebSearchProvider` ABC, `SearchProviderRegistry`, `WebSearchService` (multi-provider normalization, domain filtering, canonical URL dedup, TTL cache, `FREE_ONLY` cost gating), and real adapters reusing `CredentialManager`:
  - `TavilySearchProvider` (`POST https://api.tavily.com/search`)
  - `BraveSearchProvider` (`GET https://api.search.brave.com/res/v1/web/search`)
  - `ExaSearchProvider` (`POST https://api.exa.ai/search`)
  - Default `cost_class=ToolCostClass.UNKNOWN` (API key alone never implies free usage).
- `browser.py`: `PageRetriever` with SSRF protection (`validate_safe_url()` across DNS resolution + every redirect hop), loopback/private/link-local/metadata blocking, content-type allowlist, byte cap, HTML extraction (title, author, published date), content-hash dedup, TTL cache, and `detect_prompt_injections()`.
- `engine.py`: `ResearchEngine` implementing objective decomposition, search, page fetch, provenance-preserving claims (`page_extracted` vs `snippet_only`, `published_at` vs `retrieved_at`), conflict detection, weak-source flagging, and `register_research_tools()` (`web_search`, `fetch_webpage`, `run_research`).

### 3C — Shared Code Intelligence & Development Tooling
- `backend/app/tools/code_intel.py`: `CodeIntelligenceService` reusing LadybugDB `ProjectGraphStore`, `ProjectIndexer`, and `MarkdownMemoryStore` (11 `READ_ONLY` + `FREE_LOCAL` tools: `inspect_project_structure`, `search_symbols`, `lookup_symbol`, `module_imports`, `dependency_graph`, `call_graph`, `discover_related_tests`, `get_api_contracts`, `get_architecture_context`, `analyze_changed_files`, `get_historical_decisions`).
- `backend/app/tools/dev_tools.py`: `SharedDevToolService` (12 tools: `read_file`, `list_directory`, `search_code`, `git_status`, `git_diff`, `git_history`, `inspect_dependencies`, `run_tests`, `run_lint`, `run_format_check`, `submit_patch_proposal`, `request_code_review`) with `normalize_project_path(raw_path, project_root, allow_glob=False)`, secret/venv exclusions, and inference-worker shell prohibition.
- `backend/app/tools/mcp_bridge.py`: read-only catalog bridge preserving all **21 Antigravity-verified dot-free MCP tools** in `backend/app/mcp/server.py`.

### 3D — Reasoning Profiles, Hierarchical Roles, Context Packager & Optimizer (`backend/app/orchestration/`)
- `reasoning.py`: `QUICK`, `BALANCED` *(default)*, `DEEP`, `MAXIMUM` *(explicit opt-in required)* — all capped at `1` coding + `1` inference worker on 8 GB Mac and `$0.0` paid spend.
- `roles.py`: 9 roles (`chief_orchestrator`, `senior_architect`, `senior_implementation`, `senior_reviewer`, `research_worker`, `code_analysis_worker`, `documentation_worker`, `test_generation_worker`, `general_inference_worker`) + `IntelligentTaskAllocator` (never assigns autonomous file mutation to text-only small models; skips delegation when overhead exceeds savings).
- `context_packager.py`: `SeniorContextPackager` producing checksummed, priority-ordered, token-bounded `SeniorContextPackage` payloads.
- `optimizer.py`: `ResourceOptimizer` (research dedup, 8 GB memory headroom check, direct-vs-delegated benchmark).
- `facade.py`: `Phase3ServiceFacade` ready for the future Phase 4 interactive terminal UI.

---

## 2. Verification Results

| Check | Command | Result |
| --- | --- | --- |
| Ruff lint | `backend/.venv/bin/ruff check backend/app backend/alembic/env.py backend/alembic/versions/a7b5c2d4e608_add_provider_credentials.py` | **`All checks passed!`** |
| Full pytest suite | `cd backend && .venv/bin/pytest -q` | **`112 passed, 2 skipped in 18.25s`** (0 failures, 0 warnings) |
| Live DB read-only | `sqlite3` `file:backend/agentos.db?mode=ro` | `a7b5c2d4e608`, `31` tables, `PRAGMA integrity_check == ok` |
| Wheel build | `pip wheel --no-deps --wheel-dir /tmp/agentos_phase3_wheel ./backend` | `agentos-0.1.0-py3-none-any.whl` (`257,037` bytes, sha256 `2cdc81839ee98ba54cb8ddcf21033bc9abbf0301dd9aa47e51c51be536d12dd1`) |
| Installed runtime check (from `/tmp`) | `import app.tools, app.research, app.orchestration` + MCP catalog check | `INSTALLED_IMPORTS_OK: True`, `MCP_COUNT: 21`, `ALL_ANTIGRAVITY_VALID: True` |

---

## 3. Direct vs. Delegated Efficiency Benchmark (Deterministic Model)

| Task | Direct Senior Tokens | Delegated Senior Tokens | Worker Tokens | Overhead | Net Senior Saved | Beneficial? |
| --- | --- | --- | --- | --- | --- | --- |
| `doc_summary` | `4000` | `900` | `2200` | `400` | **`+2700`** | Yes — delegate |
| `tiny_lookup` | `150` | `100` | `200` | `300` | **`-250`** | No — execute directly |

---

## 4. Documentation Created
- `docs/tools/TOOL_REGISTRY.md`
- `docs/tools/WEB_SEARCH.md`
- `docs/tools/RESEARCH_ENGINE.md`
- `docs/tools/BROWSER_RETRIEVAL.md`
- `docs/tools/SECURITY.md`
- `docs/orchestration/DELEGATION.md`
- `docs/orchestration/REASONING_PROFILES.md`
- `docs/orchestration/RESOURCE_OPTIMISATION.md`

---

## 5. Honest Remaining Limitations
- **No live hosted search credentials configured locally:** `TavilySearchProvider`, `BraveSearchProvider`, and `ExaSearchProvider` are implemented and verified with `httpx.MockTransport` tests; live external search calls remain untested until the user connects keys via `agentos connect <provider>` and confirms eligible free quota.
- **No live hosted inference keys configured locally:** Inference adapters remain ready under `FREE_ONLY`.
- **Phase 1/2 carry-forward limits:** 1 senior coding agent + 1 inference worker default on the 8 GB Apple Silicon Mac; ACP cold-restart resume unsupported (context reconstruction used); Copilot shell `BLOCKED_BY_POLICY`; real cross-provider concurrency deferred.
- **Historical offline SQL:** Migrations starting at `c9d2a730f114` call `sa.inspect(bind)` in `--sql` mode; history intentionally preserved.
- **Phase 4 native TUI:** Not started in Phase 3; `Phase3ServiceFacade` is ready for it.
