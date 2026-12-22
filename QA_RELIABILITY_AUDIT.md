> **Audit Provenance:** Role C — QA, Reliability & Test Engineering | Subagent Conversation ID: `996dfc80-abd2-41c1-887f-30ca32c03ad3` | Source: `transcript_full.jsonl` line `84` (`50,955` chars recovered verbatim, zero findings omitted or modified) | Summary counts: 19 findings (C-01..C-19): 0 BLOCKER, 3 CRITICAL, 10 HIGH (`C-04`–`C-12`, `C-19`), 6 MEDIUM, 0 LOW (note: original verdict text writes `9 HIGH` while listing 10 IDs `C-04`–`C-12`, `C-19`; original wording is preserved verbatim below). | Recovery status: Original parent inbox delivery was truncated (`<truncated 2185 bytes>` mid-`C-19`); full report recovered 100% verbatim from `transcript_full.jsonl`.

# Role C — QA, Reliability & Test Engineering Audit Report (AgentOS)

**Target:** `/Users/rishabhkapur/Desktop/agentos` (current working tree, `HEAD` = `39acf93` on `main`)  
**Mode:** Independent, read-only audit (no repository files or databases modified)  
**Test Suite Snapshot (per Phase 4.5 doc + static inspection):** 41 test files (`135` `def test_` functions counted across `backend/app/tests/`), 2 opt-in skipped live-provider tests (`test_milestone4_real_provider.py:28`, `test_milestone6_inference.py:656`), `139` mock/patch/monkeypatch references, `41` weak `assert True` / `assert ... is not None` lines.

---

## Independent Verification of Phase 4.5 Findings

| Prompt Ref | Phase 4.5 Doc Ref | Status | Exact Evidence |
|---|---|---|---|
| **#1** `.agentos/` dirty merge | §8 item 1 | **CONFIRMED** | `backend/app/tui/shell.py:293` calls `MarkdownMemoryStore(self.project_root).initialize()` unconditionally on every real coding turn, creating untracked `.agentos/` inside target repos lacking `.gitignore`. `GitIntegrationManager.apply_merge()` (`backend/app/workspaces/integration.py:441-446`) runs raw `git status --porcelain` (does not ignore `.agentos/` or `__pycache__/`), blocking merge and transitioning the proposal to `MERGE_FAILED` (`proposals.py:688`). |
| **#2** `__pycache__` staged in commits | §8 item 2 | **CONFIRMED** | `WorkspaceService.checkpoint_successful_changes()` (`backend/app/services/workspace_service.py:169`) and `preserve_failed_changes()` (`workspace_service.py:150`) run `git add -A` with no ignore filter. `VerificationRunner._run_command()` (`backend/app/workspaces/verification.py:106-113`) executes `pytest` without `PYTHONDONTWRITEBYTECODE=1`. *Distinction:* the AgentOS repo itself does **not** track `__pycache__`/`*.pyc` (verified via `git ls-files` and `git diff-tree 39acf93`), though it **does** track `.agentos/implementation_state.json`. |
| **#3** `rehydrate_from_db` worker ID mismatch | §8 item 3 | **CONFIRMED** | `WorkforceManager.create_worker()` (`backend/app/workforce/manager.py:210`) generates `W-{uuid.uuid4().hex[:8]}` and never persists it on `SessionRow`; `rehydrate_from_db()` (`manager.py:391`) synthesizes `W-{srow.id[:8]}`. Additionally, `shell.py:225-226` renders `active={len(self.orchestrator.workforce.list_workers())}` (all rehydrated/closed/cancelled workers) instead of filtering `{"assigned", "running"}` as `ChiefOrchestrator.summarize_workspace()` does (`orchestrator.py:211-213`). |
| **#6** Codex `usage_json` empty | §8 item 5 *(note: numbering mismatch vs prompt)* | **CONFIRMED** | `CodexSDKProvider.send_message()` (`backend/app/providers/codex/adapter.py:237-249`) returns `ProviderUsage` (a Pydantic model, not a `dict`). `shell.py:388` (and `:395`) checks `res.usage if isinstance(res.usage, dict) else {}`, which is **always `False`**, silently writing `{}`. Separately, `TaskDispatchService.dispatch()` (`backend/app/services/task_dispatch_service.py:486-494`) **never** assigns `turn.usage_json` at all. |
| **#8** 8 GB RAM pressure | §8 item 6 + §7 | **CONFIRMED** | Live `vm_stat` on this 8 GB Apple Silicon Mac reports `Pages free: 11971` (**~187.0 MB free**), `Pages active: 86820`, `Pages inactive: 74524` (**~1164.4 MB**), `Pages speculative: 11394` (**~178.0 MB**). `default_free_memory_mb()` (`backend/app/workforce/resources.py:64-82`) only counts `Pages free:`, hardcodes 16384-byte pages, and with `ResourceLimits.min_free_memory_mb=512` (`resources.py:35`) blocks **all** `CODING_AGENT` and `LOCAL_OLLAMA` admissions by default. |
| **#9** | *(not present)* | **UNCONFIRMED** | `PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md` §8 only contains items **1 through 8** (no item #9 exists in the report or markdown docs). |

*(Bonus verification of §8 item 4: `WorkforceManager._ensure_provider()` at `manager.py:146-163` omits `capabilities_json={"category": "inference"}`, causing `shell.py:195-204` to classify `ollama` under `Coding Agents`.)*

---

## Findings Summary Table

| ID | Severity | Confidence | Area | Title |
|---|---|---|---|---|
| **C-01** | CRITICAL | CONFIRMED | Migrations | Offline `--sql` migrations fail across 5 revisions (`c9d2a730f114`–`a7b5c2d4e608`) due to `sa.inspect(op.get_bind())` |
| **C-02** | CRITICAL | CONFIRMED | Concurrency / SQLite | Single SQLAlchemy `Session` shared across concurrent `asyncio` tasks in `DAGScheduler` and `ParallelWorkforceRunner` |
| **C-03** | CRITICAL | CONFIRMED | Reliability / Resources | `default_free_memory_mb()` only counts `Pages free:`, hardcodes 16 KB pages, blocks event loop, and starves 8 GB Macs |
| **C-04** | HIGH | CONFIRMED | Integration / State | `MERGE_FAILED` triggered by pre-flight dirty-tree/branch checks with no direct retry/apply path and `VERIFYING` task never completed on merge |
| **C-05** | HIGH | CONFIRMED | Worktree Lifecycle | Zero worktree removal/pruning (`git worktree remove` / `prune`) anywhere; leaks `/tmp/.agentos-worktrees/<task_id>` and breaks branch recreation |
| **C-06** | HIGH | CONFIRMED | Git Hygiene | `git add -A` stages `__pycache__/*.pyc` and `.agentos/` into task commits; `apply_merge()` dirty check disagrees with `inspect_worktree_status()` |
| **C-07** | HIGH | CONFIRMED | Outbox / Memory | `MemoryCoordinator.merge_proposal()` commits prematurely via `enqueue_outbox()`, lacks idempotency/locking, and `process_outbox(graph_store=None)` silently drops events as `completed` |
| **C-08** | HIGH | CONFIRMED | Task Lifecycle | `DAGScheduler` calls `asyncio.run()` inside sync control methods, catches `BaseException`, and races `CANCELLED` -> `PAUSED` |
| **C-09** | HIGH | CONFIRMED | Usage Telemetry | Codex `ProviderUsage` always discarded as `{}` in `shell.py:388,395` and never written in `task_dispatch_service.py:486-494` |
| **C-10** | HIGH | CONFIRMED | Install / Upgrade | Wheel excludes `alembic*`, runtime uses `Base.metadata.create_all()` instead of migrations, and installed `pytest 9.2.0` violates `pyproject.toml` pin `>=8.3,<9` |
| **C-11** | HIGH | CONFIRMED | Verification | `VerificationRunner` crashes on malformed `shlex.split`, swallows invalid `check_type` silently, returns `all_passed=True` on `skip_execution=True`, and writes bytecode into repos |
| **C-12** | HIGH | CONFIRMED | Backup / Recovery | No automated SQLite backup/restore tooling (manual `.bak` files left alongside live DB with WAL mismatch) |
| **C-13** | MEDIUM | CONFIRMED | Locks / TOCTOU | `WorkspaceLockManager._begin_immediate()` silently commits caller transactions; `reclaim_stale()` has check-then-act TOCTOU |
| **C-14** | MEDIUM | CONFIRMED | Messaging | `MessageService.deliver()` lacks claim/idempotency locking and leaves messages stuck in `delivered` if `acknowledge()` fails |
| **C-15** | MEDIUM | CONFIRMED | Workforce / Restart | `rehydrate_from_db()` synthesizes mismatched worker IDs; banner counts closed/cancelled workers as active and misclassifies `ollama` |
| **C-16** | MEDIUM | CONFIRMED | Resources / Races | `AdaptiveResourceManager` lacks locking, has double-release bypass risk, and `ParallelWorkforceRunner` silently exits when all tasks are backpressured |
| **C-17** | MEDIUM | CONFIRMED | Graph / Memory | `ProjectIndexer` never prunes deleted files, collides on `path.stem` across packages, and `MarkdownMemoryStore` backups overwrite within 1-second granularity |
| **C-18** | MEDIUM | CONFIRMED | TUI / UX Correctness | `shell.py:424` reads non-existent `checkpoint.get('changed_files')` and bypasses `transition_task()` when setting task statuses |
| **C-19** | HIGH | CONFIRMED | Test Quality | Major coverage & assertion gaps (source-code grep test, cancel test that never cancels, zero `MERGE_FAILED` tests, zero concurrent session tests, divergent `expire_on_commit` / PRAGMA setup) |

---

## Detailed Findings

### C-01 — Offline Alembic `--sql` migrations fail across 5 revisions
- **ID:** C-01
- **Role:** Role C
- **Severity:** CRITICAL
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/alembic/versions/c9d2a730f114_add_message_reply_link.py:22-23,29,46-47,53`
  - `backend/alembic/versions/d4e2f8a1b305_add_milestone_5_workspace_integration.py:22-23,199-200`
  - `backend/alembic/versions/e5f3a9b2c406_add_milestone_6_inference_routing.py:22-23,179-180`
  - `backend/alembic/versions/f6a4b1c3d507_add_v3_eligibility_and_memory.py:22-23,128-129`
  - `backend/alembic/versions/a7b5c2d4e608_add_provider_credentials.py:22-23,70-71`
  - `backend/app/tests/test_alembic_database_url.py:166-172` (explicitly works around this by testing only `3b9182ebb27b:4d1713ecb7b2`)
- **Description:** Five migrations call `sa.inspect(op.get_bind())` unconditionally in both `upgrade()` and `downgrade()`. In offline (`--sql`) mode, `op.get_bind()` returns a `MockConnection`, which SQLAlchemy cannot inspect.
- **Evidence / Reproduction:**
  - `cd backend && .venv/bin/alembic upgrade head --sql` fails at `c9d2a730f114_add_message_reply_link.py:23` with: `sqlalchemy.exc.NoInspectionAvailable: No inspection system is available for object of type <class 'sqlalchemy.engine.mock.MockConnection'>`.
  - `cd backend && .venv/bin/alembic upgrade c9d2a730f114:head --sql` fails identically at `d4e2f8a1b305_add_milestone_5_workspace_integration.py:23`.
- **Expected vs Observed:** `alembic upgrade head --sql` should emit full DDL script without requiring a live DB connection; instead it crashes at `c9d2a730f114` and every subsequent revision.
- **Impact:** Cannot generate reviewable SQL scripts for DBA/production rollout, CI drift validation, or Postgres migration dry-runs.
- **Recommended remediation:** Guard inspection with `if not context.is_offline_mode():` (or avoid live inspection in new migrations) and provide deterministic offline DDL paths for `upgrade()`/`downgrade()`. Do not silently break existing checksummed revision IDs. Add a test asserting `alembic upgrade head --sql` exits 0 for both SQLite and PostgreSQL URLs.
- **Dependencies:** Alembic `context.is_offline_mode()`.
- **Acceptance criteria:** `alembic upgrade head --sql` and `alembic downgrade head:base --sql` succeed with exit code 0 for SQLite and PostgreSQL dialect URLs without touching any DB file.

---

### C-02 — Single SQLAlchemy `Session` shared across concurrent `asyncio` tasks
- **ID:** C-02
- **Role:** Role C
- **Severity:** CRITICAL
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/core/dag_scheduler.py:323` (`asyncio.create_task(self._execute_task(task))` sharing `self.db`)
  - `backend/app/services/task_dispatch_service.py:48,126-138,256,317,406,494` (commits on shared `self.db` inside async permission callbacks and event persistence)
  - `backend/app/workforce/parallel.py:76,124,181,220,222,253,279` (`asyncio.create_task(self._run_one(...))` sharing `self.db` and passing live ORM `Task` instances to `executor(task)`)
  - `backend/app/database/session.py:19-20` (`check_same_thread=False`, `expire_on_commit=False` on `SessionLocal`, whereas tests often use default `expire_on_commit=True`)
- **Description:** Both `DAGScheduler.run()` and `ParallelWorkforceRunner.run_dag()` execute multiple coroutines concurrently while sharing one SQLAlchemy `Session`. SQLAlchemy `Session` is not safe for concurrent interleaved commits/rollbacks across coroutines. When one task calls `commit()` or `rollback()` across an `await` boundary, it commits or rolls back another task's uncommitted mutations and can corrupt session identity state.
- **Evidence:**
  - `dag_scheduler.py:217-295` runs concurrently via `asyncio.create_task` at line 323 while calling `self.db.commit()` at lines 226, 252, 265, 276, 286, 293, and `TaskDispatchService._resolve_permission()` (`task_dispatch_service.py:126-138`) commits approvals during async callbacks.
  - `parallel.py:124` loads `task = self.db.get(Task, task_id)` inside `_run_one` and passes that live ORM object to `executor(task)` while `run_dag` commits on lines 181, 220, 279.
- **Expected vs Observed:** Each concurrent worker task should own an isolated short-lived `Session` (or serialized DB write gateway); instead all concurrent tasks share one mutable `Session`.
- **Impact:** Under real concurrent async DB writes, causes partial commits, unintended rollbacks of sibling tasks, `InvalidRequestError`/`DetachedInstanceError`, lost updates, or SQLite lock errors.
- **Recommended remediation:** Pass a `session_factory: sessionmaker[Session]` (not a live `Session`) into `DAGScheduler` and `ParallelWorkforceRunner`, creating a dedicated session per task coroutine and committing atomic state transitions cleanly. Pass detached Pydantic snapshots or IDs to `executor` instead of live ORM `Task` objects.
- **Dependencies:** Refactoring constructor signatures of `DAGScheduler`, `ParallelWorkforceRunner`, and callers.
- **Acceptance criteria:** New stress test with 4+ concurrent tasks performing DB writes, one failing and rolling back mid-execution, completes with zero session errors and preserves all sibling tasks' committed state.

---

### C-03 — `default_free_memory_mb()` mismeasures macOS memory, hardcodes 16 KB pages, and blocks the event loop
- **ID:** C-03
- **Role:** Role C
- **Severity:** CRITICAL
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/workforce/resources.py:35-36` (`min_free_memory_mb=512`, `pressure_memory_mb=768`)
  - `backend/app/workforce/resources.py:64-82` (`default_free_memory_mb()`)
  - `backend/app/workforce/resources.py:127,155,179` (called synchronously in `snapshot()`, `should_unload_ollama_model()`, `admit()`)
- **Description:**
  1. Only parses `Pages free:` (line 75 checks `or line.startswith("Pages inactive:")` and then ignores it on line 76!). On macOS, `Pages free` is routinely 50–200 MB because macOS caches files in `inactive` / `speculative` / `purgeable` pages.
  2. Hardcodes `16384` byte page size (Apple Silicon), wrong by 4× on Intel Macs (4096 bytes).
  3. Runs `subprocess.run(["vm_stat"], timeout=2)` synchronously on every `admit()` / `snapshot()`, blocking the asyncio event loop for up to 2 seconds per call.
  4. Returns `None` on Linux/Windows without fallback (disabling memory guards entirely on non-macOS hosts).
- **Evidence:** Live `vm_stat` output on this machine: `Pages free: 11971` (~187.0 MB), `Pages inactive: 74524` (~1164.4 MB), `Pages speculative: 11394` (~178.0 MB). Against `min_free_memory_mb=512`, `admit(CODING_AGENT)` and `admit(LOCAL_OLLAMA)` return `admitted=False` immediately on real macOS hosts even with >1.5 GB reclaimable RAM. Phase 4.5 §7 recorded `59–151 MB free`.
- **Expected vs Observed:** Memory probe should compute reclaimable available RAM (`free + inactive + speculative` or `kern.memorystatus_vm_pressure_level` / `os.sysconf` / `/proc/meminfo`), parse actual page size from `vm_stat` header, and run off-loop or with a short TTL cache.
- **Impact:** Default `AdaptiveResourceManager` starves all local Ollama and coding-agent workloads on 8 GB Macs in production (tests missed this because every test passes a stubbed `memory_probe=lambda: 2048.0`).
- **Recommended remediation:** Parse dynamic `page size of (\d+) bytes` from `vm_stat`, include `Pages inactive` + `Pages speculative` (or query macOS memory pressure level directly), add `/proc/meminfo` fallback for Linux, cache readings (e.g. 1–2s TTL), and avoid blocking the event loop.
- **Dependencies:** None.
- **Acceptance criteria:** Unit tests cover real `vm_stat` outputs (Apple Silicon 16 KB and Intel 4 KB), Linux `/proc/meminfo`, and verify an 8 GB Mac with 187 MB free + 1.1 GB inactive is not falsely locked out; event-loop latency test verifies cached probe doesn't spawn `vm_stat` per call.

---

### C-04 — `MERGE_FAILED` triggered by pre-flight checks, no direct retry path, and merged tasks stay `VERIFYING`
- **ID:** C-04
- **Role:** Role C
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/workspaces/proposals.py:95-102,527,573-577,640-699`
  - `backend/app/workspaces/integration.py:433-446`
  - `backend/app/tui/shell.py:397-402,607-620`
- **Description:**
  1. `IntegrationProposalService.apply()` commits `MERGE_IN_PROGRESS` (`proposals.py:677-678`) **before** `apply_merge()` checks `current_branch != target_branch` (`integration.py:434`) or dirty working tree (`integration.py:441`). A trivial pre-flight condition transitions the proposal into `MERGE_FAILED` (`proposals.py:688`).
  2. Although `PROPOSAL_TRANSITIONS[MERGE_FAILED]` allows `APPROVED`, there is **no method** in `IntegrationProposalService` to transition `MERGE_FAILED -> APPROVED` (`apply()` rejects anything != `APPROVED` at line 640; `approve()` rejects anything != `READY_FOR_REVIEW` at line 527; `reject()` rejects `MERGE_FAILED` at line 573). Users must call `refresh_proposal()` (not exposed in TUI `/apply`) and re-approve, and `refresh_proposal()` doesn't clear `approved_diff_hash`/`approved_by`/`approved_at` when the diff is unchanged (`proposals.py:209-210`).
  3. After a successful merge (`proposals.py:701-716`), the associated `Task` (left in `VERIFYING` by `shell.py:401`) is **never** transitioned to `COMPLETED`, blocking downstream DAG tasks forever unless manually altered.
- **Evidence:** Phase 4.5 §4 observed `/apply 8a2384e0-... --allow-protected` failing on untracked `.agentos/` + `__pycache__/` and leaving the proposal in `MERGE_FAILED`, forcing creation of a brand-new proposal `8ebf6655-...` to merge. Grep for `MERGE_FAILED` across `backend/app/` confirms zero service retry methods and zero tests.
- **Expected vs Observed:** Pre-flight checks (target branch checkout, clean tree) should run *before* entering `MERGE_IN_PROGRESS`, `MERGE_FAILED` should have a clean retry/re-queue path (and TUI command), and merging a proposal should transition its `Task` from `VERIFYING -> COMPLETED` (or explicitly update state with audit log).
- **Impact:** Operators hit dead-end `MERGE_FAILED` proposals on benign dirty trees and stalled DAG workflows after successful merges.
- **Recommended remediation:** Move `current_branch` and clean-tree checks before `MERGE_IN_PROGRESS` transition; add `retry_merge()` or explicit `reopen_proposal()` clearing stale approval fields; expose `/refresh` or `/retry-proposal` in TUI; transition `Task` from `VERIFYING -> COMPLETED` inside `apply()` upon merge success.
- **Dependencies:** `IntegrationProposalService`, `GitIntegrationManager`, `AgentOSTerminal`.
- **Acceptance criteria:** Tests verify (a) dirty tree/wrong branch raises without entering `MERGE_FAILED`, (b) true merge failure enters `MERGE_FAILED` and can be cleanly retried/re-approved, and (c) successful `apply()` moves `VERIFYING` task to `COMPLETED` and unblocks dependent DAG tasks.

---

### C-05 — Zero worktree cleanup/pruning logic; leaks `/tmp/.agentos-worktrees/` and breaks branch recreation
- **ID:** C-05
- **Role:** Role C
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/services/workspace_service.py:51-60`
  - Whole `backend/app/` (grep for `worktree.*remove|worktree.*prune|cleanup_worktree` returned **0 matches**)
- **Description:** `WorkspaceService.create_or_resume()` places worktrees at `repository.parent / ".agentos-worktrees" / task.id` (so any repo under `/tmp/` creates `/tmp/.agentos-worktrees/<task_id>`). When recreating an existing directory (lines 57-58), it calls `shutil.rmtree(worktree_root)` without `git worktree remove --force` or `git worktree prune`. There is no cleanup hook on task completion, cancellation, or proposal merge.
- **Evidence:** `grep -rn "worktree.*remove\|worktree.*prune\|cleanup_worktree\|\.agentos-worktrees" backend/app/` returns only `backend/app/services/workspace_service.py:52`.
- **Expected vs Observed:** Worktrees should be removed via `git worktree remove` and pruned on completion/merge/cancellation (or via an explicit retention/GC command); instead they accumulate indefinitely on disk and leave orphaned metadata in `.git/worktrees/`. Also if the DB row is missing while branch `agentos/task-<id[:8]>` exists, `git worktree add -b` fails.
- **Impact:** Disk exhaustion, polluted `/tmp/.agentos-worktrees/` and `.git/worktrees/`, and broken retries when a branch name already exists.
- **Recommended remediation:** Implement `WorkspaceService.cleanup_worktree()` using `git worktree remove` + `git worktree prune`, invoke it post-merge / on cancel (with optional preserve-on-failure flag), expose `agentos workspace gc`, and handle pre-existing branches safely in `create_or_resume()`.
- **Dependencies:** `WorkspaceService`, `IntegrationProposalService`, `cli.py`.
- **Acceptance criteria:** Tests confirm (a) merged/cancelled worktrees are removed from filesystem and `git worktree list`, (b) `rmtree`-deleted worktree is pruned before re-adding, and (c) `gc` removes orphan directories without touching active worktrees.

---

### C-06 — `git add -A` stages `__pycache__/*.pyc` and `.agentos/`; dirty-tree check mismatch
- **ID:** C-06
- **Role:** Role C
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/services/workspace_service.py:150,169` (`git add -A`)
  - `backend/app/workspaces/integration.py:129-145` (`inspect_worktree_status` ignores `__pycache__/`, `*.pyc`, `.pytest_cache/`, `.ruff_cache/`, `.mypy_cache/`)
  - `backend/app/workspaces/integration.py:441-446` (`apply_merge` uses raw `git status --porcelain` with no ignore list)
  - `backend/app/tui/shell.py:293` (`MarkdownMemoryStore(self.project_root).initialize()`)
- **Description:**
  1. `checkpoint_successful_changes()` and `preserve_failed_changes()` blindly run `git add -A`, committing generated `__pycache__/*.pyc`, `.pytest_cache/`, and untracked `.agentos/` state into task branches when target repos lack a `.gitignore`.
  2. `inspect_worktree_status()` treats cache files as clean, while `apply_merge()` treats them (and `.agentos/`) as dirty and aborts merging.
  3. `shell.py:293` initializes `.agentos/` directly inside the user's repo without ensuring `.gitignore` or storing runtime state under an ignored directory.
- **Evidence:** Directly observed in Phase 4.5 §4 (`__pycache__/*.pyc` committed to `agentos/task-76dffe14` and untracked `.agentos/` + `__pycache__/` blocked `apply_merge()`).
- **Expected vs Observed:** Task checkpoints should exclude bytecode/cache/AgentOS runtime artifacts (or stage scoped paths), and `apply_merge()` should agree with `inspect_worktree_status()` or cleanly isolate `.agentos/` state outside target git trees.
- **Impact:** Pollutes target repo git history with binary `.pyc` blobs and breaks merge/apply on repos without custom `.gitignore` entries.
- **Recommended remediation:** Use git pathspec excludes (or respect `.gitignore` + default exclude list for `__pycache__/`, `*.py[cod]`, `.pytest_cache/`, `.ruff_cache/`, `.mypy_cache/`, `.agentos/graph/`) in `WorkspaceService`; keep runtime `.agentos/` metadata either outside target repos or auto-excluded via `.git/info/exclude` (with consent); unify dirty-check logic between `inspect_worktree_status()` and `apply_merge()`.
- **Dependencies:** `WorkspaceService`, `GitIntegrationManager`, `MarkdownMemoryStore`.
- **Acceptance criteria:** End-to-end test in a repo with no `.gitignore` runs pytest + coding turn + `apply()` and produces a clean merge commit containing zero `.pyc`, `__pycache__`, or `.agentos/` files.

---

### C-07 — `MemoryCoordinator` premature commit, missing outbox idempotency/locking, and silent event drop
- **ID:** C-07
- **Role:** Role C
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/memory/coordinator.py:178-211` (`merge_proposal` writes disk before DB commit, then calls `enqueue_outbox` which commits early)
  - `backend/app/memory/coordinator.py:216-238` (`enqueue_outbox` has no dedup/idempotency key and calls `self.db.commit()`)
  - `backend/app/memory/coordinator.py:240-304` (`process_outbox` marks events `completed` even when `graph_store is None` and has no row-level claim/lock)
- **Description:**
  1. `merge_proposal()` atomically writes the Markdown file to disk (line 178) *before* committing SQLite, then calls `enqueue_outbox()` (line 182), which calls `self.db.commit()` (line 236) **before** the `AuditLog` is appended (line 195). If anything fails between disk write and final commit, SQLite and Markdown diverge.
  2. `enqueue_outbox()` has no uniqueness constraint on `(source_record_type, source_record_id, event_type)` — retries create duplicate outbox events.
  3. `process_outbox()` defaults `graph_store: ProjectGraphStore | None = None`; when omitted, line 263 skips graph projection and line 292 **still marks `event.projection_state = "completed"`**, permanently losing graph updates!
  4. All outbox events in a batch are committed together at line 303 with no per-event commit and no `BEGIN IMMEDIATE` claim, so concurrent runners process the same pending rows twice and mid-batch crashes desync LadybugDB vs SQLite.
- **Evidence:** Direct code inspection of `backend/app/memory/coordinator.py:178-304`.
- **Expected vs Observed:** Outbox enqueue should flush within the caller's transaction (no internal commit), deduplicate via idempotency key, skip/error (never mark `completed`) if `graph_store is None` for `target_projection in {"graph", "both"}`, and commit per-event after claiming.
- **Impact:** Silent permanent graph projection loss, duplicate graph/outbox records, and split-brain state between Markdown, SQLite, and LadybugDB on crashes.
- **Recommended remediation:** Remove `self.db.commit()` inside `enqueue_outbox()` (use `flush()`); add unique idempotency constraint on `memory_outbox`; require `graph_store` when projecting graph events (otherwise leave `pending` and raise/skip); claim rows under `BEGIN IMMEDIATE` and commit per event.
- **Dependencies:** Alembic migration for `memory_outbox` unique constraint (keep offline-safe per C-01).
- **Acceptance criteria:** Tests verify (a) `process_outbox(graph_store=None)` leaves graph-targeted events `pending`, (b) duplicate enqueue raises/dedups, (c) simulated graph crash retries cleanly without losing or duplicating edges, and (d) disk write failure does not commit `merged` status.

---

### C-08 — `DAGScheduler` cancellation/event-loop hazards and `BaseException` swallowing
- **ID:** C-08
- **Role:** Role C
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/core/dag_scheduler.py:140,167` (`asyncio.run(self.process_manager.cancel(task_id))` inside sync methods)
  - `backend/app/core/dag_scheduler.py:262-266` (`CancelledError` blindly overwrites status to `PAUSED`, bypassing `transition_task`)
  - `backend/app/core/dag_scheduler.py:267-287` (`except BaseException` catches `KeyboardInterrupt`/`SystemExit` and auto-retries)
  - `backend/app/services/task_dispatch_service.py:362,459` (`except BaseException` also catches `KeyboardInterrupt`/`SystemExit`)
- **Description:**
  1. `pause()` and `cancel()` invoke `asyncio.run(...)`, which raises `RuntimeError` if called from within a running event loop (e.g., async server/API or TUI async context).
  2. When a task is cancelled via `cancel()`, `cancel()` sets `status = CANCELLED`, while the task's `except asyncio.CancelledError:` handler (line 262-265) unconditionally overwrites `task.status = TaskStatus.PAUSED.value` without checking current status or calling `transition_task()`.
  3. Catching `BaseException` treats `KeyboardInterrupt` and `SystemExit` as retryable task failures (incrementing `retry_count` and requeuing!).
- **Evidence:** Direct code inspection of `dag_scheduler.py:134-171,260-288` and `task_dispatch_service.py:362,459`.
- **Expected vs Observed:** Control methods should have async variants (not `asyncio.run`); `CancelledError` must respect an already-set `CANCELLED` status; only `Exception` (not `BaseException`) should trigger retry/failure transitions (while `KeyboardInterrupt`/`SystemExit` clean up and re-raise).
- **Impact:** Crashes when cancelling/pausing inside async runtime, cancelled tasks resurrecting as `PAUSED`, and broken Ctrl+C / shutdown handling.
- **Recommended remediation:** Provide `async def apause()`/`acancel()`, only set `PAUSED` in `CancelledError` handler if status is not already `CANCELLED` (via `transition_task`), and narrow retry/failure handlers from `BaseException` to `Exception` (explicitly re-raising `KeyboardInterrupt`/`SystemExit` after cleanup).
- **Dependencies:** Callers of `DAGScheduler.pause()`/`cancel()`.
- **Acceptance criteria:** Unit tests inside an active asyncio loop verify `acancel()` transitions to `CANCELLED` and stays `CANCELLED` after task unwinding; `KeyboardInterrupt` propagates without incrementing `retry_count`.

---

### C-09 — Codex `usage_json` silently discarded as `{}` in TUI and never persisted in `TaskDispatchService`
- **ID:** C-09
- **Role:** Role C
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/providers/codex/adapter.py:237-249` (returns `ProviderUsage` model)
  - `backend/app/tui/shell.py:388,395` (`res.usage if isinstance(res.usage, dict) else {}`)
  - `backend/app/services/task_dispatch_service.py:486-494` (never assigns `turn.usage_json`)
- **Description:** `CodexSDKProvider.send_message()` constructs a Pydantic `ProviderUsage` instance. `shell.py` checks `isinstance(res.usage, dict)`, which is always `False`, so it persists `{}` into `ProviderTurn.usage_json` and passes `{}` into `workforce.validate_and_accept_result()`. Meanwhile, `TaskDispatchService.dispatch()` never copies `result.usage` to `turn.usage_json` for *any* provider.
- **Evidence:** Direct code inspection + grep `usage_json` across `backend/app/` (only `shell.py:388` and `inference/usage_tracker.py:101` ever write it).
- **Expected vs Observed:** `ProviderUsage` should be serialized via `res.usage.model_dump(mode="json")` (when not `None`) and persisted consistently in both `shell.py` and `task_dispatch_service.py`.
- **Impact:** Complete loss of Codex (and dispatched provider) token-usage observability in SQLite and workforce history.
- **Recommended remediation:** Add a small helper `serialize_usage(usage)` handling `BaseModel`, `dict`, and `None`, and wire it into both `shell.py:388,395` and `task_dispatch_service.py:486-494`.
- **Dependencies:** None.
- **Acceptance criteria:** Tests with a mock/fake adapter returning `ProviderUsage(usage_source="codex-turn-result", usage_value="{'total': 123}")` verify non-empty serialized JSON is stored in `ProviderTurn.usage_json` and `WorkerRecord.usage` via both TUI and `TaskDispatchService`.

---

### C-10 — Install/upgrade regression risks: migrations excluded from wheel, `create_all()` at runtime, `pytest 9.2.0` vs `<9` pin
- **ID:** C-10
- **Role:** Role C
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/pyproject.toml:7,10,25-27,42,46`
  - `backend/app/cli.py:110-112` (`Base.metadata.create_all(bind=engine)`)
  - Installed environment `backend/.venv/bin/pytest` (`pytest 9.2.0`)
- **Description:**
  1. `pyproject.toml:27` sets `exclude = ["alembic*", "app.tests*"]`, so wheel installs do **not** ship Alembic migration scripts despite declaring `alembic>=1.14,<2` as a runtime dependency (line 7).
  2. `cli.py:111` runs `Base.metadata.create_all(bind=engine)` on every DB acquisition, bypassing Alembic version tracking (`alembic_version`) and silently failing to add new columns to existing SQLite databases during upgrades (masking schema drift!).
  3. `pyproject.toml:46` pins `pytest>=8.3,<9`, yet `backend/.venv/bin/pytest --version` reports **`pytest 9.2.0`**, creating an unpinned environment drift.
  4. `ladybug>=0.23,<1` is duplicated in both core `dependencies` (line 10) and `optional-dependencies.graph` (line 42).
- **Evidence:** Direct inspection of `pyproject.toml`, `cli.py:110-112`, and `backend/.venv/bin/pytest --version`.
- **Expected vs Observed:** Packaged installs should ship migrations (or an explicit schema-version check refusing unmigrated DBs), avoid `create_all()` on upgraded production DBs, and match declared dependency pins.
- **Impact:** Upgrading an existing user DB with the installed wheel can produce runtime `OperationalError: no such column` failures while `alembic_version` remains missing or stale.
- **Recommended remediation:** Either bundle migrations as package data and run/verify `alembic` revision on startup, or explicitly fail with actionable `make migrate` guidance when `alembic_version` != head; align `pytest` pin with the tested version (or lockfile); remove duplicate `ladybug` extra.
- **Dependencies:** Packaging config (`pyproject.toml`), `cli.py`, C-01.
- **Acceptance criteria:** Fresh wheel installed in an isolated venv can detect an older schema revision, run upgrade to `head`, pass `alembic current`, and match declared dependency constraints.

---

### C-11 — `VerificationRunner` reliability gaps (`shlex.split`, silent invalid config, `skip_execution`, bytecode)
- **ID:** C-11
- **Role:** Role C
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/workspaces/verification.py:61-67,76-82,104,106-113,180-190,204-212`
- **Description:**
  1. `shlex.split(spec.command)` (line 104) is outside the `try/except`, so a malformed quote crashes verification without persisting an `IntegrationCheck` row.
  2. In `discover_commands()` (lines 66, 81), catching `ValueError` swallows Pydantic v2 `ValidationError` on an invalid `check_type` in `.agentos.json` or `pyproject.toml`, silently dropping **all** configured verification checks and falling back to bare `pytest -q` (or `[]`!).
  3. `skip_execution=True` (lines 180-190) returns `"all_passed": True` even though zero checks ran — confusing callers that treat `all_passed` as proof of verification.
  4. `status_by_type[row.check_type] = row.status` (line 210) overwrites an earlier `"failed"`/`"error"` with a later `"passed"` if two checks share a type (only `failed_checks` retains the failure).
  5. `subprocess.run` invokes bare `"pytest -q"` from `PATH` rather than `sys.executable -m pytest` and does not set `PYTHONDONTWRITEBYTECODE=1`, writing `__pycache__/*.pyc` inside the target repo.
- **Evidence:** Direct code inspection of `backend/app/workspaces/verification.py`.
- **Expected vs Observed:** Malformed commands record `status="error"`; invalid config raises/logs explicitly rather than silently dropping checks; `skip_execution=True` distinguishes `verified=False` / `all_passed=False` (or `None`); bytecode writing is disabled.
- **Impact:** False-green verification outcomes, silently skipped CI gates, unhandled crashes, and dirty worktrees.
- **Recommended remediation:** Wrap `shlex.split` in `except ValueError` recording `IntegrationCheck(status="error")`; fail loudly on invalid `.agentos.json` / `pyproject.toml` schema; preserve worst status across duplicate `check_type`s; pass `env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}`; prefer `sys.executable -m pytest` when running in-env.
- **Dependencies:** Callers of `skip_execution=True` (`IntegrationProposalService.create_proposal`).
- **Acceptance criteria:** Unit tests cover malformed quote command, invalid `check_type` in `.agentos.json`, duplicate `check_type` (fail then pass), `skip_execution=True` semantics, and absence of `__pycache__` after running pytest in a temp repo.

---

### C-12 — No automated SQLite backup/restore tooling
- **ID:** C-12
- **Role:** Role C
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/` and `scripts/` (no backup/restore commands or helpers exist)
  - Workspace artifacts: `backend/agentos.db`, `backend/agentos.db-wal` (Dec 20 18:45), `backend/agentos.db.bak.20261219T172136Z` (+ `-shm`/`-wal`), `backend/agentos.db.bak.20261220T130751Z`
- **Description:** SQLite runs in `WAL` mode (`backend/app/database/session.py:15`), where naive file copies (`cp agentos.db ...`) risk tearing or dropping uncheckpointed transactions in `-wal`. There is no `agentos db backup` / `restore` CLI command using SQLite's online `Connection.backup()` API, and manual `.bak` files have accumulated in `backend/`.
- **Evidence:** Grep for `backup|restore|\.bak` in `backend/app/` and `scripts/` returns zero DB backup/restore code. Directory listing shows stale `.bak` files with accompanying `-wal`/`-shm` files.
- **Expected vs Observed:** Production local-first database should provide safe online backup (with integrity check & revision stamp) and verified restore before destructive upgrades.
- **Impact:** Risk of silent corruption or lost state during manual file copies or failed migrations.
- **Recommended remediation:** Add `agentos db backup <dest>` using `sqlite3.Connection.backup()` followed by `PRAGMA integrity_check` and recording `alembic_version`, plus `agentos db restore <src>` with safety checks and pre-restore snapshot.
- **Dependencies:** CLI (`backend/app/cli.py`).
- **Acceptance criteria:** Test performs concurrent writes under WAL mode, executes `db backup`, deletes/corrupts primary DB, runs `db restore`, and confirms `PRAGMA integrity_check == ok` and all rows preserved.

---

### C-13 — `WorkspaceLockManager` silently commits caller transactions and has `reclaim_stale()` TOCTOU
- **ID:** C-13
- **Role:** Role C
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/workspaces/locks.py:112-118` (`_begin_immediate`)
  - `backend/app/workspaces/locks.py:396-408` (`reclaim_stale`)
- **Description:**
  1. `_begin_immediate()` runs `if self.db.in_transaction(): self.db.commit()` (lines 116-117), silently committing any unrelated uncommitted mutations on the caller's session before acquiring the SQLite write lock.
  2. `reclaim_stale()` runs `inspect_recovery_safety(lock_id)` (line 396) *before* `_begin_immediate()` (line 402), and does not re-verify `lock.lock_state == "active"` or lease expiry after acquiring the write lock. A lock renewed or already reclaimed in the window between check and lock acquisition will be forcibly overwritten as `reclaimed`.
- **Evidence:** Direct code inspection of `backend/app/workspaces/locks.py:112-118,388-440`.
- **Expected vs Observed:** Re-check recovery safety *inside* the `BEGIN IMMEDIATE` transaction; use a dedicated lock session or document/reject dirty caller transactions rather than silently committing them.
- **Impact:** Potential lock-stealing race during heartbeat renewal and unexpected partial commits in callers like `MemoryCoordinator`.
- **Recommended remediation:** Move `inspect_recovery_safety` check inside `BEGIN IMMEDIATE` in `reclaim_stale()` and ensure `_begin_immediate()` uses a separate connection/session (or asserts no dirty caller state).
- **Dependencies:** None.
- **Acceptance criteria:** Concurrency test racing `renew()` and `reclaim_stale()` ensures a renewed lock is never reclaimed; dirty caller transaction is not silently committed by `acquire()`.

---

### C-14 — `MessageService.deliver()` lacks claim locking and can strand messages in `delivered`
- **ID:** C-14
- **Role:** Role C
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/services/message_service.py:131-194`
- **Description:** `deliver()` checks `message.delivery_status != "pending"` (line 141) and transitions to `"delivering"` (line 170) without `BEGIN IMMEDIATE` or a conditional `UPDATE ... WHERE delivery_status = 'pending'`. Two concurrent callers can deliver the same message twice. Furthermore, `mark_delivered()` commits (line 186) *before* `acknowledge()` runs (line 189); if `acknowledge()` raises or the process crashes in between, the message stays `delivered` with no response and subsequent `deliver()` calls refuse it forever.
- **Evidence:** Direct code inspection of `backend/app/services/message_service.py:131-193`.
- **Expected vs Observed:** Atomic claim for `pending -> delivering`, plus atomic `delivered + response` commit (or recovery path for unacknowledged `delivered` messages).
- **Impact:** Duplicate message delivery under concurrency or permanently stranded messages on crash between delivery and acknowledgement.
- **Recommended remediation:** Use an atomic conditional UPDATE (`rowcount == 1`) to claim `pending -> delivering`; combine `mark_delivered()` and `acknowledge()` in one transaction (or support resuming/retrying `delivered` messages lacking a reply).
- **Dependencies:** None.
- **Acceptance criteria:** Concurrent `deliver()` test delivers exactly once; injected failure before commit rolls back cleanly so message can be retried.

---

### C-15 — `rehydrate_from_db()` worker ID mismatch & banner misreporting
- **ID:** C-15
- **Role:** Role C
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/workforce/manager.py:146-163,210,391`
  - `backend/app/tui/shell.py:195-204,225-226`
- **Description:**
  1. `create_worker()` generates `W-{uuid.uuid4().hex[:8]}` without persisting it on `SessionRow`; on restart `rehydrate_from_db()` invents `W-{srow.id[:8]}`, breaking continuity of worker IDs referenced in logs, `/worker`, and `/logs`.
  2. `shell.py:225-226` displays `Workforce: active={len(self.orchestrator.workforce.list_workers())}`, counting `completed`, `cancelled`, `closed`, and `terminated` workers as active.
  3. `manager._ensure_provider()` omits `capabilities_json={"category": "inference"}` for inference providers like `ollama`, so `shell.py:195-204` lists `ollama` under `Coding Agents` after restart.
- **Evidence:** Confirmed both in source code and Phase 4.5 §7/§8 items 3–4 (`W-c27acbe1` became `W-53d2336a`).
- **Expected vs Observed:** Persist `worker_id` (e.g. column on `sessions` or metadata), filter banner active count to `{"assigned", "running"}`, and populate provider `capabilities_json={"category": "inference"}` for inference providers.
- **Impact:** Confusing operator UX and broken worker-ID references across process restarts.
- **Recommended remediation:** Persist `worker_id` in DB; fix active count filter in `shell.py:226`; pass category metadata in `_ensure_provider()`.
- **Dependencies:** Optional Alembic migration if adding `worker_id` column (offline-safe per C-01).
- **Acceptance criteria:** Restart test confirms identical `worker_id` before/after restart, banner `active=0` when only closed/completed workers exist, and `ollama` listed under `Inference Workers`.

---

### C-16 — `AdaptiveResourceManager` concurrency gaps & silent backpressure exit in `ParallelWorkforceRunner`
- **ID:** C-16
- **Role:** Role C
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/workforce/resources.py:162-258`
  - `backend/app/workforce/parallel.py:230-232`
- **Description:**
  1. `AdaptiveResourceManager` mutates `_active_cat`, `_provider_active`, `_model_active`, `_project_active`, and `_loaded_ollama` without any `threading.Lock` or admission token tracking. A double `release()` clamps to `0` (`max(0, ...)`), allowing a second concurrent worker to bypass `max=1` while the first is still running.
  2. In `ParallelWorkforceRunner.run_dag()` (lines 230-232), if all ready tasks are deferred due to memory pressure or rate limits and `_active_handles` is empty, the loop **breaks silently**, returning `deferred_due_to_resources=[...]` while leaving tasks unexecuted in `READY` with no wait/retry/timeout error.
- **Evidence:** Direct code inspection of `resources.py:162-258` and `parallel.py:230-232`.
- **Expected vs Observed:** Return an idempotent admission lease/token (released once) protected by a lock; distinguish permanent deadlock/unrunnable backpressure from temporary cooldown/pressure with bounded retry or explicit status/exception.
- **Impact:** Over-admission under concurrent/double-release scenarios and silent incomplete DAG runs under transient memory pressure or rate-limit cooldowns.
- **Recommended remediation:** Issue single-use lease tokens guarded by `threading.Lock`; add optional bounded wait/backoff for rate-limit/memory backpressure in `run_dag()` and report incomplete status explicitly.
- **Dependencies:** `AdaptiveResourceManager`, `ParallelWorkforceRunner`.
- **Acceptance criteria:** Double-releasing a lease token does not decrement active count twice; transient rate-limit cooldown waits and completes task rather than exiting early with `READY` tasks left behind.

---

### C-17 — `ProjectIndexer` stale-node retention, stem collisions, and 1-second backup overwrite
- **ID:** C-17
- **Role:** Role C
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/memory/indexer.py:105,112-174`
  - `backend/app/memory/markdown_store.py:127-130`
- **Description:**
  1. `ProjectIndexer.index_project()` never removes graph nodes/edges for files deleted from disk (`delete_file_subtree` is only called for existing files whose content hash changed).
  2. Line 105 registers `module_to_rel[path.stem] = rel_posix`, causing unrelated packages with identically named modules (e.g., `models.py`, `utils.py`, `config.py`) to overwrite each other and generate bogus `IMPORTS` / `TESTS` edges.
  3. `MarkdownMemoryStore.atomic_write()` (line 127) formats history filenames as `%Y%m%dT%H%M%SZ` (1-second resolution), so two updates within the same second silently overwrite the earlier archive.
- **Evidence:** Direct code inspection of `indexer.py` and `markdown_store.py`.
- **Expected vs Observed:** Incremental indexing should prune deleted files, avoid unqualified stem collisions across distinct packages, and include microseconds/sequence/hash suffix in history archives.
- **Impact:** Stale phantom files and incorrect import/test edges in LadybugDB context bundles; lost memory revision backups on rapid sequential writes.
- **Recommended remediation:** Diff indexed file node paths against `all_files` and prune removed nodes/edges; prefer qualified dotted module resolution (fall back to stem only if unambiguous); append milliseconds/short-hash to archive filename.
- **Dependencies:** `ProjectGraphStore` helper for deleting node + incident edges.
- **Acceptance criteria:** Tests delete a file and re-index (assert node absent), index two `utils.py` modules in different packages (no bogus cross-link), and perform two rapid `atomic_write` calls (assert 2 distinct history files).

---

### C-18 — TUI prints wrong checkpoint key (`changed_files`) and bypasses `transition_task()`
- **ID:** C-18
- **Role:** Role C
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/tui/shell.py:397-402,424`
  - `backend/app/services/workspace_service.py:165-180`
- **Description:**
  1. `WorkspaceService.checkpoint_successful_changes()` returns `{"modified", "files", "status", "commit"}`, while `shell.py:424` reads `checkpoint.get('changed_files', [])` — so the TUI always prints `changed=[]` even when files were modified and committed.
  2. `shell.py:398-402` assigns `target_task.status` directly without calling `transition_task()`, allowing illegal state jumps and setting `senior_architect` to `COMPLETED` before `create_proposal()` runs.
- **Evidence:** Direct code inspection of `shell.py:391-425` and `workspace_service.py:165-180`.
- **Expected vs Observed:** Read `checkpoint.get('files', [])` and enforce `transition_task()` for all status transitions.
- **Impact:** Misleading TUI output (`changed=[]`) and potential invalid task state transitions bypassing the state machine.
- **Recommended remediation:** Change key to `"files"` and route status updates through `transition_task()`.
- **Dependencies:** None.
- **Acceptance criteria:** Unit test executing `_run_real_coding_turn` with a fake provider verifies printed `changed=[...]` contains modified filenames and task transitions strictly follow `TRANSITIONS`.

---

### C-19 — Significant test-suite coverage gaps, weak assertions, and mock/env divergence
- **ID:** C-19
- **Role:** Role C
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected:**
  - `backend/app/tests/test_phase4_native_workspace_cli.py:87-97` (`test_markdown_memory_initialize_api_matches_shell_caller` uses `inspect.getsource()` string assertions instead of executing `_run_real_coding_turn`)
  - `backend/app/tests/test_phase4_workforce_parallel.py:19-26,179-238` (test named `..._and_single_cancel` **never cancels any task**; executor only does `asyncio.sleep(0.05)` without DB writes; `memory_probe=lambda: 2048.0` masks C-03; `create_engine` doesn't guarantee `PRAGMA foreign_keys=ON`/`WAL`/`busy_timeout` unless `app.database.session` was imported)
  - `backend/app/tests/test_alembic_database_url.py:166-172` (explicitly avoids testing `--sql` on revisions `>= c9d2a730f114`)
  - `backend/app/tests/test_process_manager.py` (no cancellation/exception test)
  - `backend/app/tests/test_task_state.py` (only 2 transitions tested — 1 valid, 1 invalid)
  - `backend/app/tests/` overall (`139` mock/patch hits across `135` tests; `41` weak `assert True` / `assert ... is not None` assertions; zero tests for `MERGE_FAILED`, worktree GC, `default_free_memory_mb()` on real `vm_stat`, Codex `ProviderUsage` serialization, concurrent DB sessions, or `MemoryCoordinator` `process_outbox(graph_store=None)`).
- **Description:** Existing green tests leave the highest-risk production behaviors completely unverified — in fact, multiple passing tests explicitly stub out the exact failure modes (`memory_probe`, historical `--sql` range, `inspect.getsource`, non-DB async executor).
- **Expected vs Observed:** Critical state transitions, error recovery paths, concurrency invariants, and packaging/upgrade flows must be exercised with real behavior assertions rather than source inspection or idealized stubs.
- **Impact:** False confidence in production readiness (demonstrated by C-01 through C-18 slipping past a 122-passing test suite).
- **Recommended remediation:** Add targeted tests for C-01 through C-18: real `_run_real_coding_turn` test (replacing `inspect.getsource`), actual single-task cancellation in `test_real_concurrent_execution_dependency_order_and_single_cancel`, shared DB fixture configuring SQLite PRAGMAs + `expire_on_commit=False` matching prod, exhaustive `TRANSITIONS` matrix test, real `vm_stat` fixture tests, `MERGE_FAILED` recovery tests, concurrent session stress tests, and offline `--sql` migration test across `head`.
- **Dependencies:** Fixes for C-01..C-18.
- **Acceptance criteria:** Zero source-string tests masking runtime calls; every test whose name claims cancellation/recovery actually triggers and asserts that path; all regression tests fail before their corresponding fix and pass after.

---

## Overall QA Production-Readiness Verdict

**NOT READY FOR PRODUCTION** — 3 `CRITICAL` findings (`C-01`, `C-02`, `C-03`), 9 `HIGH` findings (`C-04`–`C-12`, `C-19`), and 6 `MEDIUM` findings (`C-13`–`C-18`) remain open. Recommend resolving **C-01, C-02, C-03, C-04, C-05, C-06, C-07, C-08, C-09, C-10, C-11, C-12** and adding the regression suite (**C-19**) before production rollout.
