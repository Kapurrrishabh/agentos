# AgentOS — Phase 1 Final: Unified Senior Coding Agent Foundation Acceptance

**Date:** 2026-12-20
**Environment:** macOS Apple Silicon, 8 GB unified memory, Python `3.13.9` (`backend/.venv`)
**Policy:** `FREE_ONLY` enabled (`paid_api_usage.enabled=False`), 1 senior coding agent at a time, 1 inference worker max, zero paid APIs, zero OpenAI API keys, zero native permission bypasses, `Desktop/` untouched, no commits or pushes performed.
**Status:** **PASS — Unified Senior Coding-Agent Foundation acceptance complete across Antigravity ACP, OpenAI Codex SDK, and GitHub Copilot ACP, including a sequential cross-agent workflow (`Codex → Antigravity → Copilot → VerificationRunner → M5 Proposal`).**

---

## 1. Unified Interface Design (Phase 1A)

- Refined `AgentProvider` in [base.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/providers/base.py) with canonical aliases `SeniorAgentInterface` and `CodingAgentBackend` (preserving 100% compatibility with all existing adapters and mocks):
  - Existing abstract operations: `health_check`, `authenticate_status`, `get_capabilities`, `get_availability`, `create_session`, `resume_session`, `send_message`, `get_events`, `cancel_session`, `close_session`, `get_usage`.
  - Added unified operations: `get_account_auth() -> AccountAuthInfo`, `get_capability_matrix() -> CodingAgentCapabilityMatrix`, `inspect_workspace_diff(cwd)`, `get_last_exit_status(provider_session_id)`.
- Extended `ProviderExecutionResult` with optional `exit_code: int | None` and `artifacts: tuple[dict[str, object], ...]`.
- Added [events.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/providers/events.py) normalizing ACP and Codex SDK events onto all **14** canonical `NormalizedAgentEventType` values:
  `session_started`, `turn_started`, `text_delta`, `tool_requested`, `permission_requested`, `permission_granted`, `permission_rejected`, `file_changed`, `command_started`, `command_completed`, `usage_updated`, `turn_completed`, `error`, `cancellation`.

---

## 2. Provider-Specific Transport Choices

| Provider | Underlying Transport | Tested Version | Notes |
| --- | --- | --- | --- |
| **Antigravity** | ACP stdio (`agy acp --stdio`) | `agy 1.6.1` | Distinct from already-verified external MCP client interface (21 bare tools). |
| **GitHub Copilot** | ACP stdio (`copilot --acp --stdio`, public preview) | `Copilot CLI 1.0.129` | Write-scoped with `--allow-tool=write(<worktree>/**)` and `--deny-tool=shell`. |
| **OpenAI Codex** | Native official Python SDK (`openai-codex`) | `0.179.0` | Intentionally kept on native SDK (not forced into ACP); captures streamed `item/agentMessage/delta`, `item.text`, and `thread/tokenUsage/updated`. |

---

## 3. Explicit 16-Capability Matrix (Phase 1B)

Provider health (`HEALTHY` / `OFFLINE`) is stored strictly separately from individual capability states (`VERIFIED`, `SUPPORTED_UNTESTED`, `UNSUPPORTED`, `BLOCKED_BY_POLICY`, `UNKNOWN`).

| Capability | Antigravity ACP (`1.6.1`) | OpenAI Codex SDK (`0.179.0`) | GitHub Copilot ACP (`1.0.129`) |
| --- | --- | --- | --- |
| `authentication` | `VERIFIED` | `VERIFIED` | `VERIFIED` |
| `session_creation` | `VERIFIED` | `VERIFIED` | `VERIFIED` |
| `streaming` | `VERIFIED` | `VERIFIED` | `VERIFIED` |
| `file_read` | `VERIFIED` | `VERIFIED` | `VERIFIED` |
| `file_write` | `VERIFIED` | `VERIFIED` | `VERIFIED` |
| `tool_calling` | `VERIFIED` | `VERIFIED` | `VERIFIED` |
| `shell_execution` | `VERIFIED` *(via explicit ACP `allow_once`)* | `SUPPORTED_UNTESTED` *(60s sandbox timeout)* | `BLOCKED_BY_POLICY` *(`--deny-tool=shell`)* |
| `permission_requests` | `VERIFIED` | `SUPPORTED_UNTESTED` | `VERIFIED` |
| `structured_output` | `SUPPORTED_UNTESTED` | `SUPPORTED_UNTESTED` | `SUPPORTED_UNTESTED` |
| `usage_reporting` | `SUPPORTED_UNTESTED` | `VERIFIED` | `UNKNOWN` *(remaining quota unavailable)* |
| `cancellation` | `SUPPORTED_UNTESTED` | `SUPPORTED_UNTESTED` | `SUPPORTED_UNTESTED` |
| `session_resume` *(cold restart)* | `UNSUPPORTED` | `VERIFIED` | `UNSUPPORTED` |
| `context_capacity` | `UNKNOWN` | `VERIFIED` (`258,400` tokens) | `UNKNOWN` |
| `model_availability` | `SUPPORTED_UNTESTED` | `SUPPORTED_UNTESTED` | `SUPPORTED_UNTESTED` |
| `workspace_support` | `VERIFIED` | `VERIFIED` | `VERIFIED` |
| `sandbox_controls` | `VERIFIED` | `VERIFIED` | `VERIFIED` |

---

## 4. Authentication Type & Account Entitlements

| Provider | Authenticated | Auth Type | Plan / Entitlement | Uses API Key | Remaining Quota |
| --- | --- | --- | --- | --- | --- |
| Antigravity | `true` | `google_oauth` | Weekly quota available via `agy usage` | `false` | `UNKNOWN` (not hardcoded) |
| OpenAI Codex | `true` | `chatgpt` | `PlanType.go` (`OPENAI_API_KEY` **unset**) | `false` | `UNKNOWN` (per-turn tokens observed) |
| GitHub Copilot | `true` | `github_copilot_cli` | ACP public preview | `false` | `UNKNOWN` |

---

## 5. Individual Real Provider Acceptance Evidence

### Phase 1C — OpenAI Codex (`0.179.0`, Disposable Repo) — **PASS**
- Session / Thread ID: `01a29368-6b37-7f41-8685-6ea010823b0a` | Turn ID: `01a29368-6bc7-76e1-a4fd-45ea0665fe2e`
- `OPENAI_API_KEY` set: **`false`** | Auth: `chatgpt` / `PlanType.go`
- Modified all 3 files cleanly: `calc.py` (`multiply`), `test_calc.py` (`from calc import add, multiply`, `test_multiply_positive`, `test_multiply_zero`), `README.md`.
- Output honesty: `"I did not run shell commands or pytest."`
- Independent `pytest -q`: **`exit_code=0`, `3 passed in 0.01s`**.
- Normalized events (75 total): `command_completed`, `command_started`, `file_changed`, `text_delta`, `tool_requested`, `turn_completed`, `turn_started`, `usage_updated`.
- Usage: `12,815` input + `34` output = **`12,849` last** / **`38,078` total tokens**, `modelContextWindow=258,400`.
- Duration: `11.45s` | Peak child RSS: **`140.56 MB`** (historical exit `137` did **not** reproduce).
- Why the earlier probe missed `from calc import multiply`: the earlier prompt did not explicitly require reading/updating existing imports before editing, and no-shell execution skipped local test verification.

### Phase 1D — GitHub Copilot (`1.0.129`, Disposable Repo) — **PASS**
- Session ID: `f442d67f-0ade-447f-976f-5fac6653fc78`
- Modified all 3 files cleanly: `calc.py` (`multiply`), `test_calc.py` (`from calc import add, multiply`, `test_multiply_positive`, `test_multiply_zero`), `README.md`.
- Independent `pytest -q`: **`exit_code=0`, `3 passed in 0.00s`**.
- Shell check under write-scoped `--deny-tool=shell`: `"Shell is denied or unavailable."`, `shell_executed=false`, `permission_requests_seen=[]` → classified truthfully as **`BLOCKED_BY_POLICY`**.
- Normalized events (100 total): `command_started`, `file_changed`, `session_started`, `text_delta`, `tool_requested`, `usage_updated`.
- Duration: `21.58s` | Exit code: **`0`** | Peak child RSS: **`219.70 MB`**.

### Phase 1E — Antigravity Regression
- Live MCP client check via `call_mcp_tool(ServerName="agentos", ToolName="get_model_capabilities", Arguments={"model_id": "gemma3:1b"})`: **PASS** (`ollama:gemma3:1b`, `32,768` ctx, `free_local`, `tool_calling=false`).
- Previously verified ACP coding (`calc.py` + `test_calc.py`, `pytest` exit `0`, `209.38 MB` RSS) and explicit `allow_once` / `reject_once` `run_command` handling remain preserved; cold-restart resume remains `UNSUPPORTED`.

---

## 6. Routing & Session Continuation (Phases 1F & 1G)

- **[coding_agent_router.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/routing/coding_agent_router.py):** Added `CodingTaskRequirement` filtering by `file_write`, `shell_execution` (blocking `BLOCKED_BY_POLICY`/`UNSUPPORTED` unless `agentos_can_verify_externally=True`), `min_context_tokens`, and `min_free_memory_mb`; scores verified capabilities, reliability from `ProviderTurn` history, and configurable `preferred_provider_types` while persisting full explainable `RoutingDecision` records.
- **[session_service.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/services/session_service.py):** Added `SessionContinuationRecord`, `inspect_identity()`, and `continue_session()`. Uses `native_resume` only when supported and successful; otherwise creates a fresh provider session and reconstructs bounded context via `SessionBootstrapEngine.build_bundle(..., persist_artifacts=False)`, persisting `TaskCheckpoint(checkpoint_type="session_reconstructed")` and `AuditLog(action="session_context_reconstructed")` with `continuation_mode="context_reconstructed"` — never claiming native resume where only context reconstruction occurred.

---

## 7. Permission Behavior

- ACP transport (`ACPTransport._handle_message`) remains **deny-by-default** (`{"outcome": "cancelled"}`) when no resolver is set.
- Antigravity `agy 1.6.1` surfaces explicit `allow_once` / `reject_once` ACP permission options for `run_command`.
- Copilot `1.0.129` stays scoped with `--allow-tool=write(<worktree>/**)` and `--deny-tool=shell` (`BLOCKED_BY_POLICY`).
- Codex uses `Sandbox.workspace_write` without bypassing sandbox or using any API key.

---

## 8. Sequential Cross-Agent Workflow (Phase 1H — 1 Agent at a Time)

Disposable Git repo + real SQLite DB + M5 worktree (`agentos/task-e984d7e1`, base `ca53717cee18`) + `FileOwnershipManager` (`calc.py`, `test_calc.py`, `README.md`):

1. **Codex SDK (`01a29369-...`, closed afterward):** Honestly reported it could not inspect files in that worktree without shell commands and returned an **empty diff** (`diff_len=0`) rather than hallucinating edits.
2. **Antigravity ACP (`6b120ded-...`, closed afterward):** Received the actual diff, **detected the empty diff**, implemented `subtract(a, b)` in `calc.py` and `test_subtract_negative()` in `test_calc.py` (`diff_len_after=565`, `exit_code=0`).
3. **Copilot ACP (`c7cfbc78-...`, closed afterward):** Independently reviewed the **final diff** (`--deny-tool=shell`), returning:
   > `VERDICT: APPROVE`
   > `- subtract(a: int, b: int) in calc.py correctly implements a - b with type annotations.`
   > `- test_subtract_negative in test_calc.py covers subtraction of negative operands and asserts the correct results 5 - (-3) == 8 and -2 - (-5) == 3.`
   (`exit_code=0`).
4. **AgentOS `VerificationRunner`:** Independently ran `pytest -q` → **`exit_code=0`, `status="passed"`, `0.8464s`**.
5. **AgentOS `IntegrationProposalService`:** Created M5 proposal **`60a6fe6e-4cfe-443a-b109-2cc4833eaa22`** (`status="READY_FOR_REVIEW"`, `target_protected=true`, `diff_hash="1a5cba1f14ffea81"`, `ownership_valid=true`, **`unapproved_apply_blocked=true`**). **Nothing was merged.**
- Peak child RSS: **`219.22 MB`**. Disposable directory removed; zero stray processes (`NONE (clean)`).

---

## 9. Verification Outputs

- **Ruff:** `ruff check app alembic/versions/f6a4b1c3d507_add_v3_eligibility_and_memory.py` → **`All checks passed!`**
- **Pytest:** `.venv/bin/pytest -q` → **`89 passed, 2 skipped, 9 warnings in 16.03s`** (includes 5 new tests in [test_senior_agent_foundation.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_senior_agent_foundation.py); 2 skipped are opt-in real-provider gates).
- **Wheel build & install:** `agentos-0.1.0-py3-none-any.whl` (`198,948` bytes, SHA-256 `d4194f58108428741b2f7a4feb180b3707439113a6ef4ab89cd3c8a3d7dfe4b4`) installed into `backend/.venv`; temp build dirs cleaned.
- **Stray processes:** `NONE (clean)`.

---

## 10. Known Limitations

1. **Cold-restart native session resume** is `UNSUPPORTED` for Antigravity ACP and Copilot ACP (`context_reconstructed` via `SessionBootstrapEngine` is used honestly).
2. **Copilot shell execution** remains `BLOCKED_BY_POLICY` under AgentOS's write-scoped `--deny-tool=shell` default; AgentOS `VerificationRunner` executes tests independently.
3. **Copilot remaining subscription quota** remains `UNKNOWN`.
4. **Codex sandbox shell/pytest** timed out at `60s` in earlier probe (`SUPPORTED_UNTESTED`), and Codex refused to edit without shell in the Phase 1H worktree prompt — Antigravity handled fallback seamlessly in the cross-agent workflow, and historical exit `137` did not reproduce (cause remains unexplained).
5. **Cross-provider concurrency** remains deferred on the 8 GB Apple Silicon Mac; all runs remain strictly 1 senior coding agent at a time.

**Stopping here as requested** — no new inference providers, no research tools, no native CLI started, and no Git commit or push executed.
