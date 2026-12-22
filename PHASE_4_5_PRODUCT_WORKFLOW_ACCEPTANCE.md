# AgentOS Phase 4.5 — Real Product Workflow Acceptance Report

**Date:** 2026-12-20
**Status:** Evidence report complete — **awaiting external review** (do NOT start five-role production audit)
**Git state:** `HEAD` on `main` at **`39acf93`**; rescue branch **`rescue/phase45-accidental-commit`** preserved at **`e157fd0`**; no commit, push, or merge performed on AgentOS repo.
**Live DB (read-only):** `backend/agentos.db` untouched — revision `a7b5c2d4e608`, `31` tables, `PRAGMA integrity_check == ok`.

---

## 1. Accidental Commit Recovery & Safeguards

During the first attempt at Step 2A, zsh failed glob expansion on `/tmp/agentos_phase45.db*` before `cd /tmp/agentos_phase45_repo` ran, causing `git commit -m "Initial calculator project"` (`e157fd0`) to execute in `/Users/rishabhkapur/Desktop/agentos`.

Recovery performed losslessly:
1. Verified repo root (`/Users/rishabhkapur/Desktop/agentos`), branch (`main`), `HEAD` (`e157fd0`), parent (`39acf93`), and no existing `rescue/*` branches.
2. Created preserved rescue branch **`rescue/phase45-accidental-commit`** pointing to **`e157fd0`** (retained until external review).
3. Ran `git reset --mixed 39acf93` (NO `git reset --hard`, NO `git clean`).
   - Verified `HEAD=39acf93` and `rescue/phase45-accidental-commit=e157fd0`.
   - Verified all 27 Phase 4 files remained intact in the working tree.
4. Confirmed `test_calculator.py` did not exist in `39acf93` and removed only `/Users/rishabhkapur/Desktop/agentos/test_calculator.py`.
5. Restored `README.md` from `39acf93` via `git show 39acf93:README.md > README.md`.
6. Inspected `Desktop/agentos/backend/app/cli.py`: `size=0`, **`mtime=Dec 19 17:29:34 2026`** (pre-existing from prior day, NOT created by the Dec 20 command). Left `Desktop/` completely untouched.

Current `git status --short`:
- Modified: `.agentos/implementation_state.json`, `backend/app/cli.py`, `backend/app/tests/test_milestone10_tui.py`, `backend/app/tui/shell.py`, `backend/app/workforce/manager.py`, `backend/app/workforce/orchestrator.py`, `backend/app/workforce/parallel.py`, `docs/implementation/roadmap.md`
- Untracked: `AGENTOS_NATIVE_WORKSPACE_ACCEPTANCE.md`, `Desktop/` (pre-existing), `PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md`, `backend/app/tests/test_phase4_*.py`, `backend/app/workforce/`, `docs/cli/`, `docs/workforce/`

---

## 2. Genuine Bugs Caught & Fixed (with Regression Tests)

1. **`backend/app/tui/shell.py` (`MarkdownMemoryStore.initialize`):**
   - Bug: Called `MarkdownMemoryStore(self.project_root).initialize(project)` → `TypeError` because `initialize()` takes no `project` argument.
   - Fix: Changed to `MarkdownMemoryStore(self.project_root).initialize()`.
   - Regression test: `test_markdown_memory_initialize_api_matches_shell_caller` in `test_phase4_native_workspace_cli.py`.
2. **`backend/app/workforce/orchestrator.py` (`_select_workflow_id`):**
   - Bug: Instructions starting with `"Add ..."` mentioning `"tests"` routed to `test_generation_coverage` instead of `feature_development`.
   - Fix: Added `"add "` to the `feature_development` verb list checked before `"test"`.
   - Regression test: `test_select_workflow_id_routes_add_verb_to_feature_development` in `test_phase4_workflows_orchestrator.py`.
3. **`backend/app/tui/shell.py` (`_run_real_coding_turn`):**
   - Bug caught live: Selected `Implement Feature` (`PLANNED`) directly before its prerequisite `Architecture & Plan` (`READY`) completed, triggering `WorkspaceDependencyMergeError`.
   - Fix: Switched to `DAGScheduler(self.db).get_ready_tasks(project.id)` so execution strictly respects DAG dependencies.
4. **Targeted support additions:**
   - `backend/app/workforce/parallel.py`: added `"real_tool_execution"` mode label and `intervals_epoch` wall-clock timestamps.
   - `backend/app/workforce/manager.py`: added `rehydrate_from_db()` for restart persistence.
   - `backend/app/tui/shell.py`: added `/apply <proposal-id> [--allow-protected]` and `SessionService.continue_session()` fallback on `/resume`.

---

## 3. Ruff, Full Pytest & Wheel Verification

- **Ruff:** `All checks passed!` (`backend/app`, `backend/alembic/env.py`, `backend/alembic/versions/a7b5c2d4e608_add_provider_credentials.py`)
- **Full pytest (after bug fixes + regression tests):** **`122 passed, 2 skipped in 19.30s`** (0 failures, 0 warnings)
- **Skipped tests (opt-in live provider flags):**
  - `test_milestone4_real_provider.py:27` (`AGENTOS_REAL_M4_TEST=1`)
  - `test_milestone6_inference.py:655` (`AGENTOS_REAL_M6_OLLAMA_TEST=1`)
- **Wheel build & install:**
  - `agentos-0.1.0-py3-none-any.whl` (`281,068` bytes, sha256 `adce358f796f7b89bf873bb914548cf8f9ec15b1c4eb5d6fcb6c200ea5afab14`) installed into `backend/.venv`.
  - Earlier wheel check from `/tmp` verified `INSTALLED_FIXES_VERIFIED_OK`.

---

## 4. Real Native-CLI Coding Workflow Evidence (Disposable `/tmp/agentos_phase45_repo`)

Every disposable-repo command ran with `set -euo pipefail`, no unquoted globs, explicit `pwd` + `git rev-parse --show-toplevel` guards, and `AGENTOS_DATABASE_URL="sqlite:////tmp/agentos_phase45.db"`.

- **Initial commit on disposable `main`:** `e20a22a` (`calculator.py`, `test_calculator.py`, `README.md`)
- **Project ID:** `b0a53794-9207-40b3-84c9-1506bed5ea23`
- **Workflow ID:** `feature_development` (5 persisted DAG tasks)
  - `6b694644-adf8-48fd-8828-727c7a3a6617` (`Architecture & Plan`, `senior_architect`, `READY` → `COMPLETED`)
  - `76dffe14-60c4-4436-94e3-b99c16e8106d` (`Implement Feature`, `backend_developer`, depends on `6b694644`, `PLANNED` → `VERIFYING`)
  - `619cfe3d` (`Generate & Verify Tests`, depends on `76dffe14`, `PLANNED`)
  - `4fbac0f2` (`Update Documentation`, depends on `76dffe14`, `PLANNED`)
  - `9035740a` (`Independent Code Review`, depends on `619cfe3d, 4fbac0f2`, `PLANNED`)
- **Real Senior Agent Turns (Codex SDK, ChatGPT account auth, zero OpenAI API key):**
  1. `W-da802e94` (`senior_architect`) | AgentOS session `874947f0-50bc-4b93-86fc-ceba65d12f6a` | Codex session `01a2942f-c9d6-7521-bbdb-71e1f5520ecf` | turn `01a2942f-cea8-74c0-be7c-e1329a19ce39` | branch `agentos/task-6b694644` | commit `b341fb3` | proposal `6b27d4e2-82f8-4382-8f61-37103e0b62e3` (`diff=390b4e0f60ef`, later `REJECTED` via `/deny`)
  2. `W-c27acbe1` (`backend_developer`) | AgentOS session `53d2336a-e27b-4941-acfa-7b34cabc7fb0` | Codex session `01a29430-16e9-7352-90ee-9f6e6b941700` | turn `01a29430-170a-7833-885e-c1126b6dab55` | branch `agentos/task-76dffe14` | commit `c3b4623` | proposal `8a2384e0-cbec-446b-b02d-c0e56b89238d` (`diff=3624675c155a`, `READY_FOR_REVIEW`)
- **Duration (both dependent real Codex turns + verification):** `45s` total.
- **Files modified on `agentos/task-76dffe14`:**
  - `PLAN.md` (added by step 1)
  - `calculator.py` (added `subtract(a, b)` and `divide(a, b) -> float` with `ZeroDivisionError` docstring)
  - `test_calculator.py` (added `test_subtract`, `test_divide`, `test_divide_by_zero` covering normal, negative, float, and zero division)
  - `README.md` (updated supported ops & division-by-zero docs)
  - Note: `__pycache__/*.pyc` files were also staged in the task worktree commit (minor hygiene finding).
- **Worktree pytest:** **`5 passed in 0.01s`**
- **Approval Gate Evidence:**
  - Unapproved `/apply 8a2384e0-...` → **Blocked**: `must be APPROVED before apply (status=READY_FOR_REVIEW)`
  - `/approve 8a2384e0-...` → `APPROVED`
  - `/apply 8a2384e0-...` (no `--allow-protected`) → **Blocked**: `Target branch 'main' is protected`
  - `/apply 8a2384e0-... --allow-protected` → **Blocked**: `Target repository has uncommitted changes` (untracked `.agentos/` + `__pycache__/`; transitioned proposal to `MERGE_FAILED`)
  - After moving `.agentos/` and `__pycache__/` out of the clean temp repo and creating/approving refreshed proposal `8ebf6655-a532-4148-a494-0a77a46278b9`: **`MERGED`** at commit **`8c6965af3a7c89c5d28121fa430e75e5b6c97312`**!
- **Post-merge pytest on `main`:** **`5 passed in 0.00s`**

---

## 5. Bounded Local Ollama `gemma3:1b` Delegation

- **Worker ID / Session ID:** `W-28d41835` / `0e09f934-6451-4ae1-a271-e8bddf91ee9e`
- **Context bundle checksum:** `aa81ecbaf9b11893` | **Estimated tokens:** `166`
- **Observed usage:** `prompt_tokens=218`, `completion_tokens=160`, `total_tokens=378`
- **Latency:** `3784.4 ms` (`keep_alive=0`, zero paid spend)
- **Quality gate (`WorkerOutputValidator`, required terms `["subtract", "divide", "ZeroDivisionError"]`):** **`quality_passed=true`**, `requires_escalation=false`

---

## 6. Genuine Parallel Tool Execution (`real_tool_execution`)

Strictly separated from simulated async concurrency, hosted provider concurrency, and local coding-agent concurrency:

- **Execution mode label:** `real_tool_execution`
- **Tasks:** Two independent `ToolBroker` `read_file` tasks against `/tmp/agentos_phase45_repo` (`calculator.py` vs `test_calculator.py` + `README.md`)
- **Max observed concurrency:** **`2`**
- **Temporal overlap:** **`0.0809 seconds`**
  - Task `22805f75`: `[1797782589.9642181, 1797782590.046081]` (`calc: ok`)
  - Task `3e61505a`: `[1797782589.9651709, 1797782590.049024]` (`tests_docs: ok/ok`)
- **Temp DB integrity check:** `ok` | **Process RSS:** **`85.55 MB`**

---

## 7. Restart Persistence & Usability Commands

Closed `agentos` and restarted against `/tmp/agentos_phase45.db`:
- `/status`, `/tasks`, `/workers`, `/worker W-53d2336a`, `/logs W-53d2336a`, `/dag`, `/sessions`, `/messages`, `/reasoning`, `/permission`, `/deny 6b27d4e2-...`, `/cancel W-53d2336a`, `/exit` all succeeded against real persisted SQLite records.
- Persisted tasks (9), sessions (4), artifacts (`ee723c90-...`), and worker history were preserved cleanly without duplicate workflow creation.
- Free system memory observed during runs: `59–151 MB free` (8 GB Apple Silicon Mac).

---

## 8. Honest Limitations & Findings Observed (Not Fixed Here)

1. **`MarkdownMemoryStore.initialize()` dirties repos without `.gitignore`:** Creates untracked `.agentos/` inside target repos, causing `apply()`'s dirty-tree guard to reject merging until `.agentos/` is ignored or removed.
2. **Task worktree commits included `__pycache__/*.pyc`:** The disposable repo had no `.gitignore`, so checkpointing committed bytecode caches alongside source edits.
3. **Rehydrated worker ID mismatch & banner counts:** `rehydrate_from_db()` derives `W-<session_id[:8]>` (e.g. `W-53d2336a`) rather than the original in-memory `W-c27acbe1`, and the banner displays `Workforce: active=<total_rehydrated>` rather than only `assigned`/`running`.
4. **Provider category label on restart:** `WorkforceManager._ensure_provider("ollama")` omitted `capabilities_json={"category": "inference"}`, causing the restarted banner to list `ollama` under `Coding Agents`.
5. **Codex token usage payload empty on these turns:** `ProviderTurn.usage_json` recorded `{}` on turns `01a2942f-cea8` and `01a29430-170a` (recorded honestly as empty, never fabricated).
6. **Hosted providers unconfigured & real multi-provider concurrent coding deferred:** No hosted API keys exist locally; 8 GB Mac defaults remain `1` coding agent and `1` local Ollama worker.
7. **Unverified via interactive TTY:** Commands were exercised via piped stdin into the installed `agentos` binary rather than a human PTY session. `SessionService.continue_session()` was not invoked with a live `backend` kwarg during this script (already covered in Phase 1 tests).
8. **Rescue branch retained:** `rescue/phase45-accidental-commit` (`e157fd0`) has NOT been deleted.
