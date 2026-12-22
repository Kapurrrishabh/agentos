> **Audit Provenance:** Role A — AI/ML & Multi-Agent Systems Architect | Subagent Conversation ID: `7aa1142e-9e7b-4c63-9b25-14316b60ee3f` | Source: `transcript_full.jsonl` line `77` (`52,998` chars recovered verbatim, zero findings omitted or modified) | Summary counts: 21 findings (A-01..A-21): 0 BLOCKER, 1 CRITICAL, 9 HIGH, 9 MEDIUM, 2 LOW. | Recovery status: Original parent inbox delivery was truncated (`<truncated 4262 bytes>` mid-`A-19`); full report recovered 100% verbatim from `transcript_full.jsonl`.

# Role A Audit Report — AI/ML & Multi-Agent Systems Architecture

**Target:** `/Users/rishabhkapur/Desktop/agentos` (current working tree, `HEAD=39acf93` + uncommitted Phase 4/4.5 working-tree changes)  
**Scope:** Independent, audit-only production-readiness review (read-only; no files modified)  
**Auditor:** Role A — AI/ML and Multi-Agent Systems Architect

---

## Executive Summary

AgentOS demonstrates solid architectural ambition (layered `SeniorAgentInterface` / `InferenceProvider` separation, fail-closed `FREE_ONLY` eligibility engine, diff-hash approval gates, SQLite-backed task DAG, outbox pattern for memory projections). However, it is **NOT production-ready** due to several concrete correctness bugs in usage persistence, session continuation, restart recovery, context budgeting, quality validation, capability reporting, workspace hygiene, and workflow routing.

- **Critical / High Findings:** 10 (`A-01` through `A-10`)
- **Medium Findings:** 9 (`A-11` through `A-19`)
- **Low Findings:** 2 (`A-20` through `A-21`)
- **Phase 4.5 Verifications:** All 5 independently verified (**CONFIRMED** with exact `file:line` root causes).

---

## Independent Verification of Phase 4.5 Findings

| # | Phase 4.5 Item | Status | Exact Root Cause (`file:line`) |
|---|---|---|---|
| **#1** | `.agentos/` dirty merge | **CONFIRMED** | `MarkdownMemoryStore.initialize()` (`backend/app/memory/markdown_store.py:80-118`) and `ProjectGraphStore.__init__()` (`backend/app/memory/graph_store.py:63-72, 95-102`) unconditionally create/write files under `<project_root>/.agentos/` with no `.gitignore` check or management. `GitIntegrationManager.apply_merge()` (`backend/app/workspaces/integration.py:441-446`) runs `git status --porcelain` and raises `GitIntegrationError("Target repository has uncommitted changes; refusing to merge onto dirty working tree.")`. Corroborated by `PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md:90-91, 131`. |
| **#3** | `rehydrate_from_db` worker ID mismatch | **CONFIRMED** | `WorkforceManager.create_worker()` (`backend/app/workforce/manager.py:210`) assigns an ephemeral `worker_id = f"W-{uuid.uuid4().hex[:8]}"` and never persists it to SQLite (`Session` has no `worker_id` column). `WorkforceManager.rehydrate_from_db()` (`backend/app/workforce/manager.py:391`) synthesizes `wid = f"W-{srow.id[:8]}"` from the session UUID instead, breaking identity across restarts (e.g., `W-c27acbe1` → `W-53d2336a`). Compounded by `AgentOSTerminal.render_banner()` (`backend/app/tui/shell.py:225-226`) counting all rehydrated workers as `active`. |
| **#4** | Rehydrated Ollama classified as coding agent | **CONFIRMED** | `WorkforceManager._ensure_provider()` (`backend/app/workforce/manager.py:146-163`) inserts `Provider` rows with default empty `capabilities_json={}` instead of `{"category": "inference"}` (unlike `InferenceModelRegistry` at `backend/app/inference/registry.py:88`). `AgentOSTerminal.render_banner()` (`backend/app/tui/shell.py:195-204`) and `/providers` (`backend/app/tui/shell.py:466-472`) classify every provider where `(p.capabilities_json or {}).get("category") != "inference"` as `"coding"`, misclassifying `ollama` under `Coding Agents`. |
| **#6** | Codex `usage_json` empty *(§8 item 5 in acceptance doc)* | **CONFIRMED** | **Triple root cause:** (1) Primary: `backend/app/tui/shell.py:388` writes `usage_json=res.usage if isinstance(res.usage, dict) else {}` (and line `395` repeats this for `worker.usage`), but `ProviderExecutionResult.usage` is typed as `ProviderUsage | None` (`backend/app/models/provider.py:149`) — **never** a `dict` — so `isinstance(res.usage, dict)` is always `False`, guaranteeing `{}` on every `/run real` turn. (2) Secondary: `TaskDispatchService.dispatch()` (`backend/app/services/task_dispatch_service.py:486-494`) never assigns `turn.usage_json` at all. (3) Tertiary: `CodexSDKProvider.send_message()` (`backend/app/providers/codex/adapter.py:228-242`) serializes `usage_value=str(usage_value)` (Python repr, not JSON) and unconditionally sets `quota_confidence=QuotaConfidence.OBSERVED` even when `usage_payload is None`. Note: installed `openai_codex` `0.179.0` *does* define `ThreadTokenUsageUpdatedNotification.token_usage` (alias `tokenUsage`) and `usage: TokenUsageBreakdown | None`. |
| **#9** | Provider limits / quality validation weaknesses | **CONFIRMED** | `WorkerOutputValidator.validate()` (`backend/app/delegation/quality.py:115-186`) uses naive case-insensitive substring matching for `required_terms`, a 4-string refusal list, a `len(normalized) < 12` stub for `acceptance_criteria`, and shallow top-level JSON type checks. Coding agent adapters assert `CapabilityState.VERIFIED` solely from binary/SDK presence (`codex/adapter.py:83-113`, `antigravity/adapter.py:95-119`, `copilot/adapter.py:80-104`) and hardcode `available_slots=max(0, 2 - active)`. Hosted inference adapters declare `tool_calling=None` yet unconditionally forward `tools` in requests. |

---

## Detailed Findings

### A-01 — Codex & Senior Agent Token Usage Silently Dropped (`usage_json == {}`)
- **Role:** Role A
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/tui/shell.py:382-396` (`_run_real_coding_turn`)
  - `backend/app/services/task_dispatch_service.py:486-494` (`dispatch`)
  - `backend/app/providers/codex/adapter.py:228-242` (`send_message`)
  - `backend/app/models/provider.py:108-115, 149` (`ProviderUsage`, `ProviderExecutionResult`)
- **Description:** Real coding agent token usage is never persisted in structured form. `shell.py:388,395` guards with `isinstance(res.usage, dict)` against a Pydantic `ProviderUsage` model, silently coercing every turn to `{}`. `TaskDispatchService.dispatch()` omits `turn.usage_json` completely. `CodexSDKProvider.send_message()` converts `usage_payload` with `str(usage_value)` instead of JSON and claims `QuotaConfidence.OBSERVED` even when `usage_payload` is `None`.
- **Evidence / reproduction:** Calling `CodexSDKProvider.send_message()` returns `ProviderExecutionResult(usage=ProviderUsage(...))`; `isinstance(res.usage, dict)` is unconditionally `False`. Confirmed live in `PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md:135`.
- **Expected vs observed:** Expected structured JSON usage (`prompt_tokens`, `completion_tokens`, `total_tokens`, `usage_source`, `quota_confidence`) with `QuotaConfidence.UNKNOWN` when absent. Observed `{}` in `provider_turns.usage_json` and `worker.usage`, and `OBSERVED` claimed even when `usage_payload is None`.
- **Impact:** Complete blindness into senior-agent token consumption, cost attribution, and quota tracking across `/usage`, `/cost`, and audit trails.
- **Recommended remediation:** Serialize `res.usage.model_dump(mode="json")` (with structured `token_usage` dict parsed from SDK model, never `str(repr)`) in both `shell.py` and `task_dispatch_service.py`. Set `quota_confidence=QuotaConfidence.UNKNOWN` whenever `usage_payload is None`.
- **Dependencies:** `ProviderUsage` schema, `CodexSDKProvider`, `TaskDispatchService`, `AgentOSTerminal`.
- **Concrete acceptance criteria:** A real or mocked Codex turn emitting `thread/tokenUsage/updated` persists valid JSON dict containing numeric token counts in `ProviderTurn.usage_json` via both `shell._run_real_coding_turn` and `TaskDispatchService.dispatch`; a turn with no usage notification records `quota_confidence="UNKNOWN"` and `usage_value=None`.

---

### A-02 — `/resume` Session Continuation Path Is Broken at Runtime
- **Role:** Role A
- **Severity:** CRITICAL
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/tui/shell.py:630-645` (`_handle_slash`, `/resume`)
  - `backend/app/services/session_service.py:100-188` (`SessionService.continue_session`)
- **Description:** In `shell.py:638-642`, `/resume <session-id>` calls `cont = SessionService(self.db).continue_session(arg)` synchronously without `asyncio.run(...)`, omits the required keyword-only arguments `backend` and `cwd`, and subscripts the returned `SessionContinuationRecord` Pydantic model as a dict (`cont['continuation_mode']`, `cont['session_id']` — and the field is actually named `agentos_session_id`).
- **Evidence / reproduction:** Executing `/resume <existing-session-id>` when `DAGScheduler.resume()` raises `ValueError` immediately hits `TypeError: SessionService.continue_session() missing 2 required keyword-only arguments: 'backend' and 'cwd'`.
- **Expected vs observed:** Expected graceful async native resume or context-reconstructed continuation with honest mode reporting. Observed guaranteed `TypeError` caught and printed as a red error string.
- **Impact:** Interactive session continuation/recovery via `/resume` is completely non-functional.
- **Recommended remediation:** Resolve the provider backend from the session's `Provider` row and workspace `cwd`, invoke `asyncio.run(SessionService(self.db).continue_session(...))`, and read `cont.continuation_mode` / `cont.agentos_session_id` attributes.
- **Dependencies:** `ProviderManager` (see `A-06`), `SessionService`, `AgentOSTerminal`.
- **Concrete acceptance criteria:** Automated test exercising `/resume <session_id>` with a mock `AgentProvider` succeeds for both `native_resume` and `context_reconstructed` paths and prints the new session ID and continuation mode.

---

### A-03 — `WorkerOutputValidator` Uses Weak Substring/Length Heuristics With No Semantic or Criteria Verification
- **Role:** Role A
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/delegation/quality.py:21-26, 42-56, 58-82, 115-186`
  - `backend/app/delegation/service.py:495-505`
- **Description:**
  1. `required_terms` (`quality.py:165-173`) checks only case-insensitive substring presence (`t.lower() not in searchable`). A wrong, contradicted, or refusal output mentioning the keywords passes.
  2. `acceptance_criteria` (`quality.py:175-176`) checks only `len(normalized) < 12 and parsed_obj is None`; individual criteria are never evaluated.
  3. `REFUSAL_MARKERS` (`quality.py:21-26`) contains only 4 exact phrases, easily missed by paraphrased refusals.
  4. `expected_output_schema` (`quality.py:144-163`) checks only top-level `required` keys and shallow primitive types; unknown type names return `True` (`quality.py:55`), and nested objects, array `items`, `enum`, bounds, and `additionalProperties` are ignored.
  5. `extract_json_object` (`quality.py:70-74`) greedily slices from first `{` to last `}`, corrupting extraction when multiple objects appear in prose.
  6. `should_escalate_before_execution` (`quality.py:88-113`) omits `"security_implementation"` (emitted by `_classify_objective` at `orchestrator.py:67`) and ignores `risk="high"`.
- **Evidence / reproduction:** `validate("I cannot modify subtract, divide, or ZeroDivisionError.", acceptance_criteria=["tests pass"], required_terms=["subtract", "divide", "ZeroDivisionError"], context_provided=True)` returns `passed=True, requires_escalation=False`.
- **Expected vs observed:** Expected schema-compliant JSON Schema validation, explicit refusal detection, per-criterion verification (or honest labeling as heuristic-only), and executable verification for code/test tasks. Observed trivial false passes accepted as `COMPLETED`.
- **Impact:** Hallucinated or broken inference-worker outputs are marked `COMPLETED` and fed to senior agents as trusted `artifact_ready` results.
- **Recommended remediation:** Use full `jsonschema` validation for `expected_output_schema`; require external tool verification (`pytest`/AST parse/lint) for code/test tasks; check `security_implementation` / `risk == "high"` in pre-execution escalation; explicitly label heuristic checks as `syntax_only` rather than semantic verification.
- **Dependencies:** `jsonschema` (optional or existing dep), `DelegationService`.
- **Concrete acceptance criteria:** Refusal text containing `required_terms` fails validation; nested invalid JSON fails schema validation; `"security_implementation"` triggers pre-execution escalation; unverified criteria never report semantic pass.

---

### A-04 — Workspace Pollution: `.agentos/` Written Directly Into Target Repos Without `.gitignore` Management
- **Role:** Role A
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/memory/markdown_store.py:80-118` (`MarkdownMemoryStore.initialize`)
  - `backend/app/memory/graph_store.py:63-72, 95-102` (`ProjectGraphStore.__init__`, `_write_metadata`)
  - `backend/app/workspaces/integration.py:441-446` (`apply_merge`)
- **Description:** `MarkdownMemoryStore.initialize()` writes `.agentos/memory/*` and `.agentos/rules/*` inside `<project_root>`, and `ProjectGraphStore.__init__()` creates `.agentos/graph/project.lbdb` and rewrites `metadata.json` even on read-only queries (`query_*`). Neither checks or updates `.gitignore` or excludes `.agentos/` from clean-tree checks, nor writes to external app state dir.
- **Evidence / reproduction:** Calling `apply()` on a clean repo after `/run real` fails with `Target repository has uncommitted changes; refusing to merge onto dirty working tree.` (`PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md:90`).
- **Expected vs observed:** Expected AgentOS runtime artifacts never to dirty the user's Git repository or block approved merges. Observed `.agentos/` blocks `apply()` until manually moved or ignored.
- **Impact:** Breaks the end-to-end `/plan → /run real → /approve → /apply` workflow on any repository lacking `.agentos/` in `.gitignore`.
- **Recommended remediation:** Store mutable graph/context/runtime state under AgentOS app-data dir (`~/.agentos/projects/<project_id>/`) OR prompt/add `.agentos/` to `.git/info/exclude` (without mutating tracked `.gitignore`) and avoid creating files on read-only `ProjectGraphStore` queries.
- **Dependencies:** `ProjectGraphStore`, `MarkdownMemoryStore`, `GitIntegrationManager`.
- **Concrete acceptance criteria:** Running `/run real → /approve → /apply` on a fresh Git repo with no `.gitignore` merges cleanly with zero untracked `.agentos/` files blocking `git status --porcelain`.

---

### A-05 — Restart Recovery Identity Loss & Provider Category Misclassification
- **Role:** Role A
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/workforce/manager.py:127-163, 210, 299-312, 359-411`
  - `backend/app/tui/shell.py:195-204, 225-226, 466-472`
  - `backend/app/services/task_dispatch_service.py:205`
- **Description:**
  1. `worker_id` is ephemeral (`W-{uuid4().hex[:8]}` at `manager.py:210`) and never persisted; `rehydrate_from_db()` (`manager.py:391`) invents `W-{srow.id[:8]}` and loses `model_id`, `write_paths`, `permissions`, `usage`, and prior `history`.
  2. `_ensure_provider()` (`manager.py:146-163`) omits `capabilities_json={"category": "inference"}`, causing `ollama` to be displayed under `Coding Agents` in banner (`shell.py:198`) and `/providers` (`shell.py:469`).
  3. `_ensure_agent()` (`manager.py:138`) writes a `str` (`ROLE_TIER[role]`) into `Agent.capability_profile`, whereas `task_dispatch_service.py:205` writes a `dict` (`{}`), corrupting column type consistency.
  4. `render_banner()` (`shell.py:225-226`) reports `active={len(list_workers())}` (all workers including `completed`/`cancelled`/`closed`), contradicting `/team` (`shell.py:726`), which filters `status in {"assigned", "running"}`.
  5. Overlap detection (`manager.py:299-312`) only scans in-memory `self._workers`, missing active workers in other processes.
- **Evidence / reproduction:** Directly observed in `PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md:133-134` (`W-c27acbe1` became `W-53d2336a`; `ollama` listed under `Coding Agents`).
- **Expected vs observed:** Stable persisted worker IDs, accurate provider category labels, uniform `Agent.capability_profile` JSON schema, and accurate active worker count. Observed broken identity, misclassified providers, and inflated active count after restart.
- **Impact:** Breaks CLI scripts/operators referencing worker IDs across restarts, misleads operators on provider capabilities, and weakens cross-process write-overlap safety.
- **Recommended remediation:** Persist `worker_id`, `model_id`, `write_paths`, `permissions`, and `usage` in SQLite (e.g., `workers` table or `Session` metadata column); require explicit `category` when creating `Provider` rows (or infer from known inference provider list); store `capability_profile={"tier": ROLE_TIER[role]}`; filter banner `active` count to `{"assigned", "running"}`.
- **Dependencies:** Alembic migration for `workers` / `sessions`, `WorkforceManager`, `AgentOSTerminal`.
- **Concrete acceptance criteria:** Worker created before restart has identical `worker_id`, `model_id`, `write_paths`, and `usage` after restart; `ollama` appears strictly under `Inference Workers` / `inference`; banner `active` matches `/team` `active`.

---

### A-06 — `ProviderManager.get()` Returns Stateless New Instances, Losing Live Session Handles
- **Role:** Role A
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/providers/manager.py:8-16`
  - `backend/app/providers/codex/adapter.py:27-28, 171-184`
  - `backend/app/providers/antigravity/adapter.py:32, 172-184`
  - `backend/app/providers/copilot/adapter.py:31, 169-181`
- **Description:** `ProviderManager.get(provider_type)` instantiates a brand-new adapter object on every call. All live subprocess transports (`_transports`) and Codex thread handles (`_threads`, `_turns`) live in instance dicts. Any caller obtaining an adapter through `ProviderManager().get(...)` outside `TaskDispatchService._adapters` cannot resume, send messages to, cancel, or inspect live sessions.
- **Evidence / reproduction:** `pm.get("antigravity") is pm.get("antigravity")` is `False`. Calling `resume_session()` or `send_message()` on a newly returned instance raises `ACPError("Antigravity process is not attached")` / `RuntimeError("Codex thread not found")`.
- **Expected vs observed:** Expected adapter registry/cache or explicit lifecycle-owning pool for live sessions. Observed guaranteed handle loss across `ProviderManager.get()` calls.
- **Impact:** Prevents shared session management across CLI/TUI `/resume`, `/cancel`, and multi-step orchestration.
- **Recommended remediation:** Make `ProviderManager` cache singleton adapter instances per `provider_type` (with explicit `close_all()` shutdown) or inject a shared `ProviderRegistry` into all services.
- **Dependencies:** `ProviderManager`, `TaskDispatchService`, `SessionService`, `AgentOSTerminal`.
- **Concrete acceptance criteria:** Same adapter instance returned for repeated `get(provider_type)` calls on a manager; `send_message`/`cancel_session` succeeds from a second service referencing the same manager.

---

### A-07 — `WorkflowEngine` Keyword Heuristics Misroute Objectives & Bypass Security Workflows
- **Role:** Role A
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/workforce/orchestrator.py:40-60` (`_select_workflow_id`)
  - `backend/app/workforce/orchestrator.py:63-107` (`_classify_objective`)
  - `backend/app/workforce/workflows.py:350-386` (`propose_custom_workflow`)
- **Description:** Both `_select_workflow_id()` and `_classify_objective()` perform naive unanchored substring matching (`"tok" in low`) in brittle `if` order:
  - `"Build prefix parser"` → `"fix"` in `"prefix"` → **`bug_investigation_repair`** (`orchestrator.py:42`)
  - `"Security fix for SSRF"` → `"fix"` matches line 42 before `"security"` at lines 44/58 → **`bug_investigation_repair`** (bypasses `security_review`!)
  - `"Add error handling to auth module"` → `"error"` matches line 42 → **`bug_investigation_repair`** instead of `feature_development`
  - `"Update attestations"` / `"Latest news"` → `"test"` in `"attestations"`/`"latest"` → **`test_generation_coverage`** (`orchestrator.py:52`)
  - `"Dockerize app"` → `"doc"` in `"dockerize"` → **`documentation_generation`** (`orchestrator.py:54`)
  - `"author bio page"` → `"auth"` in `"author"` → **`security_implementation`** (`orchestrator.py:65`)
  - `"Document the release changelog"` → `"doc"` matches line 54 before `"release"` at line 56
  - `_select_workflow_id()` and `_classify_objective()` are independent and frequently disagree (e.g., `"Build auth feature"` → `workflow_id="feature_development"` with `task_type="security_implementation"`).
  - Additionally, `propose_custom_workflow()` (`workflows.py:350-386`) ignores the prompt structure and always returns the same hardcoded 3-step template (`analyze → execute → review`).
- **Evidence / reproduction:** Direct inspection of lines `40-107`; zero regex word boundaries (`\b`), priority puts `"fix"` above `"security"`.
- **Expected vs observed:** Expected word-boundary matching, unified classification + workflow selection with security precedence, and optional user/model-assisted disambiguation. Observed routine misrouting on common English words and silent downgrade of security tasks.
- **Impact:** Security fixes miss security review gates; ordinary feature tasks receive wrong DAGs and roles.
- **Recommended remediation:** Replace bare substring checks with word-boundary regexes (or structured classifier with deterministic fallback); unify `_select_workflow_id` and `_classify_objective` into one consistent classifier; prioritize security workflows ahead of generic `"fix"`; expose selected workflow for user confirmation before instantiating tasks.
- **Dependencies:** `ChiefOrchestrator`, `WorkflowEngine`.
- **Concrete acceptance criteria:** Unit test matrix covering `"Build prefix parser"`, `"Security fix for SSRF"`, `"Add error handling"`, `"Latest news"`, `"Dockerize app"`, `"author bio"`, and `"Document the release changelog"` routes every case accurately with zero substring false positives.

---

### A-08 — `ParallelWorkforceRunner.run_dag()` Silently Drops Backpressured Tasks & Lacks Resource Cleanup
- **Role:** Role A
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/workforce/parallel.py:127-142, 160-282`
  - `backend/app/workforce/resources.py:64-82, 227-232`
- **Description:**
  1. **Silent exit on backpressure (`parallel.py:230-232`):** When `pending` tasks are ready but `AdaptiveResourceManager.admit()` denies all of them (e.g., critical memory pressure) while `_active_handles` is empty, `run_dag()` breaks out of the loop and returns a partial report with no error and remaining tasks left unexecuted.
  2. **Evicted Ollama models never unloaded (`parallel.py:191-200`, `resources.py:227-232`):** `admit()` clears `self._loaded_ollama` and returns `unload_ollama_models`, but `run_dag()` discards `admission.unload_ollama_models` and never calls `OllamaInferenceProvider.unload_model()`.
  3. **macOS memory probe flaw (`resources.py:64-82`):** `default_free_memory_mb()` reads only `Pages free:` (ignoring `Pages inactive`/`speculative`/`purgeable`) and hardcodes `16384` byte pages (wrong on Intel Macs with 4 KB pages). On 8 GB Apple Silicon Macs this causes chronic false-positive critical memory pressure (`59–151 MB free` observed in Phase 4.5 §7). Returns `None` on Linux (no `/proc/meminfo` fallback).
  4. **Ignored outputs & unguarded retries (`parallel.py:127-142`):** `await executor(task)` return value is discarded; `max_retries` retries immediately with zero backoff and retries non-retryable errors (`ValueError`, `PermissionError`, `TypeError`).
  5. **N+1 DB polling (`parallel.py:162-187`):** Queries all tasks and per-task dependencies every `10 ms` (`poll_interval_seconds=0.01`).
- **Evidence / reproduction:** Calling `run_dag()` with a `memory_probe` returning `100.0` MB (`< min_free_memory_mb=512`) for a `LOCAL_OLLAMA` task exits immediately with `completed_task_ids=[]`, `failed_task_ids=[]`, `deferred_due_to_resources=[task_id]`.
- **Expected vs observed:** Expected explicit backpressure wait/timeout or error status, actual Ollama unloading when evicted, accurate cross-platform available RAM measurement, and backoff/classification on retries. Observed silent incomplete DAG exit and unused eviction list.
- **Impact:** Under low RAM (common on 8 GB target hardware), DAGs silently abort without completing or failing tasks; Ollama RAM isn't actually freed on model switch.
- **Recommended remediation:** Add bounded wait/backoff before returning a `backpressure_timeout` status (never silent break); wire `unload_ollama_models` callback into `run_dag()`; parse page size dynamically from `vm_stat` header and include reclaimable inactive pages (plus `/proc/meminfo` for Linux); respect retryable error classification + exponential backoff.
- **Dependencies:** `ParallelWorkforceRunner`, `AdaptiveResourceManager`, `OllamaInferenceProvider`.
- **Concrete acceptance criteria:** Test with transient low-memory probe waits and executes once memory recovers; persistent low memory marks report/error explicitly; eviction triggers `unload_model` callback.

---

### A-09 — Hosted Inference Adapters Unconditionally Forward `tools` When `tool_calling` Is Unverified
- **Role:** Role A
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/inference/providers/groq/adapter.py:139, 215-226`
  - `backend/app/inference/providers/gemini/adapter.py:155, 214-226`
  - `backend/app/inference/providers/cloudflare/adapter.py:146-149, 158`
  - `backend/app/inference/providers/openrouter/adapter.py:141-144, 186`
  - `backend/app/inference/providers/nvidia_nim/adapter.py:134-137, 146`
  - `backend/app/inference/providers/sambanova/adapter.py:133-136, 143`
  - `backend/app/inference/providers/ollama/adapter.py:215-225, 309-356`
  - `backend/app/inference/worker_pool.py:95-150`
- **Description:** All 6 hosted adapters leave `tool_calling=None` during discovery yet unconditionally serialize `tools` into outgoing API payloads in both `generate()` and `stream()` without checking capabilities. `OllamaInferenceProvider` checks `if caps.tool_calling is False` in `generate()` (lines `215-225`), but omits the check when `tool_calling is None` and completely skips it in `stream()` (lines `309-356`). Meanwhile, `InferenceWorkerPool.execute_routed()` (`worker_pool.py:95-143`) accepts `tools` and `response_format` parameters without adding them to `requirement.required_capabilities`, allowing requests with tools to route to models lacking tool-calling support.
- **Evidence / reproduction:** Calling `execute_routed(requirement=RoutingRequirement(task_type="small_worker"), messages=..., tools=[some_tool])` routes to any model regardless of `tool_calling` capability and sends raw `tools` payload upstream.
- **Expected vs observed:** Expected fail-closed gating when `tools` or `response_format` are supplied (route only to compatible models, or explicitly raise `unsupported_capability`). Observed upstream HTTP 400 errors or silently ignored tool schemas.
- **Impact:** Runtime failures on hosted/local models that don't support native tool calling, wasting retries and fallback slots.
- **Recommended remediation:** Auto-inject `"tool_calling"` / `"structured_output"` into `requirement.required_capabilities` inside `InferenceWorkerPool.execute_routed()` when `tools` / `response_format` are passed; guard `stream()` identically to `generate()` in all adapters; map upstream unsupported-tool 400 errors to `retryable=False, code="unsupported_capability"`.
- **Dependencies:** `InferenceWorkerPool`, all `app/inference/providers/*` adapters.
- **Concrete acceptance criteria:** Passing `tools=[...]` to `execute_routed()` never selects a model with `tool_calling=False` (or `None` when strict); Ollama `stream()` raises `unsupported_capability` for non-tool models.

---

### A-10 — `AgentOSTerminal._run_real_coding_turn()` Bypasses State Machine & Permission Resolver
- **Role:** Role A
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/tui/shell.py:349-403`
- **Description:**
  1. `adapter.create_session(...)` (`shell.py:351-357`) passes `"permission_mode"` (which none of `CodexSDKProvider`, `AntigravityACPProvider`, or `CopilotACPProvider` read!) and **omits** `"approval_resolver"`. Consequently, `ACPTransport` permission requests on Antigravity/Copilot have no AgentOS approval resolver wired when run via `/run real`.
  2. Lines `398-402` directly mutate `target_task.status = TaskStatus.COMPLETED.value` (or `VERIFYING`), completely bypassing `transition_task()` state machine guards.
  3. Line `391` calls `ws_service.checkpoint_successful_changes(workspace)` unconditionally without checking `res.exit_code` or verifying that changes exist / pass checks first.
  4. Line `388, 395` drops `res.usage` (see `A-01`).
- **Evidence / reproduction:** Direct inspection of `backend/app/tui/shell.py:349-403` and grep for `permission_mode` across `backend/app/providers/`.
- **Expected vs observed:** Expected `/run real` to reuse `TaskDispatchService` with full `approval_resolver`, `transition_task()` validation, and honest exit-code checks. Observed duplicated ad-hoc execution path bypassing core governance.
- **Impact:** Governance drift between `TaskDispatchService` and interactive `/run real`; ACP `allow_once` permissions fail or behave inconsistently.
- **Recommended remediation:** Route `_run_real_coding_turn()` through `TaskDispatchService` (or pass `approval_resolver`, call `transition_task()`, and check `res.exit_code` before checkpointing).
- **Dependencies:** `AgentOSTerminal`, `TaskDispatchService`, `ACPTransport`.
- **Concrete acceptance criteria:** `/run real` invokes `transition_task()` for every status change, wires `approval_resolver` into ACP sessions, and never marks failed subprocess runs as `checkpoint_successful_changes`.

---

### A-11 — Contradictory & Inflated Provider Capability Declarations
- **Role:** Role A
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/providers/antigravity/adapter.py:94-138, 146`
  - `backend/app/providers/copilot/adapter.py:79-124, 132, 230-235`
  - `backend/app/providers/codex/adapter.py:82-134, 142`
- **Description:**
  - `AntigravityACPProvider`: `supports_resume=True` (`:125`) contradicts `capability_matrix.session_resume=CapabilityState.UNSUPPORTED` (`:112`) and `supports_cold_resume=False` (`:132`).
  - `CopilotACPProvider`: `supports_resume=True` (`:110`) contradicts `capability_matrix.session_resume=CapabilityState.UNSUPPORTED` (`:97`) and `supports_cold_resume=False` (`:117`).
  - `CopilotACPProvider`: `supports_usage=True` (`:113`) contradicts `capability_matrix.usage_reporting=CapabilityState.UNKNOWN` (`:93`) and `get_usage()` returning `usage_source="not-available-from-provider-api"` (`:230-235`).
  - All three adapters report `CapabilityState.VERIFIED` for major capabilities (`file_read`, `file_write`, `tool_calling`, `sandbox_controls`, `context_window_tokens=258400`, etc.) solely from `self.executable is not None` or `self._load_sdk() is not None` rather than live probe verification.
  - All three hardcode `available_slots=max(0, 2 - len(...))`.
- **Evidence / reproduction:** Calling `get_capabilities()` and `get_capability_matrix()` on each adapter reveals direct boolean vs enum contradictions.
- **Expected vs observed:** Expected single source of truth deriving legacy booleans from `capability_matrix`, marking unprobed capabilities `SUPPORTED_UNTESTED`, and documenting configured concurrency limits. Observed conflicting flags and presence-based `VERIFIED` claims.
- **Impact:** Misleads routing decisions and operator displays into assuming unverified/unsupported capabilities exist.
- **Recommended remediation:** Derive `ProviderCapabilities` booleans directly from `CodingAgentCapabilityMatrix`; downgrade unprobed states to `SUPPORTED_UNTESTED` unless backed by timestamped probe evidence; read `available_slots` from config/DB `concurrency_limit`.
- **Dependencies:** `AgentProvider`, all 3 senior coding adapters.
- **Concrete acceptance criteria:** Zero contradictions between `ProviderCapabilities` booleans and `capability_matrix` states in unit tests across all three adapters.

---

### A-12 — `CodexSDKProvider` Incomplete Adapter Surface & Event Truncation
- **Role:** Role A
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/providers/codex/adapter.py:20, 175-179, 195-199, 252-255`
  - `backend/app/providers/events.py:87`
- **Description:**
  1. `get_events()` (`codex/adapter.py:252-255`) is a dead no-op stub returning `None` (not an async generator).
  2. `resume_session()` (`codex/adapter.py:176`) sets `agentos_session_id=provider_session_id`, conflating AgentOS and provider session identities.
  3. Event capture caps at `MAX_CAPTURED_TURN_EVENTS = 128` (`:20, :195`) and slices payload summaries to 512 chars (`:196`) without logging a truncation marker event.
  4. `normalize_provider_event()` (`events.py:87`) maps *every* unrecognized event type to `NormalizedAgentEventType.TEXT_DELTA`, disguising unknown error/tool/lifecycle events as streaming text.
- **Evidence / reproduction:** Direct inspection of cited lines.
- **Expected vs observed:** Expected async generator or `NotImplementedError`, distinct AgentOS session ID preserved, truncation marker when capped, and explicit `UNKNOWN` normalized event type. Observed silent loss/misclassification.
- **Impact:** Audit completeness degraded on long Codex turns; unknown provider errors appear as text deltas.
- **Recommended remediation:** Implement or clearly document `get_events()`; preserve `agentos_session_id` mapping on `CodexSDKProvider`; append a `events_truncated` sentinel when hitting `MAX_CAPTURED_TURN_EVENTS`; add `NormalizedAgentEventType.UNKNOWN` fallback in `events.py`.
- **Dependencies:** `CodexSDKProvider`, `events.py`, `NormalizedAgentEventType`.
- **Concrete acceptance criteria:** Unknown event string normalizes to `UNKNOWN` (not `TEXT_DELTA`); long turns (>128 events) emit a truncation indicator event.

---

### A-13 — Context Budgeting Enforced Only on `supplied_context` With Crude `len // 4` Token Estimate
- **Role:** Role A
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/delegation/service.py:268-324, 423-446`
  - `backend/app/memory/session_bootstrap.py:111-125, 167`
  - `backend/app/inference/context_manager.py:34, 60-78, 136-143`
  - `backend/app/orchestration/context_packager.py:11-12`
- **Description:**
  1. In `DelegationService._build_worker_context()` (`service.py:268-324`), `char_budget` only truncates `supplied_context` (lines `313-316`). `parent_task`, `child_task`, `rules`, `project_summary`, `graph_context`, and `relevant_files` (falling back to `ContextManager` excerpts of up to 4,000 chars each) are unbounded.
  2. In `SessionBootstrapEngine.build_bundle()` (`session_bootstrap.py:111-125`), `used` ignores `graph_context`, `file_ownership`, `api_contracts`, and JSON framing overhead; core fields (`global_rules`, `security_constraints`, `provider_rules`, `project_summary`, `task_memory`, `acceptance_criteria`) are never trimmed even if larger than `char_budget`.
  3. All three estimators use `len(text) // 4`, which underestimates token counts on dense code/JSON/symbols (often 1.5–2.5 chars/token), risking context-window overflow.
  4. `ContextManager._seen_request_hashes` (`context_manager.py:34, 136-140`) is an unbounded in-memory set with no eviction (memory leak in long-lived processes).
  5. `ContextManager.get_repository_summary()` (`context_manager.py:60-78`) runs `repo.rglob("*")` every call, doesn't skip `.agentos`, `node_modules`, `build`, `dist`, `.pytest_cache`, and takes the first 40 alphabetical paths.
- **Evidence / reproduction:** Direct inspection of cited lines.
- **Expected vs observed:** Expected strict final serialized payload token check with compression/truncation loop and safety margin, bounded dedup cache, and ignored build/agent dirs. Observed silent budget overruns and potential `NoEligibleModelError` or upstream context errors.
- **Impact:** Local small-context models (e.g., 2K–4K Ollama models) can receive oversized prompts or fail routing without graceful compression.
- **Recommended remediation:** Use conservative token heuristic (e.g., `chars / 3` for code/JSON or optional `tiktoken`); enforce total budget against final serialized JSON (trimming lowest-priority sections); bound `_seen_request_hashes` with LRU/TTL; reuse `IGNORED_PARTS` from `memory/indexer.py` in `get_repository_summary()`.
- **Dependencies:** `ContextManager`, `SessionBootstrapEngine`, `DelegationService`.
- **Concrete acceptance criteria:** Unit test passing oversized `task_memory` + 5 large `relevant_files` produces final serialized prompt `<= max_input_tokens` (within safety margin).

---

### A-14 — LadybugDB Indexer Stem Collisions, Ghost Nodes & Global Entity Leakage
- **Role:** Role A
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/memory/indexer.py:105, 139-141, 318-332`
  - `backend/app/memory/graph_store.py:179-185`
  - `backend/app/delegation/service.py:249-266`
- **Description:**
  1. **Module stem collisions (`indexer.py:105`):** `module_to_rel[path.stem] = rel_posix` overwrites identical stems across packages (e.g., multiple `adapter.py`, `models.py`, `service.py`, `utils.py` files), attaching bogus `IMPORTS`/`TESTS` edges to whichever file sorted last.
  2. **Ghost nodes (`indexer.py:139-141`, `graph_store.py:179-185`):** Incremental indexing never removes deleted files; `delete_file_subtree()` only removes outgoing `DEFINES`/`IMPORTS`/`TESTS` edges, leaving orphaned `Class`/`Function` nodes for renamed/deleted symbols.
  3. **Global entity leakage (`indexer.py:318-332`):** Projects *every* global `Provider` and `Agent` row in SQLite into each project's graph stamped with `project_id=project.id`.
  4. **Per-delegation DB open (`delegation/service.py:249-266`):** Opens and closes embedded LadybugDB (`ProjectGraphStore`) on every `_build_worker_context()` call, risking file-lock contention under concurrent delegations.
- **Evidence / reproduction:** In this repo itself, `adapter.py` appears under `providers/codex/`, `providers/antigravity/`, `providers/copilot/`, and 7 `inference/providers/*/` directories; `module_to_rel["adapter"]` collides 10 times.
- **Expected vs observed:** Expected qualified module resolution, deletion pruning, and shared/pooled graph access. Observed corrupted import/test edges and stale graph nodes after refactors/deletions.
- **Impact:** Degrades graph-RAG context quality (`query_importers`, `query_tests_for_module`, `query_neighborhood`).
- **Recommended remediation:** Resolve imports via qualified dotted module paths (and relative import level) without bare-stem fallback collision; prune missing files and orphaned symbols during incremental index; serialize/pool `ProjectGraphStore` access per project root.
- **Dependencies:** `ProjectIndexer`, `ProjectGraphStore`, `DelegationService`.
- **Concrete acceptance criteria:** Indexing two packages both containing `utils.py` creates accurate separate `IMPORTS` edges; deleting a file and re-indexing removes its node and `DEFINES` symbols.

---

### A-15 — Memory Outbox Silently Drops Graph Updates & Splits Transaction Boundary
- **Role:** Role A
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/memory/coordinator.py:146-157, 179-211, 240-304`
  - `backend/app/memory/markdown_store.py:124-131`
- **Description:**
  1. `process_outbox()` (`coordinator.py:263, 292`) sets `event.projection_state = "completed"` even when `graph_store is None`, permanently losing pending graph projections if invoked without a `ProjectGraphStore`.
  2. `merge_proposal()` (`coordinator.py:182-209`) calls `enqueue_outbox()`, which internally executes `self.db.commit()` (`:236`) *before* `AuditLog` is added (`:195-208`). A failure between those two commits leaves `MemoryProposal` merged and outbox enqueued with no audit entry.
  3. `merge_proposal()` (`:146-157`) acquires `WorkspaceLockManager` only when both `row.task_id` and `task.workspace_id` exist; project-level proposals (`task_id=None`) have no lock protection against concurrent merges.
  4. `atomic_write(..., archive_previous=True)` (`markdown_store.py:127-128`) names backups `{path.stem}.{YYYYMMDDTHHMMSSZ}.md` — two writes in the same second overwrite each other, and identically named files from different subdirs collide.
- **Evidence / reproduction:** Calling `coordinator.process_outbox(project.id, graph_store=None)` marks all pending `target_projection="graph"` rows as `"completed"` with zero graph writes.
- **Expected vs observed:** Expected outbox events to stay `"pending"` when required projection store is unavailable, atomic single-commit merge+outbox+audit, locking for project-level proposals, and collision-free backup names. Observed silent event drop and split commit.
- **Impact:** Permanent SQLite ↔ LadybugDB memory drift and missing audit records on partial failure.
- **Recommended remediation:** Skip (leave `"pending"`) events whose `target_projection` requires `graph_store` when `graph_store is None`; add `flush_only` / don't commit inside `enqueue_outbox()` when called from `merge_proposal()`; include path hash + microseconds in backup filename; acquire project-level lock when `task_id` or `workspace_id` is absent.
- **Dependencies:** `MemoryCoordinator`, `MarkdownMemoryStore`.
- **Concrete acceptance criteria:** Calling `process_outbox(pid, graph_store=None)` leaves `graph` events `pending`; `merge_proposal` commits proposal + outbox + audit in a single DB transaction.

---

### A-16 — `InferenceWorkerPool` Holds Semaphores During Backoff & Ignores Non-429 Auth/Quota Failures
- **Role:** Role A
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/inference/worker_pool.py:111-164, 183-218`
- **Description:**
  1. `_execute_single()` (`worker_pool.py:183-217`) acquires both `_global_sem` and `provider_sem` *outside* the retry loop and holds them across `await asyncio.sleep(delay)` (`:217`), starving other ready requests during backoff.
  2. `execute_routed()` (`worker_pool.py:153-161`) records cooldown only when `exc.info.rate_limited` is `True`. `quota_exhausted=True` (without `rate_limited`), `401`/`403`, `missing_api_key`, and `sdk_missing` errors are never placed in cooldown, so every subsequent task wastes a round-trip rediscovering the broken provider.
  3. Line `111`: `for attempt_idx in range(max_fallbacks)` runs `max_fallbacks` **total** attempts (default 3 = 1 primary + 2 fallbacks), not `max_fallbacks` fallbacks.
  4. Line `134`: instantiates a throwaway `InferenceRequest` solely to generate a UUID `request_id`.
- **Evidence / reproduction:** Direct inspection of `worker_pool.py:111-218`.
- **Expected vs observed:** Expected semaphores released during backoff sleep, cooldowns recorded for quota/auth/config failures, and clean UUID generation. Observed semaphore starvation and repeated failing dispatches.
- **Impact:** Lower throughput under transient errors; unnecessary latency and failed runs when a hosted key is missing/expired or daily quota exhausted.
- **Recommended remediation:** Acquire semaphores only around `await adapter.generate(request)`; record provider cooldown on `quota_exhausted`, `401`/`403`, `missing_api_key`, and `sdk_missing`; use `uuid4().hex` for `request_id`.
- **Dependencies:** `InferenceWorkerPool`, `RateLimiter`.
- **Concrete acceptance criteria:** Concurrent request executes while another request sleeps in retry backoff; provider returning `quota_exhausted=True` is skipped on the immediately following `execute_routed()` call.

---

### A-17 — `InferenceRouter` Uses Quantized File Bytes as Quality/Tier Proxy & Lacks Unverified-Capability Probe Flow
- **Role:** Role A
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/inference/router.py:95-106, 234-246, 306-308`
  - `backend/app/inference/capability_manager.py:25-38`
- **Description:**
  1. `_quality_score()` (`router.py:95-106`) uses raw `size_bytes` (`>=2GB → 68`, `>=1GB → 58`, else `48/35`) and hardcodes hosted models at `78/72`. Disk size conflates quantization level with model quality (e.g., an 8-bit 1.5B model scores higher than a 4-bit 2.5B model).
  2. The `TaskTier.L4` exclusion rule (`router.py:234-246`) similarly filters local models strictly by `size_bytes < 4_000_000_000`.
  3. Because `CapabilityManager.satisfies()` (`capability_manager.py:36-37`) fails closed when a capability is `None`, and all 6 hosted adapters report `tool_calling=None`, `structured_output=None`, and `reasoning=None`, any request specifying those capabilities excludes every hosted model until manually verified.
- **Evidence / reproduction:** Direct inspection of cited lines.
- **Expected vs observed:** Expected parameter count / empirical `ModelMetricsCollector` quality scores instead of raw byte size, plus an explicit probe command to verify hosted model capabilities. Observed byte-size heuristics and fail-closed dead-end for unprobed hosted models.
- **Impact:** Suboptimal local model ranking and inability to route capability-constrained tasks to hosted models out-of-the-box.
- **Recommended remediation:** Incorporate `ModelMetricsCollector` empirical quality/success rate ahead of heuristics, parse `parameter_size` when available instead of `size_bytes`, and add a lightweight opt-in capability smoke-probe updating DB capability flags.
- **Dependencies:** `InferenceRouter`, `CapabilityManager`, `ModelMetricsCollector`.
- **Concrete acceptance criteria:** Router ranks a higher-parameter or empirically higher-scoring model above a bloated quantized smaller model; capability probe populates `tool_calling` / `structured_output` booleans with evidence timestamps.

---

### A-18 — `DelegationService` Silently Drops `escalate_to_coding_agent` Signal on Routing Failure
- **Role:** Role A
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/delegation/service.py:478-491`
  - `backend/app/inference/worker_pool.py:22-28, 167-170`
- **Description:** When `pool.execute_routed()` raises `NoEligibleModelError` with `exc.route_plan.escalate_to_coding_agent == True`, `DelegationService.delegate_and_execute()` catches generic `Exception` (`service.py:478`), marks the child task `FAILED`, and returns `self.get_status(child.id)` without setting `needs_senior_escalation=True` or calling `_escalate_child()`.
- **Evidence / reproduction:** Direct inspection of `service.py:478-491`.
- **Expected vs observed:** Expected `NoEligibleModelError` with `escalate_to_coding_agent=True` to escalate the child cleanly to `BLOCKED` with `needs_senior_escalation=True` for senior coding agent pickup. Observed hard `FAILED` state losing the escalation signal.
- **Impact:** Tasks exceeding worker capability/context limits fail instead of escalating to senior coding agents.
- **Recommended remediation:** Catch `NoEligibleModelError` explicitly; if `exc.route_plan and exc.route_plan.escalate_to_coding_agent`, call `self._escalate_child(...)`.
- **Dependencies:** `DelegationService`, `InferenceWorkerPool`.
- **Concrete acceptance criteria:** Test where `execute_routed()` raises `NoEligibleModelError(route_plan=RoutePlan(..., escalate_to_coding_agent=True))` transitions child task to `BLOCKED` with `needs_senior_escalation=True`.

---

### A-19 — `MAXIMUM` Reasoning Profile Explicit Opt-In Guard Bypassed in Facade & TUI
- **Role:** Role A
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/orchestration/reasoning.py:81-95, 110-114`
  - `backend/app/orchestration/facade.py:127`
  - `backend/app/tui/shell.py:846-848`
- **Description:** `ReasoningProfile.MAXIMUM` declares `requires_explicit_opt_in=True`, enforced in `resolve_reasoning_profile()`. However, `Phase3ServiceFacade.package_senior_context()` (`facade.py:127`) hardcodes `explicit_maximum_opt_in=True`, and `AgentOSTerminal` `/reasoning MAXIMUM` (`shell.py:847`) auto-sets `explicit_maximum_opt_in=(arg.upper() == "MAXIMUM")`, silently bypassing the explicit opt-in confirmation contract.
- **Evidence / reproduction:** Direct inspection of `facade.py:127` and `shell.py:846-848`.
- **Expected vs observed:** Expected explicit confirmation flag (e.g., `/reasoning MAXIMUM --confirm` and forwarding caller's opt-in bool in facade). Observed guard bypassed unconditionally.
- **Impact:** Weakens intended cost/resource safety barrier for the highest-resource profile (up to 20 model calls, 6K context budget).
- **Recommended remediation:** Pass `explicit_maximum_opt_in: bool = False` through `package_senior_context()` and require explicit `--confirm` flag on `/reasoning MAXIMUM`.
- **Dependencies:** `Phase3ServiceFacade`, `AgentOSTerminal`.
- **Concrete acceptance criteria:** Calling `package_senior_context(..., profile=MAXIMUM)` without `explicit_maximum_opt_in=True` raises `PermissionError`; `/reasoning MAXIMUM` without `--confirm` prompts/denies.

---

### A-20 — `WorkflowEngine.instantiate_workflow()` Lacks Idempotency & Parent Task Linkage
- **Role:** Role A
- **Severity:** LOW
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/workforce/workflows.py:408-448`
- **Description:** Calling `instantiate_workflow()` (or entering the same objective twice in TUI) creates a fresh duplicate set of DAG tasks with no `parent_task_id` grouping them under one objective and no duplicate check.
- **Evidence / reproduction:** Direct inspection of `workflows.py:408-448`.
- **Expected vs observed:** Expected optional root objective parent task linking workflow steps so multiple concurrent objectives remain inspectable and cancellable as a unit. Observed flat unrelated task rows.
- **Impact:** Harder DAG inspection and cleanup when running multiple workflows in one project.
- **Recommended remediation:** Optionally create/link a root objective `Task` as `parent_task_id` for all workflow steps (and expose `workflow_run_id` metadata).
- **Dependencies:** `WorkflowEngine`.
- **Concrete acceptance criteria:** Instantiating a workflow produces a root task whose children are the workflow steps, supporting single-call status/cancel.

---

### A-21 — `discover_providers()` Runs Live CLI Prompt for Copilot & Returns `version=None` for Codex
- **Role:** Role A
- **Severity:** LOW
- **Confidence:** CONFIRMED
- **Affected files / symbols / lines:**
  - `backend/app/providers/discovery.py:55-62, 103`
- **Description:** `discover_providers()` invokes `copilot -p /user --silent --output-format json` (a live prompt invocation against the CLI backend) during routine discovery, adding latency and potential auth/network flakiness. Codex discovery (`:103`) always hardcodes `version=None` despite `openai_codex.__version__` being available (`0.179.0` observed in `backend/.venv`).
- **Evidence / reproduction:** Direct inspection of `discovery.py:55-62, 103` and runtime check confirming `openai_codex.__version__ == "0.179.0"`.
- **Expected vs observed:** Expected lightweight metadata discovery (`--version` / SDK `__version__`) separate from live auth probe. Observed live prompt executed and missing SDK version.
- **Impact:** Slow/flaky provider discovery and incomplete diagnostics for Codex.
- **Recommended remediation:** Populate Codex `version` via `importlib.metadata.version("openai-codex")` / `sdk.__version__`; gate live `/user` probe behind explicit `check_auth=True`.
- **Dependencies:** `app/providers/discovery.py`.
- **Concrete acceptance criteria:** `discover_providers()` reports actual `openai-codex` version and supports fast offline metadata discovery without running `-p /user`.

---

## Summary of Priority Remediation Order

1. **P0 (Before production / external users):** `A-02` (`/resume` crash), `A-01` (Codex usage dropped), `A-04` (`.agentos/` dirty merge), `A-05` (worker ID loss & Ollama misclassification), `A-06` (`ProviderManager` stateless instances).
2. **P1 (Before relying on automated delegation/orchestration):** `A-03` (`WorkerOutputValidator` weaknesses), `A-07` (keyword routing & security downgrade), `A-08` (silent backpressure abort & memory probe), `A-09` (unverified tool forwarding), `A-10` (`/run real` bypassing governance).
3. **P2 (Hardening & observability):** `A-11`–`A-21`.

*Audit strictly verified against live working-tree source code at `/Users/rishabhkapur/Desktop/agentos` and installed `openai_codex 0.179.0`. No synthetic benchmarks or unverified claims included.*
