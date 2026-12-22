> **Audit Provenance:** Role D — Product Design & Terminal UX Architect | Subagent Conversation ID: `c959877c-ae74-4c0d-a406-ed93910899c1` | Source: `transcript_full.jsonl` line `55` (`48,271` chars recovered verbatim, zero findings omitted or modified) | Summary counts: 20 findings (D-01..D-20): 0 BLOCKER, 2 CRITICAL, 8 HIGH, 7 MEDIUM, 3 LOW. | Recovery status: Original parent inbox delivery was complete; verified byte-for-byte against `transcript_full.jsonl`.

# Role D — Product Design & Terminal UX Architecture Audit Report

**Target:** `/Users/rishabhkapur/Desktop/agentos` (current working tree, read-only audit)  
**Scope:** `backend/app/tui/shell.py` (all 913 lines), `backend/app/cli.py`, `backend/app/workforce/{orchestrator,manager,permissions,workflows}.py`, `backend/app/credentials/onboarding.py`, `backend/app/workspaces/{proposals,integration}.py`, `backend/app/memory/markdown_store.py`, `backend/app/providers/codex/adapter.py`, `backend/app/core/dag_scheduler.py`, `backend/pyproject.toml`, `docs/cli/*.md`, `PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md`  
**Audit Posture:** Strictly read-only, evidence-based. No files modified.

---

## Independent Verification of Phase 4.5 Findings

| # | Phase 4.5 Item | Classification | Exact Code Evidence |
|---|---|---|---|
| #1 | `.agentos/` dirty merge UX (`MarkdownMemoryStore.initialize()` dirties repos without `.gitignore`, causing `apply()` to fail into `MERGE_FAILED`) | **CONFIRMED** | `backend/app/tui/shell.py:293` calls `MarkdownMemoryStore(self.project_root).initialize()`. `backend/app/memory/markdown_store.py:80-118` creates `.agentos/memory`, `.agentos/rules`, `.agentos/context` without updating `.gitignore` or `.git/info/exclude`. `backend/app/workspaces/integration.py:441-446` runs `git status --porcelain` (which flags untracked `.agentos/` and `__pycache__/`) and raises `GitIntegrationError` without listing dirty paths. `backend/app/workspaces/proposals.py:677-688` transitions to `MERGE_IN_PROGRESS` *before* the dirty-tree check, then transitions to `MERGE_FAILED`. |
| #3 | Rehydrated worker ID mismatch (`W-c27acbe1` → `W-53d2336a`) | **CONFIRMED** | `backend/app/workforce/manager.py:210` generates `worker_id = f"W-{uuid.uuid4().hex[:8]}"` and stores it only in memory + `AuditLog` (`manager.py:232-241`), never on the `Session` row (`backend/app/database/models.py:174-190`). On restart, `rehydrate_from_db()` (`manager.py:391`) synthesizes `wid = f"W-{srow.id[:8]}"` from the session UUID instead of recovering the original `worker_id` from `AuditLog`. |
| #4 | Ollama listed under `Coding Agents` on restart | **CONFIRMED** | `WorkforceManager._ensure_provider()` (`backend/app/workforce/manager.py:146-163`) creates `Provider` rows without setting `capabilities_json` (omits `{"category": "inference"}`), unlike `InferenceModelRegistry` (`backend/app/inference/registry.py:88`). `AgentOSTerminal.render_banner()` (`backend/app/tui/shell.py:195-199`) classifies every provider where `category != "inference"` as a Coding Agent. The same flaw also classifies `mock-a`/`mock-b` (`capabilities_json={"mock": True}`, `backend/app/core/provider_registry.py:109`) as Coding Agents. |
| #5 | Banner counts dishonest/inaccurate (`Workforce: active=...`, `Session: active (0 open)`) | **CONFIRMED** | `backend/app/tui/shell.py:225-226` prints `Workforce: active={len(self.orchestrator.workforce.list_workers())}` — counting *all* workers (completed, cancelled, closed, rehydrated), whereas `ChiefOrchestrator.summarize_workspace()` (`backend/app/workforce/orchestrator.py:211-214`) correctly counts only `status in {"assigned", "running"}`. Additionally, `shell.py:216` hardcodes `Session: active ({active_sessions} open)` even when `active_sessions == 0`. |
| #7 | Interactive TTY unverified | **CONFIRMED** | `backend/app/tui/shell.py:883-913` uses bare `input_fn or input` with no `prompt_toolkit`, no `readline`, no history, no completion, and no `SIGWINCH`/resize handling. Both TUI test suites use mocked input rather than a real PTY: `backend/app/tests/test_milestone10_tui.py:54` (`term.run_loop(input_fn=...)`), `test_milestone10_tui.py:77` (`CliRunner().invoke(..., input=...)`), and `backend/app/tests/test_phase4_native_workspace_cli.py:66` (`term.run_loop(input_fn=...)`). |

---

## Executive Summary of Findings

| Severity | Count | Finding IDs |
|---|---|---|
| **BLOCKER** | 0 | — |
| **CRITICAL** | 2 | D-01, D-02 |
| **HIGH** | 8 | D-03, D-04, D-05, D-06, D-07, D-08, D-09, D-10 |
| **MEDIUM** | 7 | D-11, D-12, D-13, D-14, D-15, D-16, D-17 |
| **LOW** | 3 | D-18, D-19, D-20 |

*Note on severity:* D-01 and D-02 are rated **CRITICAL** because they directly break core trust/safety promises of the terminal product: `/permission READ_ONLY` or `PLAN` silently executes a writable Codex session, and `/run real` creates untracked `.agentos/` files that cause `/apply` to trap approved proposals in `MERGE_FAILED`.

---

## Detailed Findings

### D-01 — `/permission` mode is ignored by Codex real coding runs (`READ_ONLY` / `PLAN` still run `workspace_write`)
- **ID:** D-01
- **Role:** Role D
- **Severity:** CRITICAL
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:351-357` (`_run_real_coding_turn`)
  - `backend/app/tui/shell.py:858-869` (`/permission` handler)
  - `backend/app/providers/codex/adapter.py:146-160` (`CodexSDKProvider.create_session`)
  - `docs/cli/PERMISSIONS.md:5-10`
- **Description:** The shell displays `Permission: READ_ONLY` / `PLAN` / `ASK` / `AUTO_EDIT` and passes `"permission_mode": self.orchestrator.permission_guard.mode.value` to `adapter.create_session()`, but `CodexSDKProvider.create_session()` ignores `permission_mode` completely and hardcodes `sandbox=sdk.Sandbox.workspace_write`. `_run_real_coding_turn()` also never calls `self.orchestrator.permission_guard.check(...)` or asks for user confirmation in `ASK` mode before executing a mutating coding turn.
- **Evidence:**
  - `shell.py:355` passes `"permission_mode": self.orchestrator.permission_guard.mode.value`.
  - `codex/adapter.py:154-160` calls `self._codex.thread_start(cwd=..., sandbox=getattr(sdk, "Sandbox", None).workspace_write ..., thread_source="ci")` without reading `config.get("permission_mode")`.
  - `docs/cli/PERMISSIONS.md:7-9` promises `READ_ONLY` and `PLAN` deny edits and `ASK` requires confirmation.
  - Note: `antigravity/adapter.py` and `copilot/adapter.py` also have zero references to `permission_mode` (grep returned no matches).
- **Expected vs observed:** Expected `READ_ONLY`/`PLAN` to block writes or select a read-only sandbox and `ASK` to confirm before mutating turns. Observed all modes invoking writable `workspace_write` Codex turns with no preflight guard or confirmation prompt.
- **Impact:** Users who switch to `READ_ONLY` or `PLAN` to safely inspect or plan a repo can still have files silently modified in worktrees and checkpointed. Severe UX honesty and safety failure.
- **Recommended remediation:** Enforce `self.orchestrator.permission_guard.check("file_write", ...)` / confirmation prompt before `_execute_real()`, map `READ_ONLY`/`PLAN` to read-only SDK sandbox (or refuse coding edits explicitly), and clearly indicate in `render_banner()` and `/permission` output whether the active provider enforces sandbox mode natively.
- **Dependencies:** Provider adapter API alignment with Role B/C.
- **Concrete acceptance criteria:**
  1. Setting `/permission READ_ONLY` or `/permission PLAN` prevents `/run real codex` from running with `workspace_write` (either blocks with actionable message or passes read-only sandbox verified in unit test).
  2. Setting `/permission ASK` prompts for confirmation before mutating `/run real` in interactive TTY (and fails closed if non-TTY without explicit flag).
  3. Unit test asserts `CodexSDKProvider.create_session()` respects `permission_mode`.

---

### D-02 — AgentOS self-dirties target git repo with `.agentos/`, causing `/apply` dirty-tree trap & premature `MERGE_FAILED`
- **ID:** D-02
- **Role:** Role D
- **Severity:** CRITICAL
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:293` (`MarkdownMemoryStore(self.project_root).initialize()`)
  - `backend/app/tui/shell.py:607-620` (`/apply` handler)
  - `backend/app/memory/markdown_store.py:80-118` (`initialize`)
  - `backend/app/workspaces/proposals.py:667-699` (`apply`)
  - `backend/app/workspaces/integration.py:441-446` (`apply_merge`)
- **Description:** Running `/run real` creates an untracked `.agentos/` directory directly in the user's repository without updating `.gitignore` or `.git/info/exclude`. Later, `/apply <proposal-id> --allow-protected` transitions the proposal to `MERGE_IN_PROGRESS` *before* checking `git status --porcelain`. Because `.agentos/` is untracked, the guard rejects the merge, transitions the proposal to `MERGE_FAILED`, and prints only `[red]Apply blocked: Target repository has uncommitted changes; refusing to merge onto dirty working tree.[/red]` with no list of offending files or recovery steps.
- **Evidence:**
  - `shell.py:293` invokes `MarkdownMemoryStore(self.project_root).initialize()`.
  - `proposals.py:668-675` checks protected branch *before* `_transition(proposal, ProposalStatus.MERGE_IN_PROGRESS)` (line 677), whereas `apply_merge()`'s dirty-tree check (`integration.py:441-446`) runs *after* line 677 and triggers `MERGE_FAILED` (line 688).
  - Phase 4.5 acceptance report lines 90–91 confirmed users had to manually move `.agentos/` and `__pycache__/` out of the repo and create/approve a brand-new proposal to merge.
- **Expected vs observed:** Expected AgentOS's own metadata directory not to break its own merge flow, and preflight checks not to corrupt proposal status to `MERGE_FAILED`. Observed first-time users in repos without `.agentos/` ignored get trapped in `MERGE_FAILED` with an unactionable error.
- **Impact:** Breaks the flagship end-to-end workflow (`/run real` → `/approve` → `/apply`) on every clean repository lacking `.agentos/` in `.gitignore`.
- **Recommended remediation:**
  1. Write `.agentos/` to `.git/info/exclude` (or prompt to add `.agentos/` to `.gitignore`) during `MarkdownMemoryStore.initialize()`, OR ignore `.agentos/` only when verified untouched/owned by AgentOS.
  2. Move the dirty-tree and current-branch preflight checks in `proposals.py` *above* `_transition(proposal, ProposalStatus.MERGE_IN_PROGRESS)` so blocked applies leave proposals in `APPROVED`.
  3. Include offending dirty file paths and concrete remediation (`git status`, add `.agentos/` to `.gitignore` or `.git/info/exclude`) in the error message.
- **Dependencies:** `IntegrationProposalService` & `GitIntegrationManager` contract.
- **Concrete acceptance criteria:**
  1. In a clean git repo with no `.gitignore`, running `/run real` → `/approve` → `/apply --allow-protected` does not fail due to AgentOS-created `.agentos/` files.
  2. Applying against a genuinely dirty repo leaves proposal status as `APPROVED` (not `MERGE_FAILED`) and prints the exact dirty filenames plus a recovery hint.

---

### D-03 — No progress indicator, elapsed timer, or streaming output during long-running real provider turns
- **ID:** D-03
- **Role:** Role D
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:349-376` (`_run_real_coding_turn`)
  - `backend/app/providers/codex/adapter.py:181-225` (`send_message`)
- **Description:** During `_run_real_coding_turn()`, the terminal prints one line (`Running real senior agent provider=...`) and then blocks synchronously on `asyncio.run(_execute_real())` with zero spinner, zero heartbeat/elapsed timer, zero status updates, and zero streamed text — even though `CodexSDKProvider.send_message()` already consumes `async for notification in handle.stream():` and receives `item/agentMessage/delta` events in real time.
- **Evidence:**
  - Repo-wide grep for `\.status(`, `Progress(`, `Spinner` in `backend/app/tui/` and `backend/app/cli.py` returned zero hits.
  - `codex/adapter.py:192-210` buffers `delta_chunks` internally and returns only after stream completion.
  - `PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md:78` records `45s total` across two dependent real Codex turns with zero interim feedback.
- **Expected vs observed:** Expected live spinner/elapsed time and optional streamed event/delta preview (e.g., current tool/step, elapsed seconds) during multi-second agent turns. Observed complete terminal silence for tens of seconds, indistinguishable from a hang.
- **Impact:** Users assume the CLI froze and press `Ctrl+C`, which triggers D-10 (orphaned DB state and abrupt termination).
- **Recommended remediation:** Add an optional `on_event` / `on_delta` callback parameter to `send_message()` and wrap `_execute_real()` in `console.status(...)` (interactive TTY) or periodic heartbeat lines (non-TTY) displaying elapsed time and latest normalized event type.
- **Dependencies:** Provider adapter callback signature.
- **Concrete acceptance criteria:**
  1. During a simulated 3s streaming turn, TTY output updates with a spinner/elapsed timer and at least one intermediate event status before completion.
  2. Non-TTY piped output emits clean non-ANSI progress lines without spinner control codes.

---

### D-04 — `/apply` missing from `SLASH_COMMANDS` (`/help`), docs, and fails on `--allow-protected` flag ordering; 5 commands silently report `Unknown command` when args omitted
- **ID:** D-04
- **Role:** Role D
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:40-77` (`SLASH_COMMANDS`, 36 entries — `/apply` absent)
  - `backend/app/tui/shell.py:436-438` (`/help`)
  - `backend/app/tui/shell.py:607-669` (`/apply`, `/pause`, `/resume`, `/approve`, `/deny`)
  - `backend/app/tui/shell.py:880` (`Unknown command` fallback)
  - `docs/cli/USER_GUIDE.md:14-17`
- **Description:**
  1. `/apply` is implemented at `shell.py:607` but completely omitted from `SLASH_COMMANDS` (lines 40–77), so `/help` never lists the command required to merge approved proposals.
  2. `docs/cli/USER_GUIDE.md:14-17` omits `/apply`, `/run`, and `/plan` (and `/research` does not exist anywhere in `shell.py` or `docs/cli/`).
  3. `/apply` parses `pid = tokens[0]` (`shell.py:609`), so `/apply --allow-protected <id>` treats `--allow-protected` as the proposal ID and fails.
  4. Five handlers guard with `if cmd == "/..." and arg:` (`/apply` line 607, `/pause` line 622, `/resume` line 630, `/approve` line 647, `/deny` line 659). Running any of them with no arguments falls through to `Unknown command: /apply. Type /help.` (line 880).
- **Evidence:** Direct inspection of `shell.py:40-77`, `607-669`, `880` and `docs/cli/USER_GUIDE.md:14-17`.
- **Expected vs observed:** Expected `/help` and docs to list every implemented command, flags to parse regardless of position, and missing arguments to print `Usage: /cmd <required-arg>`. Observed hidden `/apply`, positional flag trap, and misleading `Unknown command` errors.
- **Impact:** Users cannot discover how to merge (`/apply`), run (`/run`), or supply required arguments without reading source code.
- **Recommended remediation:** Define a single declarative command registry (`name`, `usage`, `category`, `summary`, `handler`) driving `SLASH_COMMANDS`, `/help`, and tab completion; parse `/apply` args via `shlex`/option scanning; handle empty args with explicit `Usage:` hints for all commands.
- **Dependencies:** None.
- **Concrete acceptance criteria:**
  1. Every slash command handled in `_handle_slash()` appears in `/help` with category, description, and argument syntax.
  2. Calling `/apply`, `/pause`, `/resume`, `/approve`, or `/deny` with no args prints `Usage:` (never `Unknown command`).
  3. `/apply --allow-protected <id>` and `/apply <id> --allow-protected` both succeed identically.

---

### D-05 — High cognitive load across 36 flat slash commands + inconsistent ID domains + truncated IDs incompatible with lookup
- **ID:** D-05
- **Role:** Role D
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:40-77` (36 commands)
  - `backend/app/tui/shell.py:265, 777` (prints `t.id[:8]`)
  - `backend/app/tui/shell.py:436-438` (unformatted `/help` dump)
  - `backend/app/tui/shell.py:524` (`/tasks` prints full UUID)
  - `backend/app/tui/shell.py:622-669, 752-761, 816-837`
  - `backend/app/core/dag_scheduler.py:134-146, 173-185` (`self.db.get(Task, task_id)` requires full UUID)
  - `docs/cli/USER_GUIDE.md:15-17` (labels everything `<id>`)
- **Description:**
  - `/help` prints 36 commands as one flat space-separated string with zero descriptions or grouping.
  - Lifecycle commands accept incompatible ID types with no documentation:
    - `/worker`, `/logs`, `/cancel` → **worker ID** (`W-...`)
    - `/pause` → **task ID** (full 36-char UUID)
    - `/resume` → **task ID**, falling back to **session ID**
    - `/approve`, `/deny` → **approval ID**, falling back to **proposal ID**
    - `/diff`, `/apply` → **proposal ID**
    - `/routing` → **task ID**
  - `_plan_and_report()` (line 265) and `/dag` (line 777) display truncated 8-character IDs (`t.id[:8]`), but `DAGScheduler.pause()`/`resume()` use exact primary-key lookup (`db.get(Task, task_id)`), so pasting an ID from `/dag` fails with `"Task not found"`.
- **Expected vs observed:** Expected grouped help with descriptions, consistent ID resolution (accepting unique short prefixes), and clear argument names (`<worker-id>`, `<task-id>`, `<proposal-id>`). Observed ungrouped 36-command wall, ambiguous `<id>` labels, and broken copy-paste from `/dag`.
- **Impact:** Severe friction and repeated failed commands during normal task orchestration.
- **Recommended remediation:** Group `/help` into sections (Core, Execution, Approvals, Inspection, Config), accept unique ID prefixes for tasks/proposals/sessions/workers, show exact entity types in usage strings, and consider `/cancel` accepting either worker ID or task ID with explicit echo of what was matched.
- **Dependencies:** D-04 command registry.
- **Concrete acceptance criteria:**
  1. `/help` renders a grouped Rich table with command, args, and one-line description.
  2. Passing the 8-char prefix shown in `/dag` to `/pause` / `/resume` resolves uniquely (or reports ambiguity clearly).
  3. `/help <command>` prints detailed usage and examples.

---

### D-06 — Rehydrated worker IDs mutate across restarts & break references to previous logs/audits
- **ID:** D-06
- **Role:** Role D
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/workforce/manager.py:210` (`worker_id = f"W-{uuid.uuid4().hex[:8]}"`)
  - `backend/app/workforce/manager.py:232-241` (writes `worker_id` only to `AuditLog`)
  - `backend/app/workforce/manager.py:359-411` (`rehydrate_from_db`, line 391 `wid = f"W-{srow.id[:8]}"`)
  - `backend/app/database/models.py:174-190` (`Session` has no `worker_id` column)
- **Description:** Before restart, a worker is created with a random ID like `W-c27acbe1`. After restart, `rehydrate_from_db()` ignores the `worker_created` `AuditLog` entry and synthesizes `W-<session_id[:8]>` (e.g., `W-53d2336a`). Any user who noted `worker=W-c27acbe1` from `/run real` output gets `KeyError: 'Worker not found: W-c27acbe1'` from `/worker`, `/logs`, and `/cancel`.
- **Evidence:** Direct code match with Phase 4.5 finding #3 (`PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md:77, 123, 133`). Also, rehydrated `history` contains only `[f"rehydrated session={srow.id} status={srow.status}"]` (`manager.py:407`), losing original history entries.
- **Expected vs observed:** Expected stable worker IDs across restarts (e.g., `W-<session_id[:8]>` from creation, or persisted `worker_id` column). Observed ID changes silently on every restart.
- **Impact:** Breaks session continuity, operator runbooks, and `/worker` / `/logs` / `/cancel` after restart.
- **Recommended remediation:** Derive `worker_id = f"W-{session_row.id[:8]}"` at creation time in `create_worker()` (zero schema migration needed) or persist `worker_id` in DB and reconstruct `history` from `AuditLog`.
- **Dependencies:** None (if deriving deterministically from `session_row.id[:8]`).
- **Concrete acceptance criteria:**
  1. Creating a worker, closing `AgentOSTerminal`, reopening against the same SQLite DB, and running `/worker <original-id>` and `/logs <original-id>` succeeds with the identical worker ID.

---

### D-07 — Banner & status output misrepresent active workforce, session state, provider categories, and memory
- **ID:** D-07
- **Role:** Role D
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:93-113` (`_memory_summary`)
  - `backend/app/tui/shell.py:181-236` (`render_banner`)
  - `backend/app/tui/shell.py:541-547` (`/usage`, `/cost`)
  - `backend/app/workforce/manager.py:146-163` (`_ensure_provider`)
  - `backend/app/core/provider_registry.py:109` (`mock-a`/`mock-b` metadata)
- **Description:** Multiple banner/status fields are inaccurate or misleading:
  1. `Workforce: active={len(list_workers())}` (`shell.py:225-226`) counts completed/cancelled/closed/rehydrated workers instead of `assigned`/`running` (contradicting `/team` via `orchestrator.py:211-214`).
  2. `Session: active ({active_sessions} open)` (`shell.py:216`) hardcodes `active` even when `0 open`.
  3. `Coding Agents:` (`shell.py:195-199`) includes `ollama` (because `manager.py:146-163` omits `capabilities_json={"category": "inference"}`) and `mock-a`/`mock-b` (`provider_registry.py:109` sets `{"mock": True}`).
  4. `Inference Workers:` fallback (`shell.py:224`) tells users `ollama/groq/gemini (run /models)`, but `/models` (`shell.py:476-488`) only reads existing DB rows and performs zero discovery.
  5. `render_banner()` (`shell.py:182`), `/dag` (`shell.py:764`), `/messages` (`shell.py:805`), and `/run` (`shell.py:596`) query `self.db.query(Project).first()`, ignoring `--project` / `self.project_root` when multiple projects share a DB.
  6. `_memory_summary()` (`shell.py:93-113`) runs macOS-only `vm_stat` with hardcoded 16 KB page size and hardcoded `"(8 GB class)"` label (wrong on Intel Macs, >8 GB Macs, Linux, Windows).
  7. `/usage` and `/cost` (`shell.py:545`) hardcode `PaidAPI=DISABLED` rather than reading `InferenceConfig`.
- **Expected vs observed:** Expected every metric in the status banner to reflect real scoped project state and accurate hardware/provider classification. Observed inflated active counts, misclassified providers, wrong-project reads on multi-project DBs, and hardcoded strings.
- **Impact:** Erodes operator trust; misleads users into thinking dead workers are running or Ollama is a senior coding agent.
- **Recommended remediation:** Filter banner `active=` by `{"assigned", "running"}` and show `total=` separately; display `idle` when `active_sessions == 0`; set explicit `category` in `_ensure_provider()` (and exclude `mock` from real coding agents); scope queries to `self._resolve_project()`; compute total RAM/page size dynamically (e.g., `sysctl` / `os.sysconf`) without hardcoding `"(8 GB class)"`; read paid API flag dynamically in `/usage`.
- **Dependencies:** Backfill/normalize existing `Provider.capabilities_json` rows on startup or migration.
- **Concrete acceptance criteria:**
  1. With 2 completed and 1 running worker, banner shows `active=1 total=3`.
  2. `ollama` appears under `Inference Workers`, never `Coding Agents`; `mock-a`/`mock-b` are omitted or labeled `(mock)`.
  3. Launching `agentos --project /repoB` against a DB containing `/repoA` displays `/repoB`'s name, branch, and DAG.

---

### D-08 — Interactive terminal lacks line editing, history, tab-completion, resize handling, and TTY-aware prompting
- **ID:** D-08
- **Role:** Role D
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:883-913` (`run_loop`)
  - `backend/pyproject.toml:6-16` (no `prompt_toolkit` dependency)
  - `backend/app/tests/test_milestone10_tui.py:54, 77`
  - `backend/app/tests/test_phase4_native_workspace_cli.py:66`
- **Description:** `AgentOSTerminal.run_loop()` reads commands via raw `input("agentos> ")` with no `prompt_toolkit` and no `readline` import. Users have no up/down arrow command history (even within a session), no persistent history across restarts, no tab completion for 36 slash commands or IDs, no multiline editor (only fragile `"""` / trailing `\` loops), and no `SIGWINCH` resize handling. Furthermore, no automated test exercises a real PTY (`pty.openpty()` or `pexpect`).
- **Evidence:** Grep for `prompt_toolkit|readline|SIGWINCH|get_terminal_size` across `backend/app/tui/` and `backend/app/cli.py` returned zero matches; `pyproject.toml:6-16` omits `prompt_toolkit`.
- **Expected vs observed:** Expected modern CLI UX (arrow history, persistent `~/.agentos/history`, slash-command completion, clean Ctrl+R/Ctrl+C/Ctrl+D handling, PTY-tested). Observed raw `input()` where pressing ↑ prints `^[[A` on standard builds without implicit readline linkage.
- **Impact:** Below baseline expectations for a daily-driver developer terminal tool; interactive TTY behavior remains unverified in CI.
- **Recommended remediation:** Add `prompt_toolkit` (optional fallback to stdlib `readline` + plain `input()` when `not sys.stdin.isatty()`) with persistent history, slash-command/subcommand completer, and clean piped-stdin detection so piped mode skips decorative prompts cleanly. Add a PTY smoke test using stdlib `pty`.
- **Dependencies:** `pyproject.toml` dependency decision (or stdlib `readline` zero-dep fallback).
- **Concrete acceptance criteria:**
  1. Interactive PTY test confirms arrow-key history, Ctrl+C recovery without exit, Ctrl+D clean exit, and slash-command rendering.
  2. Piped stdin (`printf '/status\n/exit\n' | agentos`) executes cleanly without ANSI escape corruption or hanging.

---

### D-09 — First-run onboarding disconnect & silent mock execution in `agentos run`
- **ID:** D-09
- **Role:** Role D
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/cli.py:140-149` (`root_callback`)
  - `backend/app/cli.py:184-233` (`run`, `_run_objective`, `_interactive_prompt`)
  - `backend/app/cli.py:274-277` vs `1840-1856` (`providers` vs `providers list`)
  - `backend/app/tui/shell.py:246-281` (bare objective plans only)
  - `backend/app/tui/shell.py:590-605` (`/run` mock default)
- **Description:**
  1. Running `agentos` on a fresh machine bypasses `agentos setup` completely and drops straight into `AgentOSTerminal` with `Coding Agents: none registered` and no first-run hint to run `agentos setup`.
  2. Typing a natural-language objective at `agentos>` only *plans* a DAG (`_plan_and_report()`), without printing a clear next-step hint telling the user to run `/run real codex` (or `/run` for mock).
  3. `agentos run "<objective>"` (`cli.py:201-220`) and legacy `agentos run --interactive` (`cli.py:222-233`) silently create mock providers (`mock-a`, `mock-b`) and print green `●` results with **zero disclosure** that execution was mocked!
  4. `agentos providers` (`cli.py:274-277`) invokes `providers_status()` (coding agents only), whereas `agentos providers list` (`cli.py:1840-1856`) discovers all 3 categories (coding, inference, research) — inconsistent with `docs/cli/PROVIDER_SETUP.md`.
- **Expected vs observed:** Expected first-run guidance toward `agentos setup`, explicit `[MOCK]` warnings whenever mock providers run, clear next-step callouts after planning, and consistent `agentos providers` behavior. Observed confusing onboarding cliff and deceptive green output on mock runs.
- **Impact:** New users either think `agentos run` actually edited their repo (it didn't — it ran mocks) or stare at a planned DAG inside `agentos` wondering why nothing executed.
- **Recommended remediation:** Detect uninitialized DB / zero configured providers on interactive bare `agentos` and print a one-line `Tip: run 'agentos setup' to discover providers & configure keys.` Print next-step guidance after `_plan_and_report()`. Label `agentos run` clearly as `[MOCK]` (or require `--mock` flag) and route `--interactive` to `AgentOSTerminal`. Make `agentos providers` default to `providers_list_cmd()`.
- **Dependencies:** None (coordinate with `docs/cli/USER_GUIDE.md` updates).
- **Concrete acceptance criteria:**
  1. Fresh DB launch prints a concise setup suggestion without blocking non-TTY scripts.
  2. `agentos run` clearly warns `[MOCK]` (or rejects without `--mock`).
  3. After typing an objective in `agentos>`, output explicitly tells the user how to execute the next ready task (`/run real <provider>` vs `/run` mock).

---

### D-10 — `Ctrl+C` during real coding turns, raw tracebacks in CLI, and misleading `/exit` persistence claim
- **ID:** D-10
- **Role:** Role D
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:372-376` (`asyncio.run(_execute_real())` exception path)
  - `backend/app/tui/shell.py:432-434` (`/exit`)
  - `backend/app/tui/shell.py:907-909` (`KeyboardInterrupt` handler)
  - `backend/app/cli.py:386` (`providers test --real` unhandled `asyncio.run`)
  - `backend/app/cli.py:185-233, 252, 283, 318, 2057, 2112` (unwrapped provider discovery calls)
- **Description:**
  1. Pressing `Ctrl+C` during `_run_real_coding_turn()` raises `KeyboardInterrupt` (not `Exception`), bypassing line 374 and bubbling to `run_loop` line 907. The worker record remains stuck in memory with `status="created"` and the SQLite `Session` row stays open forever (no cancellation status written, no cleanup hint).
  2. On provider failure (`shell.py:374-376`), the worker/session rows created at lines 326–334 are similarly left orphaned in `"created"` status, and the error prints only `Real coding run failed: {exc}` with no recovery hint (e.g., `codex login`, `agentos doctor`).
  3. `agentos providers test <p> --real` (`cli.py:386`) has zero `try/except`, emitting a raw Python traceback on SDK/auth/network failures.
  4. `/exit` (`shell.py:433`) unconditionally prints `"Session state persisted in SQLite. Goodbye."` even though `history`, `compacted_summary`, `permission_mode`, and `reasoning_profile` are strictly in-memory and lost on exit (`shell.py:129-136`).
- **Expected vs observed:** Expected graceful interruption marking sessions/workers `cancelled`/`failed`, actionable recovery hints instead of raw tracebacks, and accurate exit messaging. Observed orphaned DB rows, raw tracebacks, and overstated persistence claims.
- **Impact:** Leaves ghost open sessions polluting the banner (`Session: active (N open)`) and confuses users on restarts and errors.
- **Recommended remediation:** Catch `BaseException` (specifically `KeyboardInterrupt`) inside `_run_real_coding_turn()` to mark worker/session `cancelled` or `failed` with reason and commit; wrap `providers test --real` and discovery errors with friendly messages + `agentos doctor` hint; persist or truthfully describe which settings survive `/exit`.
- **Dependencies:** None.
- **Concrete acceptance criteria:**
  1. Simulated exception or `KeyboardInterrupt` in `_run_real_coding_turn()` transitions the worker and `Session` row to `failed`/`cancelled` instead of leaving `created`.
  2. `agentos providers test codex --real` with a failing adapter exits non-zero with a clean one-line error + remediation hint (no Python traceback).

---

### D-11 — `/diff` viewer lacks syntax highlighting, diff stats, header context, pager, and safe markup escaping
- **ID:** D-11
- **Role:** Role D
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:671-685` (`/diff`)
  - `backend/app/cli.py:994-1004` (`integration diff`)
- **Description:** `/diff <proposal-id>` prints `self.console.print(proposal.diff_text or "[dim]No diff[/dim]")` directly. It lacks Rich `Syntax(..., "diff")` coloring, diff hash/branch/status/verification header (compare `cli.py:1002`), file/line summary stats, pager support for large diffs, and `markup=False` (Rich interprets `[...]` brackets inside code diffs such as Python type hints or Rust attributes as style tags, potentially corrupting or swallowing text!). Also `/diff` with no arg caps silently at `proposals[:5]` (`shell.py:681`) without indicating truncation.
- **Evidence:** `shell.py:677` (`self.console.print(proposal.diff_text or "[dim]No diff[/dim]")`) and `shell.py:681` (`for p in proposals[:5]:`).
- **Expected vs observed:** Expected colored, escaped, paginated diff with proposal metadata and explicit `showing 5 of N` notice. Observed raw unescaped text dump and silent list truncation.
- **Impact:** Hard to review real diffs accurately before approving merges — undermines human-in-the-loop review quality.
- **Recommended remediation:** Render diffs via `rich.syntax.Syntax(proposal.diff_text, "diff", theme="ansi_dark", line_numbers=False)` with a header panel (ID, branches, diff hash, status) and `console.pager()` when lines > terminal height; print `...and N more` when list exceeds 5.
- **Dependencies:** None.
- **Concrete acceptance criteria:**
  1. Diff containing literal `[red]foo[/red]` or `dict[str, int]` renders verbatim without Rich stripping brackets.
  2. `/diff <id>` displays branch names, status, and `diff_hash[:12]` alongside syntax-highlighted diff.

---

### D-12 — In-memory `permission_mode` and `reasoning_profile` silently reset on restart (unlike `routing_mode`)
- **ID:** D-12
- **Role:** Role D
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:131-137` (`__init__`)
  - `backend/app/tui/shell.py:147-161` (`_load_routing_mode`)
  - `backend/app/tui/shell.py:839-869` (`/reasoning`, `/permission`)
- **Description:** `/mode` persists `routing_mode_changed` to `AuditLog` and reloads it on startup (`shell.py:147-161`). By contrast, `/permission` and `/reasoning` mutate only in-memory objects and silently revert to `ASK` and `BALANCED` every time `agentos` restarts.
- **Evidence:** Direct inspection of `shell.py:135-136, 849, 865`.
- **Expected vs observed:** Expected consistent persistence (or explicit "(session only)" suffix on `/permission` and `/reasoning` output). Observed silent reset across restarts.
- **Impact:** Users who set `AUTO_EDIT` or `DEEP` (or `PLAN`) are surprised when the setting vanishes after restarting.
- **Recommended remediation:** Either persist `reasoning_profile` to `AuditLog` (keeping `permission_mode` session-scoped or defaulting to safer mode with explicit notice) and label ephemeral modes clearly in command output.
- **Dependencies:** None.
- **Concrete acceptance criteria:**
  1. Either `/reasoning` persists across restart via `AuditLog` or both `/permission` and `/reasoning` explicitly note `(this session only)` when set.

---

### D-13 — Workflow keyword routing substring false positives & `default_branch="main"` mismatch
- **ID:** D-13
- **Role:** Role D
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/workforce/orchestrator.py:40-60` (`_select_workflow_id`)
  - `backend/app/workforce/orchestrator.py:131-147` (`ensure_project`)
  - `backend/app/tui/shell.py:163-179` (`_ensure_project`)
- **Description:**
  1. `_select_workflow_id()` uses raw substring checks: `"bug"` matches `"debug"`, `"fix"` matches `"prefix"`/`"fixture"`, `"doc"` matches `"docker"`, `"add "` requires a trailing space.
  2. `ChiefOrchestrator.ensure_project()` (`orchestrator.py:141`) hardcodes `default_branch="main"`, while `AgentOSTerminal._ensure_project()` (`shell.py:173`) detects `_current_git_branch(self.project_root)`. When a user first types an objective (which calls `orchestrator.plan_objective()` → `orchestrator.ensure_project()`), repos whose default branch is `master` or `develop` are wrongly registered with `default_branch="main"`.
- **Evidence:** Lines `orchestrator.py:42-60, 141` vs `shell.py:173`.
- **Expected vs observed:** Expected word-boundary matching and real git default branch detection. Observed substring collisions and hardcoded `"main"`.
- **Impact:** Wrong workflow templates selected silently and failed proposal targets on non-`main` repositories.
- **Recommended remediation:** Use word-boundary regexes (`\b...\b`) in `_select_workflow_id()`, display the chosen workflow clearly with override hint (`/workflow`), and share `_current_git_branch()` in `ChiefOrchestrator.ensure_project()`.
- **Dependencies:** None.
- **Concrete acceptance criteria:**
  1. `"Add docker fixture"` routes to `feature_development` (not `bug_investigation_repair` or `documentation_generation`).
  2. Initializing a repo on branch `master` via natural-language objective stores `project.default_branch == "master"`.

---

### D-14 — `/workflow <spec>` proposes a custom workflow with no way to approve or save it from the shell
- **ID:** D-14
- **Role:** Role D
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:781-802` (`/workflow`)
  - `backend/app/workforce/workflows.py:350-406` (`propose_custom_workflow`, `save_custom_workflow`)
- **Description:** Running `/workflow <custom spec>` displays `"Proposed custom workflow 'custom_...' (3 steps; not saved until approved)."` However, `shell.py` discards the `proposal` object immediately after printing and provides zero command or flag to inspect steps or approve/save it.
- **Evidence:** `shell.py:795-799` never stores `proposal` on `self` or in DB; no caller of `save_custom_workflow()` exists in `shell.py` or `cli.py`.
- **Expected vs observed:** Expected an actionable follow-up flow (e.g., `/workflow save <id>` or interactive confirmation). Observed a dead-end message promising an approval flow that does not exist.
- **Impact:** Advertised custom-workflow feature is unusable from the terminal.
- **Recommended remediation:** Store pending workflow proposal in memory (with step preview) and add `/workflow save` (or inline Y/N prompt in TTY) calling `save_custom_workflow(..., approved=True)`.
- **Dependencies:** None.
- **Concrete acceptance criteria:**
  1. Running `/workflow <spec>` prints the proposed steps and tells the user how to save or discard it.
  2. Approving writes `<project>/.agentos/workflows/<id>.json` and lists it as `custom=yes` in `/workflow`.

---

### D-15 — Stale/contradictory CLI docs, wrong `/graph` command hint, and stale `"deferred Phase 3"` labels
- **ID:** D-15
- **Role:** Role D
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:701` (`python -m app graph index`)
  - `backend/app/cli.py:1849, 1887, 2086, 2149` (`deferred Phase 3`)
  - `docs/cli/USER_GUIDE.md` (20 lines), `ARCHITECTURE.md` (10 lines), `PERMISSIONS.md` (19 lines), `PROVIDER_SETUP.md` (12 lines), `TROUBLESHOOTING.md` (7 lines)
- **Description:**
  1. `/graph` (`shell.py:701`) tells users to run `python -m app graph index` instead of `agentos graph index` (which fails outside `backend/`).
  2. `cli.py:1849, 1887, 2086, 2149` still label research providers `"Credential Onboarding Only — Execution Phase 3"` / `"deferred_phase_3"`, contradicting `docs/cli/ARCHITECTURE.md:9` which says Phase 3 `ResearchEngine` exists.
  3. `docs/cli/` totals only 68 lines across all 5 files, missing `/apply`, `/run`, `/plan`, and ~14 top-level CLI subcommand groups (`tasks`, `integration`, `sessions`, `workspaces`, `routing`, `usage`, `mcp`, `graph`, `memory`, `context`, `logs`, `approve`, `queue`, `run`).
- **Evidence:** Direct inspection of all 5 `docs/cli/*.md` files and exact lines in `shell.py` and `cli.py`.
- **Expected vs observed:** Expected consistent user-facing command names, accurate capability status, and complete quickstart/reference docs. Observed stale developer-phase labels and missing commands.
- **Impact:** Confuses users trying to follow hints or docs from the installed `agentos` binary.
- **Recommended remediation:** Change `/graph` hint to `agentos graph index`; update Phase 3 labels to accurately reflect current execution status (verified vs blocked by `FREE_ONLY`); expand `docs/cli/USER_GUIDE.md` with the real end-to-end workflow (`/plan` → `/run real` → `/diff` → `/approve` → `/apply`).
- **Dependencies:** D-04 command registry.
- **Concrete acceptance criteria:**
  1. Zero occurrences of `python -m app` in user-facing hints inside `shell.py` or `cli.py`.
  2. `docs/cli/USER_GUIDE.md` matches the exact command list from `shell.py` and top-level `cli.py`.

---

### D-16 — `cli.py:db()` bypasses Alembic migrations with `Base.metadata.create_all()`
- **ID:** D-16
- **Role:** Role D
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/cli.py:110-112` (`db()`)
  - `docs/cli/TROUBLESHOOTING.md:5`
- **Description:** Every CLI invocation calls `Base.metadata.create_all(bind=engine)`, which creates missing tables on fresh installs but cannot apply column/constraint migrations or detect an outdated Alembic revision on existing databases. Users upgrading versions receive cryptic SQLAlchemy `OperationalError: no such column` tracebacks instead of a migration hint.
- **Evidence:** `cli.py:110-112` contains no Alembic check.
- **Expected vs observed:** Expected upgrade-safe schema check with actionable hint (e.g., `alembic upgrade head`) or auto-migration prompt. Observed silent `create_all()`.
- **Impact:** Broken upgrades for returning users.
- **Recommended remediation:** On startup, compare current DB Alembic revision against head (when DB already exists) and print an actionable upgrade message if mismatched.
- **Dependencies:** Role A/DB migration policy.
- **Concrete acceptance criteria:**
  1. Running `agentos status` against an older-schema SQLite DB prints a clear human-readable upgrade instruction rather than a raw SQLAlchemy traceback.

---

### D-17 — `agentos` vs `agentos setup` & duplicate `providers` commands create unclear onboarding entry points
- **ID:** D-17
- **Role:** Role D
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/cli.py:248-336` (`providers status|discover|doctor`)
  - `backend/app/cli.py:1840-1856` (`providers list`)
  - `backend/app/cli.py:2046-2102` (`setup`)
  - `backend/app/cli.py:2104-2152` (`doctor`)
- **Description:** Users face redundant/diverging commands: `agentos providers` vs `agentos providers list` vs `agentos providers status` vs `agentos providers discover` vs `agentos providers doctor` vs `agentos doctor` vs `agentos setup`. Some cover only coding agents (legacy M2/M3 commands) while newer commands cover coding + inference + research, with no deprecation note or unified help text explaining which to use.
- **Evidence:** Direct inspection of `cli.py:248-336, 1840-1856, 2046-2152`.
- **Expected vs observed:** Expected a single coherent command mental model (`setup`, `connect`, `disconnect`, `providers`, `doctor`). Observed two generations of overlapping commands with different data coverage.
- **Impact:** New users run `agentos providers` expecting to see Ollama/Groq/Gemini and see only coding agents.
- **Recommended remediation:** Point `agentos providers` default callback at `providers_list_cmd()`, clarify legacy commands in docstrings, and mention `agentos doctor` for full diagnostics.
- **Dependencies:** Coordinate with D-09.
- **Concrete acceptance criteria:**
  1. `agentos providers` and `agentos providers list` return the same grouped 3-category view.

---

### D-18 — Multiline input mode (`"""` / `\`) has no escape hint and silently drops buffered lines on `EOFError`
- **ID:** D-18
- **Role:** Role D
- **Severity:** LOW
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:889-906` (`run_loop`)
- **Description:** Entering `"""` or trailing `\` switches the prompt to `... ` with no instruction on how to finish or cancel, and an `EOFError` during multiline entry jumps straight to `break` (line 911), silently discarding lines already typed.
- **Evidence:** `shell.py:889-911`.
- **Expected vs observed:** Expected a brief hint (`Enter """ on its own line to send, Ctrl+C to cancel`) and warning on dropped buffered input.
- **Impact:** Minor annoyance/data loss during multiline prompt entry.
- **Recommended remediation:** Print a dim one-line hint when entering `"""` mode and warn if `EOFError` interrupts non-empty buffered lines.
- **Dependencies:** None (subsumed if D-08 adopts `prompt_toolkit` multiline mode).
- **Concrete acceptance criteria:**
  1. Entering `"""` prints the termination hint; `Ctrl+C` cancels cleanly without exiting the shell.

---

### D-19 — Provider table column widths & wide Rich tables lack responsive/compact formatting
- **ID:** D-19
- **Role:** Role D
- **Severity:** LOW
- **Confidence:** STRONGLY INDICATED
- **Affected paths/symbols/lines:**
  - `backend/app/cli.py:1810-1833` (`_render_provider_group_table`: 7 columns including `Detail`)
  - `backend/app/cli.py:925-943` (`integration_proposals`: 7 columns including full UUIDs)
  - `backend/app/cli.py:1953-1973` (`credentials_status`: 8 columns)
- **Description:** Several Rich tables render 7–8 wide columns (with un-truncated 36-char UUIDs and free-text `Detail` strings), which will wrap heavily on standard 80-column terminals; none set `overflow="fold"` / compact UUIDs / column `no_wrap` hints. (Rated `STRONGLY INDICATED` rather than `CONFIRMED` because visual wrapping at 80 cols was not rendered in a live PTY.)
- **Evidence:** Direct inspection of column definitions in `cli.py:925-943, 1810-1833, 1953-1973`.
- **Expected vs observed:** Expected readable layout at 80–100 columns. Likely heavy vertical wrapping on narrow terminals.
- **Impact:** Reduced scannability in standard terminal panes / tmux splits.
- **Recommended remediation:** Abbreviate long UUIDs in table lists (keep full ID in `inspect`) or switch to `box.SIMPLE` + `min_width`/`overflow` tuning; verify at 80-col width.
- **Dependencies:** None.
- **Concrete acceptance criteria:**
  1. `agentos providers list`, `agentos setup`, and `agentos doctor` render cleanly without broken headers at `COLUMNS=80`.

---

### D-20 — Accessibility: color-only status cues in `_status_badge` / ANSI output lack `NO_COLOR` / non-color legend verification
- **ID:** D-20
- **Role:** Role D
- **Severity:** LOW
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/cli.py:902-913` (`_status_badge`)
  - `backend/app/tui/shell.py:214-236, 368-376, 619`
- **Description:** Most status badges use text words (`APPROVED`, `MERGED`, `MERGE_FAILED`) which is good for accessibility, and Rich respects `NO_COLOR` automatically when using `Console()`. However, `cli.py:219` uses `●` as a sole icon indicator (`[green]●[/green] {result}`) and there is no explicit high-contrast/screen-reader-friendly mode or automated `NO_COLOR=1` check.
- **Evidence:** `cli.py:219, 902-913`.
- **Expected vs observed:** Expected clear text labels/prefixes (`OK`, `WARN`, `FAIL`) alongside colors and `NO_COLOR=1` compatibility.
- **Impact:** Minor accessibility gap for screen-reader users and monochrome terminals.
- **Recommended remediation:** Replace bare `●` with `[OK]` / explicit status text and add a simple `NO_COLOR=1` test assertion ensuring clean plain-text output.
- **Dependencies:** None.
- **Concrete acceptance criteria:**
  1. Running `NO_COLOR=1 agentos status` produces zero ANSI escape sequences and readable text labels.

---

## Summary Recommendation Order (Before External Release)
1. **Must-fix first (safety & core workflow):** **D-01** (enforce `permission_mode` in real coding runs), **D-02** (eliminate `.agentos/` dirty-merge trap + preflight before `MERGE_IN_PROGRESS`).
2. **Core product trust & usability:** **D-06** (stable worker IDs across restart), **D-07** (honest banner counts, provider categories, project scoping, RAM detection), **D-04** & **D-05** (unified `/help`, `/apply` listed, arg parsing, prefix ID matching), **D-09** (first-run setup hint + explicit `[MOCK]` labels).
3. **Interactive polish & reliability:** **D-03** (progress spinner/streaming during Codex runs), **D-10** (clean `Ctrl+C`/exception DB cleanup + no raw tracebacks), **D-08** (`prompt_toolkit`/readline + real PTY smoke test), **D-11** (highlighted safe `/diff`).
4. **Consistency & docs:** **D-12** through **D-20**.

*(No files were modified during this audit.)*
