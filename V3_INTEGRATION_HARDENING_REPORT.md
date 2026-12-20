# AgentOS — V3 Integration Hardening Report

**Date:** 2026-12-20
**Baseline commit:** `391973a` (`Complete AgentOS V3 operational acceptance checkpoint`, no push performed)
**Environment:** macOS Apple Silicon, 8 GB unified memory, Python `3.13.9`
**Status:**
- **Phase B (Reproducible CLI Packaging):** **COMPLETE**
- **Phase A (Antigravity MCP Configuration & Protocol):** **CONFIGURED & STDIO-VERIFIED — PENDING ANTIGRAVITY RESTART** (actual app-side invocation has NOT yet occurred)
- **Phase C (Coding-Agent Provider Health Audit):** **COMPLETE** (honest findings documented below, including a newly discovered Codex SDK output/usage capture bug and an updated Antigravity `run_command` permission callback finding)
- **Phase D (Acceptance Matrix & Docs):** **COMPLETE** — **STOPPED** awaiting user restart of Antigravity and the 6-step application-side MCP acceptance test before starting any new native CLI.

---

## 1. Phase B — Reproducible CLI Packaging

### Root Causes Found
1. **Missing runtime dependencies in `backend/pyproject.toml`:** AST import audit of `backend/app/` revealed `httpx` (5 files) and `ladybug` (`app/memory/graph_store.py`) are imported at CLI startup yet were only listed under optional extras (`dev`, `graph`), not `[project].dependencies`.
2. **Stale test inclusion in wheel:** `backend/pyproject.toml` excluded `alembic*` but not `app.tests*`, and stale `backend/build/` allowed `app/tests/*` into an initial wheel build.
3. **macOS `UF_HIDDEN` breaks `.pth` editable installs inside dot-prefixed `.venv/`:** Previously, `.venv/bin/agentos` required a manual `sys.path` patch because macOS re-applies `UF_HIDDEN` onto `.pth` files inside `.venv/`, causing Python `3.13` `site.py` to skip the editable finder. Standard wheel installation installs packages directly into `site-packages/` with **zero `.pth` files** and is completely immune.

### Source Changes
- [pyproject.toml](file:///Users/rishabhkapur/Desktop/agentos/backend/pyproject.toml):
  - Added `"httpx>=0.28,<1"` and `"ladybug>=0.23,<1"` to `[project].dependencies`.
  - Excluded `"app.tests*"` under `[tool.setuptools.packages.find]`.
- [test_packaging_cli.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_packaging_cli.py):
  - Added AST dependency coverage check against `[project].dependencies` (excluding lazy optional SDKs `google`, `groq`, `openai_codex`).
  - Added `agentos --help` and `python -m app --help` check from an unrelated `tmp_path` working directory.
  - Added Antigravity MCP config schema validation (`command`, `args`, `env`, no `cwd`).

### Build & Fresh-Venv Verification
```bash
rm -rf /tmp/agentos_pkg_verify backend/build backend/agentos.egg-info
mkdir -p /tmp/agentos_pkg_verify/dist
cd /Users/rishabhkapur/Desktop/agentos/backend
.venv/bin/pip wheel --no-deps --wheel-dir /tmp/agentos_pkg_verify/dist .
```
- **Built wheel:** `agentos-0.1.0-py3-none-any.whl` (`185,983` bytes, `112` files, SHA-256 `ceb7512cc99e28e1a72e1113b9ccf65020c2f52fb71127c5f405a5b1a4d0b97c`).
- **Forbidden entries (`app/tests/`, `.db`, `.lbdb`):** `NONE (clean)`.
- **Entrypoint metadata:** `[console_scripts] agentos = agentos_console:main`.
- **Fresh venv install:** `/opt/homebrew/bin/python3.13 -m venv /tmp/agentos_pkg_verify/venv && /tmp/agentos_pkg_verify/venv/bin/pip install /tmp/agentos_pkg_verify/dist/agentos-0.1.0-py3-none-any.whl` — succeeded, pulling `httpx` and `ladybug` automatically; **zero `.pth` files and zero `sitecustomize.py`**.
- **Cross-directory test (fresh venv & reinstalled `backend/.venv` after `sleep 2`):**
  - `agentos --help` and `python -m app --help` both exited `0` from:
    1. `/Users/rishabhkapur/Desktop/agentos/backend`
    2. `/Users/rishabhkapur/Desktop/agentos`
    3. `/tmp`
- **Reinstalled `backend/.venv` launcher (`backend/.venv/bin/agentos`):** Confirmed unmodified standard pip-generated console script with **zero manual `sys.path` patch** and **zero `*agentos*.pth` files**.

---

## 2. Phase A — Antigravity MCP Configuration & Protocol Hardening

### Findings & Fixes
1. **Wrong global MCP config path:** Antigravity's customization documentation (`agy-customizations/docs/mcp_servers.md`) specifies the global MCP configuration file is **`~/.gemini/config/mcp_config.json`** (which existed as a **0-byte** empty file), NOT `~/.gemini/antigravity/mcp_config.json`.
2. **Unsupported `cwd` schema field:** Antigravity's stdio MCP schema supports `command`, `args`, and `env` — NOT `cwd`. Without `cwd`, `app/config.py`'s default `sqlite:///./agentos.db` would resolve to the wrong directory.
3. **JSON-RPC 2.0 notification handling:** `AgentOSMCPServer.handle_message()` previously returned `-32601 Method not found` for unknown notifications (`id` omitted). Fixed in [server.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/mcp/server.py#L539-L545) to return `None` when `method.startswith("notifications/") or "id" not in message`.

### Source & Config Changes
- [provider_configs.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/mcp/provider_configs.py): Updated `generate_mcp_config("antigravity", ...)` to emit `config_path: "~/.gemini/config/mcp_config.json"` and `env.AGENTOS_DATABASE_URL` pointing to the absolute `backend/agentos.db` path, omitting unsupported `cwd`.
- Written and JSON-validated both `/Users/rishabhkapur/.gemini/config/mcp_config.json` (canonical global path) and `/Users/rishabhkapur/.gemini/antigravity/mcp_config.json` (identical mirror so no stale config remains):
  ```json
  {
    "mcpServers": {
      "agentos": {
        "command": "/Users/rishabhkapur/Desktop/agentos/backend/.venv/bin/python",
        "args": [
          "-m",
          "app",
          "mcp",
          "serve"
        ],
        "env": {
          "AGENTOS_DATABASE_URL": "sqlite:////Users/rishabhkapur/Desktop/agentos/backend/agentos.db"
        }
      }
    }
  }
  ```

### Antigravity-Style Stdio Verification (Simulated from `/tmp`, no `cwd`, minimal `PATH`+`HOME`)
- **Return code:** `0` (clean EOF shutdown, empty stderr).
- **Responses:** `4` for `6` messages (`notifications/initialized` and `notifications/cancelled` produced zero output).
- **`initialize`:** `protocolVersion: "2025-11-25"`, server `agentos-mcp 0.1.0`.
- **`tools/list`:** `21` tools.
- **`agentos.get_model_capabilities(model_id="gemma3:1b")`:** `isError=False`, `ollama:gemma3:1b`, `context_limit=32768`, `cost_classification=free_local`, `execution_location=local`, `tool_calling=False`.
- **`agentos.get_project_context(project_id="c0fe9f77-0614-429e-ae1c-9806e221310f")`:** `isError=False`, `Local AgentOS Project` (confirmed `AGENTOS_DATABASE_URL` opened the real migrated `backend/agentos.db` from `/tmp`).

### Actual Antigravity Application Status: `PENDING_ANTIGRAVITY_RESTART`
- Current Antigravity Language Server (`~/Library/Logs/Antigravity/main.log`) started at `2026-12-19 21:42:25` when `~/.gemini/config/mcp_config.json` was 0 bytes, and logs show zero MCP entries for `agentos`.
- **Do NOT claim application-side MCP acceptance passed yet.**
- **Required user action:** Fully quit and restart Antigravity (or reload via **Additional Options (...) > MCP Servers**), then run this 6-step application-side check:
  1. Confirm Antigravity discovers the `agentos` MCP server.
  2. Confirm it sees all **21** AgentOS tools.
  3. Invoke `agentos.get_model_capabilities` for `gemma3:1b`.
  4. Invoke `agentos.delegate_subtask` on a harmless disposable task (e.g., under a disposable task ID with `routing_mode="free_only"`).
  5. Retrieve the task result via `agentos.get_delegation_result`.
  6. Report the real task ID, `WorkerRun` ID, and provider (`ollama:gemma3:1b`).

---

## 3. Phase C — Coding-Agent Provider Health Audit (Disposable Repos Only)

All probes ran strictly **one provider at a time** on disposable Git repositories under `/tmp/agentos_phase_c_*`, with bounded timeouts, zero global config edits, and cleanup afterward (`pgrep` confirmed zero stray provider processes).

| Dimension | Antigravity ACP (`agy 1.6.1`) | Codex SDK (`0.179.0`, **not ACP**) | Copilot ACP (`1.0.129`) |
| --- | --- | --- | --- |
| Transport | `agy acp --stdio` | `openai-codex` Python SDK (`thread_start`) | `copilot --acp --stdio` |
| Auth status | `true` (Google OAuth) | `true` (SDK `account()`) | `true` |
| Init / Session creation | **PASS** (`0cda61ce-b07d-40c7-9042-81143cd19ad5`) | **PASS** (`01a29345-65b5-71c3-9d4f-861fd4af2ce0`) | **PASS** (`56f87bd2-d134-4052-ab0f-38c5bb272f23`) |
| Prompt delivery | **PASS** (`AGY_ACP_OK`, `8.49s`) | **BUG** (`output=""` returned; turn ran `4.15s`, `turn_id=01a29345-...`) | **PASS** (`DONE`, `12.64s`) |
| Streaming events | **PASS** (5 events incl. `usage_update`) | **PASS** (11 / 49 events incl. `item/agentMessage/delta`, `thread/tokenUsage/updated`) | **PASS** (16 events incl. `usage_update`) |
| File modification | **PASS** (`agy_probe.txt` = `"ok"`) | **PASS** (`codex_probe.txt` = `"ok"`) | **PASS** (`copilot_probe.txt` = `"ok\n"`) |
| Command execution | **Surfaced ACP permission request** for `run_command`; cancelled by deny-by-default probe resolver | **Indeterminate** (adapter returned `output=""`; did not confirm stdout) | **Intentionally denied** by AgentOS (`--deny-tool=shell` when `allowed_write_root` is set) |
| Cancellation | Invoked (`session/cancel`) | Supported (`handle.interrupt()`), not triggered | Invoked (`session/cancel`) |
| Session recovery | Attached: **PASS** / Cold restart: **FAIL** (`Antigravity process is not attached`) | `thread_resume`: **PASS** (attached client) | Attached: **PASS** / Cold restart: **FAIL** (`Copilot process is not attached`) |
| Process exit / RSS | `returncode=0`, `217.59 MB` max RSS | Completed cleanly in `11s`, `137.42 MB` max RSS (no exit `137`!) | `returncode=0`, `203.92 MB` max RSS |

### Key Provider Findings
- **Antigravity (`agy 1.6.1`) update:** Unlike the earlier M4 trace where `run_command` was denied internally without surfacing an ACP prompt, in this probe `agy acp --stdio` **did** surface a `tool_call` permission request for `run_command` (`echo AGY_CMD_OK`), which our probe's deny-by-default resolver cancelled. *(Minor probe-script note: `file_modification.permission_requests_seen` and `command_execution.permission_requests_seen` shared a list reference in the first scratch script run; the `run_command` callback occurred during the command-execution turn.)*
- **Codex (`openai-codex 0.179.0`) real adapter defect discovered:** Previous exit `137` did **not** reproduce (historical cause remains unexplained; max RSS was `137.42 MB`). However, [adapter.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/providers/codex/adapter.py#L132-L135) only inspects `getattr(payload, "turn", None)` for `final_response` and `usage`, missing the streamed `item/agentMessage/delta` text and `thread/tokenUsage/updated` notifications — causing `output=""` and `usage_value=null` even when Codex succeeded and wrote `codex_probe.txt`.
- **Copilot (`1.0.129`):** Remains the most proven ACP coding backend (passed both M4 two-task DAG in `40.2s` / `203 MB` RSS and this Phase C single-session probe). Shell execution remains intentionally denied under write-scoped sessions.
- **Cold-restart ACP recovery limitation:** Both `AntigravityACPProvider.resume_session()` and `CopilotACPProvider.resume_session()` only work on an already-attached subprocess (`self._transports`).

---

## 4. Phase D — Final Acceptance Matrix

| Check | Command / Evidence | Result |
| --- | --- | --- |
| Git baseline & hygiene | `391973a`, `Desktop/` untouched, no push performed, no forbidden files | **PASS** |
| DB backup intact | `backend/agentos.db.bak.20261219T172136Z` (167,936 B) untouched | **PASS** |
| Routing policy | `ACTIVE_ROUTING_MODE: free_only` (`paid_api_usage.enabled=False`) | **PASS** |
| Stray provider processes | `pgrep -fl 'agy acp\|copilot --acp\|codex app-server'` → `NONE (clean)` | **PASS** |
| Lint | `.venv/bin/ruff check app alembic/versions/f6a4b1c3d507_add_v3_eligibility_and_memory.py` | **PASS** (`All checks passed!`) |
| Full pytest suite | `.venv/bin/pytest -q` | **PASS** (`75 passed, 2 skipped, 9 warnings in 16.89s`) |
| Wheel build & fresh venv | `agentos-0.1.0-py3-none-any.whl` (`112` files, zero tests/DBs/backups) | **PASS** |
| CLI from 3 cwds | `agentos --help` & `python -m app --help` from `backend/`, repo root, `/tmp` | **PASS** |
| Antigravity MCP stdio sim | Spawned from `/tmp` with only `command`, `args`, `env` → `21` tools, `0` errors | **PASS** |
| Actual Antigravity app MCP | `~/.gemini/config/mcp_config.json` written; requires full app restart | **PENDING_USER_RESTART** |

---

## 5. Stop Gate

Per instructions, work stops here after Phase D. **Do not begin the new AgentOS interactive coding CLI** until:
1. Antigravity is fully restarted and passes the 6-step application-side MCP acceptance check above.
2. (Recommended follow-up before relying on Codex for autonomous coding) Fix `CodexSDKProvider.send_message()` delta text & `thread/tokenUsage/updated` extraction.
