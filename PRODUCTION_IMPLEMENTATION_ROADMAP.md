# AgentOS — Production Implementation Roadmap

**Status:** Phase 6 Implementation Plan (Planning-Only — Do Not Execute Yet)  
**Aligned Architecture:** [PRODUCTION_ARCHITECTURE.md](file:///Users/rishabhkapur/Desktop/agentos/PRODUCTION_ARCHITECTURE.md)  
**Gap Register:** [PRODUCTION_GAP_REGISTER.md](file:///Users/rishabhkapur/Desktop/agentos/PRODUCTION_GAP_REGISTER.md)  
**Release Gates:** [PRODUCTION_RELEASE_GATES.md](file:///Users/rishabhkapur/Desktop/agentos/PRODUCTION_RELEASE_GATES.md)  
**Deferred Scope:** Docker, remote/cloud deployment, multi-tenant web dashboard, paid provider fallback, unbounded multi-provider concurrency on 8 GB RAM

> This roadmap sequences work purely by **technical dependencies and risk**, without arbitrary time estimates or durations. Shared root-cause primitives (`AppPaths`, `session_scope()`, `SafeFilePolicy`, `SecretRedactor`, `SubprocessEnvSanitizer`, `SystemResourceProbe`) eliminate clusters of audit findings in one clean change rather than patching symptoms piecemeal.

---

## 1. Workstream Specifications (Workstreams A–F)

### Workstream A — Security and Execution Safety

- **Objectives:** Eliminate RCE, fail-open permission/ownership bypasses, unauthenticated MCP exposure, cross-provider token leakage, arbitrary file read/write, blind secret staging, SSRF/injection gaps, and mutable audit-log policy state.
- **Source Findings & Consolidated IDs:**
  - `CON-01` (`B-01`) — Verification command RCE
  - `CON-02` (`B-02`, `D-01`, `A-10`, `D-12`, `C-18`, `B-20` partial) — Unenforced `permission_mode`, `PermissionGuard.set_mode`, `transition_task()` bypass
  - `CON-03` (`B-03`, `B-20` partial) — Unauthenticated fail-open MCP & unbounded `stdio` read
  - `CON-10` (**elevated P1→P0**: `B-04`, `B-05`, `B-06`, `B-10`, `B-20` partial) — Cross-provider ACP credential leak, arbitrary read/write, `SecretRedactor`
  - `CON-11` (**elevated P1→P0**: `B-07`, `B-08`, `C-06` partial, `E-08`) — Fail-open `FileOwnership`, segment-aware globs, blind `git add -A`
  - `CON-12` (`B-09`, `B-11`) — SSRF DNS rebinding/CGNAT/zone-ID & prompt-injection quarantine
  - `CON-23` (`B-12`, `B-13`, `B-14`, `B-15`, `B-16`, `B-17`, `B-18`) — `ChainerBackend`, `skip_execution` fake pass, `--allow-protected` `Approval` re-check, streaming fetch cap, URL userinfo/Cloudflare validation, `0600`/`0700` perms, append-only `AuditLog` + separate `PolicyConfig`
- **Affected Components & Directories:**
  - New shared modules: `backend/app/security/{file_policy,redaction,env_policy}.py`
  - Modified: `backend/app/workspaces/{verification,ownership,integration}.py`, `backend/app/services/{workspace_service,approval_service}.py`, `backend/app/workforce/permissions.py`, `backend/app/providers/{acp_client.py,codex/,antigravity/,copilot/}`, `backend/app/mcp/server.py`, `backend/app/tools/{dev_tools,policy,broker}.py`, `backend/app/memory/{coordinator,markdown_store}.py`, `backend/app/research/{browser,engine}.py`, `backend/app/credentials/{manager,security,onboarding}.py`, `backend/app/inference/providers/cloudflare/`, `backend/app/database/models.py`, `backend/app/tui/shell.py`
- **Required Changes:**
  1. Build shared `SubprocessEnvSanitizer`, `SafeFilePolicy`, and `SecretRedactor`.
  2. Lock down `VerificationRunner` (Decision 5): default **DENY** unless explicitly approved; tie approval (distinct from mutation permission and merge approval) to canonical repo root, config `SHA-256`, exact executable + argv list, permitted cwd, explicit command scopes, and expiry/revocation (config change invalidates approval). Execute via argv list (no shell), sanitized env, output-size & timeout limits, redacted stdout/stderr, `PYTHONDONTWRITEBYTECODE=1`, and honest `SKIPPED` status (never fake `all_passed: True`). Surface explicit warning that native macOS execution runs with user OS privileges and is **not** OS-level sandboxing.
  3. Enforce `permission_mode` inside Codex SDK, Antigravity ACP, and Copilot ACP (always passing `allowed_write_root` / `--deny-tool=shell` appropriately); route `shell.py` real turns through `PermissionGuard.check()`, `approval_resolver`, and `transition_task()`; persist `permission_mode` in `PolicyConfig`; allowlist actors in `PermissionGuard.set_mode()`.
  4. Implement **Keychain-backed per-client, project-scoped cryptographic capability tokens** for MCP (Decision 4): store token secrets exclusively in macOS Keychain; place only a non-secret credential reference in MCP client config; resolve secret at stdio server launch (fail closed on Keychain/resolution error); bind auth to client identity, `project_id`, scopes, expiry, and revocation; treat `caller_session_id` as **attribution/context metadata only** (never auth proof); never log tokens or pass them in CLI args; enforce max line byte limit on `stdio` reads.
  5. Strip cross-provider tokens from ACP subprocess environments; apply `SafeFilePolicy` to `get_memory`, `search_project_files`, `list_directory`, `ContextManager`, and `MemoryCoordinator` writes (restrict writes to approved project memory dir only).
  6. Make `FileOwnership.is_write_authorized()` fail closed on zero/expired claims with segment-aware glob matching; replace `git add -A` with `SafeFilePolicy`-filtered selective staging + secret scan.
  7. Harden `PageRetriever.fetch()` (pinned IP resolution, block `100.64.0.0/10` + zone IDs, streaming byte cap), quarantine untrusted HTML/injection text, block URL userinfo, validate Cloudflare `account_id`.
  8. Fix `ChainerBackend` verification; re-verify `Approval` row on `--allow-protected`; enforce `0700`/`0600` local perms; add SQLite `BEFORE UPDATE/DELETE` triggers + SHA-256 hash chain on `AuditLog` and move `routing_mode` / `permission_mode` to `PolicyConfig` (via Workstream B migration).
- **Dependencies:** `B-18` schema split depends on Workstream B (Alembic foundation). Core P0 execution-safety helpers (`SafeFilePolicy`, `SecretRedactor`, `SubprocessEnvSanitizer`, `VerificationRunner`, adapter sandboxing, MCP auth, `FileOwnership`, selective staging) have **no** schema dependency and land first in Stage 0.
- **Implementation Order:** Shared helpers → `VerificationRunner` (`B-01`) → `PermissionGuard` & adapter sandboxes (`B-02`, `D-01`, `A-10`, `B-20`) → MCP auth (`B-03`, `B-20`) → ACP env isolation (`B-04`) → `SafeFilePolicy` on read/write/ownership/git (`B-05`, `B-06`, `B-07`, `B-08`) → SSRF/injection/hardening (`B-09`, `B-11`–`B-18`).
- **Risks & Rollback:** Overly strict `SafeFilePolicy` globs could block legitimate test fixtures or memory updates; overly strict ACP env stripping could drop a required CLI var (e.g., `PATH`, `HOME`). Mitigate with explicit allowlists + negative/positive contract tests; keep changes isolated behind cohesive policy modules so rules can be refined without touching adapters.
- **Verification Requirements:**
  - *Unit:* `SafeFilePolicy` symlink/secret/glob boundary tests; `SecretRedactor` corpus tests; `SubprocessEnvSanitizer` allowlist tests; `PermissionGuard.set_mode` actor allowlist; SSRF CGNAT/rebinding/zone-ID tests.
  - *Integration:* Untrusted verification config rejected without approval; MCP rejects missing/cross-project token; `FileOwnership` denies empty/expired claims; `git add` skips `.env`, `.pyc`, `.agentos/`; `AuditLog` rejects `UPDATE`/`DELETE`.
  - *E2E:* Live negative tests confirming `READ_ONLY` and `PLAN` block writes/shell on Codex, Antigravity, and Copilot in a disposable repo.
- **Definition of Done:** All `CON-01`, `CON-02`, `CON-03`, `CON-10`, `CON-11`, `CON-12`, `CON-23` changes merged with unit/integration/negative E2E tests passing and zero fail-open paths remaining.
- **Exit Criteria:** Passes **Gate 1 (Security & Execution Safety)**.

---

### Workstream B — Database and Packaging Foundation

- **Objectives:** Establish one canonical, permission-restricted SQLite WAL database under macOS Application Support, eliminate CWD split-brain and runtime `create_all()`, fix offline Alembic migrations, bundle migrations inside wheels, provide verified backup/restore, and eliminate shared async SQLAlchemy `Session` usage.
- **Source Findings & Consolidated IDs:**
  - `CON-09` (`E-01`, `E-02`, `E-04`, `E-12`) — Broken macOS Python 3.13 editable install hints, CWD DB split-brain, corrupted `backend/.venv` in iCloud, `Project.first()` cross-project leak
  - `CON-06` (`C-01`, `C-10`, `E-05`, `D-16`) — Offline Alembic `--sql` failures across 5 revisions, excluded wheel migrations, runtime `create_all()`, `pytest` pin drift
  - `CON-07` (`C-02`) — Shared SQLAlchemy `Session` across concurrent `asyncio` tasks
  - `CON-16` (partial: `C-12`) — Automated SQLite backup/restore tooling
- **Affected Components & Directories:**
  - `backend/app/config.py`, `backend/app/database/{session,models,backup}.py`
  - `backend/alembic/env.py`, `backend/alembic/versions/*.py` (offline `--sql` compatibility fixes for `c9d2a730f114`–`a7b5c2d4e608` — preserve revision history IDs!)
  - `backend/pyproject.toml`, `backend/app/cli.py`
  - All callers of `Project.first()` and shared async `Session` (`DAGScheduler`, `ParallelWorkforceRunner`, `WorkforceManager`, `mcp/server.py`)
- **Required Changes:**
  1. Implement `AppPaths` resolving `~/Library/Application Support/AgentOS/` (override: `AGENTOS_HOME`), creating dirs `0700` and DB/backups/config `0600`.
  2. Eliminate CWD-relative `sqlite:///./agentos.db` and `.env` discovery; implement explicit `agentos db import --source <path>` (Decision 1): `agentos setup` may detect legacy databases (both root and backend) and explain choices, but must **never** silently import, merge, replace, or delete any DB; create & verify backup before importing, leave original untouched, detect duplicate project IDs/conflicts, report unsafe records, and never auto-combine divergent SQLite DBs.
  3. Replace `Project.first()` with canonical git-root `project_id` lookup (fail explicitly when ambiguous/unregistered).
  4. Introduce `session_scope()` factory; refactor `DAGScheduler` and `ParallelWorkforceRunner` to open short-lived sessions per task/operation.
  5. Fix offline `--sql` migration compatibility across the 5 revisions using `sa.inspect()` safely (guarding offline mode without altering existing revision IDs or schema semantics).
  6. Include `alembic/` and `alembic.ini` inside built wheel (`package-data` / package module); remove `Base.metadata.create_all()` from runtime `cli.py:db()`.
  7. Implement SQLite online backup API (`agentos db backup`, `agentos db restore`, automatic pre-upgrade snapshot) with `PRAGMA integrity_check` verification and `0600` file permissions.
  8. Remove `pip install -e` hints across `cli.py`, `groq`, and `gemini`; update dependency pins and generate hash-verified lockfile (paired with Workstream F).
- **Dependencies:** Must complete **before** any new schema migration (`PolicyConfig` for `B-18`/`D-12`, `MemoryOutbox` idempotency columns for `C-07`, persistent worker category columns if needed for `A-05`).
- **Implementation Order:** `AppPaths` + `0700`/`0600` → `session_scope()` refactor (`C-02`) → eliminate `Project.first()` (`E-12`) → fix offline Alembic `--sql` (`C-01`) → bundle migrations in wheel & remove `create_all()` (`C-10`, `E-05`, `D-16`) → `backup.py` & CLI commands (`C-12`) → remove `pip install -e` hints (`E-01`).
- **Risks & Rollback:** Moving default DB path could confuse developers who already have `backend/agentos.db`. Mitigate by detecting legacy `backend/agentos.db` on startup and offering an explicit, backup-first migration command (never auto-deleting or auto-overwriting). Changing existing Alembic revision files risks altering online behavior; test both online upgrade from empty DB, online upgrade from historical revisions, and offline `--sql`.
- **Verification Requirements:**
  - *Unit:* `AppPaths` resolution with/without `AGENTOS_HOME`; `session_scope()` rollback/close semantics; `backup.py` integrity verification.
  - *Integration:* Invoking CLI from 3 different CWDs touches the exact same DB file; concurrent `asyncio` stress test with 10+ tasks performs parallel DB writes with zero `InvalidRequestError`; `alembic upgrade head --sql` succeeds cleanly offline; backup/restore round-trip matches row counts & integrity.
  - *E2E:* Clean wheel installed into a fresh Python 3.13 venv outside `~/Desktop` passes `pip check`, initializes DB via bundled Alembic, and upgrades cleanly from snapshot.
- **Definition of Done:** Single canonical DB path, zero runtime `create_all()`, clean offline & online Alembic, packaged migrations, verified backup/restore, zero shared async `Session` instances.
- **Exit Criteria:** Passes **Gate 2 (Database & Packaging)** and concurrent-DB portion of **Gate 3**.

---

### Workstream C — Runtime Reliability and Workflow Integrity

- **Objectives:** Make real coding workflows reliable end-to-end across restarts, merges, cancellations, outbox projections, and 8 GB Mac memory pressure.
- **Source Findings & Consolidated IDs:**
  - `CON-04` (`A-02`) — Broken `/resume <session-id>` runtime crash
  - `CON-05` (`D-02`, `A-04`, `C-06` partial, `E-07`) — `.agentos/` pollution & dirty-tree merge trap
  - `CON-08` (`C-03`, `A-08`, `E-03`) — Broken macOS `vm_stat` probe & silent backpressure exit
  - `CON-14` (`C-04`, `C-05`) — `MERGE_FAILED` trap, no retry, stuck `VERIFYING`, leaked worktrees
  - `CON-15` (`A-05`, `C-15`, `D-06`, `D-07`) — Worker ID mutation, Ollama misclassification, inaccurate banner
  - `CON-16` (`A-06`, `C-07`, `C-08`, `C-11`) — Stateless `ProviderManager`, `MemoryCoordinator` outbox drops/commits, `DAGScheduler` hazards, `VerificationRunner` reliability
  - `CON-19` (`E-06`) — Structured logging, file logging & working `logs --follow`
  - `CON-22` (`A-14`, `A-15`, `C-13`, `C-14`, `C-16`, `C-17`) — LadybugDB stale/stem collisions, lock TOCTOU, message claim race, resource lease double-release, 1s backup overwrite
- **Affected Components & Directories:**
  - `backend/app/tui/shell.py`, `backend/app/services/{session_service,workspace_service,message_service}.py`
  - `backend/app/workforce/{manager,parallel,resources}.py`
  - `backend/app/core/dag_scheduler.py`, `backend/app/providers/manager.py`
  - `backend/app/memory/{coordinator,graph_store,markdown_store,indexer}.py`
  - `backend/app/workspaces/{locks,integration,proposals,verification}.py`
  - New: `backend/app/observability/` (rotating redacted JSONL logger + `tail_logs()`)
- **Required Changes:**
  1. Move all generated AgentOS runtime state (Markdown memory projections, LadybugDB graph DBs, context caches, session-derived internal state, worktree metadata, agent-generated internal history) into `~/Library/Application Support/AgentOS/projects/<project_id>/` outside target repos (Decision 2; `A-04`, `D-02`, `E-07`). User-authored files such as `AGENTS.md` remain user-managed; never silently create, overwrite, or commit memory files in user repos.
  2. Fix `/resume <session-id>` (`A-02`): call `await SessionService.continue_session(...)` with proper `backend`, `cwd`, and attribute access on the Pydantic response.
  3. Implement unified async-safe `SystemResourceProbe` summing reclaimable macOS memory (`free + inactive + speculative + purgeable`) using dynamic `vm_stat` page size (`C-03`, `E-03`); replace silent `run_dag()` backpressure exit with bounded wait + explicit incomplete status (`A-08`, `C-16`).
  4. Split retryable pre-flight failures (`PREFLIGHT_FAILED`) from terminal `MERGE_FAILED`, add proposal retry, transition merged tasks `VERIFYING` → `COMPLETED` (`C-04`), and implement `git worktree remove`/`prune` GC with `rmtree` root guard (`C-05`, `B-20`).
  5. Preserve persisted worker IDs & provider category across `rehydrate_from_db()` (`A-05`, `C-15`, `D-06`), fix `Agent.capability_profile` type contract, and render truthful active/idle/historical banner counts (`D-07`).
  6. Make `ProviderManager.get()` preserve live session handles (`A-06`).
  7. Fix `MemoryCoordinator` transaction boundary (no caller commit), add `idempotency_key` + claim lease, never drop events when `graph_store=None` (`A-15`, `C-07`), prune deleted graph nodes & qualify module names (`A-14`, `C-17`), and add microsecond+hash suffixes to Markdown backups (`C-17`).
  8. Fix `DAGScheduler` sync/async hazards & `BaseException` swallowing (`C-08`), `WorkspaceLockManager` silent commit & `reclaim_stale()` TOCTOU (`C-13`), `MessageService.deliver()` claim locking (`C-14`), and lock-guarded single-use leases in `AdaptiveResourceManager` (`C-16`).
  9. Add rotating redacted JSONL logging & real `agentos logs --follow` (`E-06`).
- **Dependencies:** Depends on Workstream B (`AppPaths`, `session_scope()`, Alembic) and Workstream A (`SecretRedactor`, `SafeFilePolicy`).
- **Implementation Order:** Externalize `.agentos/` & worktrees → `SystemResourceProbe` & lease tokens → `/resume` fix → merge state machine & worktree GC → worker IDs/category/banner & `ProviderManager` handles → outbox/locks/messages/indexer → structured logging & `logs --follow`.
- **Risks & Rollback:** Moving `.agentos/` out of target repos could break tests or users expecting in-repo `.agentos/memory/`; keep an opt-in read-only import for existing project rules (`AGENTS.md`). Worktree GC must never delete worktrees with uncommitted/unmerged work without explicit confirmation.
- **Verification Requirements:**
  - *Unit:* `vm_stat` fixture tests (4 KB & 16 KB page sizes); lease double-release test; `PREFLIGHT_FAILED` retry transitions; `ProjectIndexer` delete + duplicate `utils.py` test; microsecond rapid backup test; `/resume` async test.
  - *Integration:* Full merge lifecycle (`VERIFYING`→`COMPLETED`) + dirty-tree pre-flight retry + worktree GC; outbox replay after `graph_store=None` outage; `MessageService` concurrent claim race; `WorkspaceLockManager` caller-transaction isolation; rotating redacted JSONL logs.
  - *E2E:* Disposable repo workflow survives restart, preserves exact worker ID, resumes session cleanly, and leaves target repo free of `.agentos/`.
- **Definition of Done:** Zero silent drops, crashes, or leaked worktrees across all listed workflows; `logs --follow` streams real redacted events.
- **Exit Criteria:** Passes **Gate 3 (Runtime Reliability)**.

---

### Workstream D — AI/ML and Agent Orchestration

- **Objectives:** Ensure capability declarations, routing, context budgets, output validation, tool forwarding, and usage accounting are truthful, measurable, and cost-safe under `FREE_ONLY`.
- **Source Findings & Consolidated IDs:**
  - `CON-13` (`A-01`, `C-09`) — Dropped Codex / senior token usage (`usage_json == {}`)
  - `CON-17` (`A-03`, `A-07`, `A-09`, `D-13`) — Weak `WorkerOutputValidator`, keyword misrouting & security bypass, unverified tool forwarding
  - `CON-21` (`A-11`, `A-12`, `A-13`, `A-16`, `A-17`, `A-18`, `A-19`) — Contradictory capability flags, `CodexSDKProvider` truncation/`get_events()` stub, `len//4` context budget, semaphore held during backoff, `size_bytes` quality proxy, dropped `escalate_to_coding_agent`, bypassed `MAXIMUM` opt-in
- **Affected Components & Directories:**
  - `backend/app/providers/codex/adapter.py`, `backend/app/providers/events.py`, `backend/app/services/task_dispatch_service.py`
  - `backend/app/delegation/{quality,service}.py`
  - `backend/app/workforce/workflows.py`
  - `backend/app/inference/{router,worker_pool,capability_manager,context_manager}.py`, `backend/app/inference/providers/*/`
  - `backend/app/orchestration/{facade,reasoning}.py`, `backend/app/tui/shell.py`
- **Required Changes:**
  1. Fix `ProviderUsage` serialization in `shell.py`, persist `turn.usage_json` in `TaskDispatchService`, and fix `codex/adapter.py` to distinguish `OBSERVED` vs `UNKNOWN` (never `OBSERVED` when `None`) (`A-01`, `C-09`).
  2. Replace unanchored substring keyword routing (`prefix`→`fix`, `author`→`auth`, `Security fix`→bug workflow) with word-boundary / multi-signal intent rules giving security signals precedence; detect real `default_branch` via Git (`A-07`, `D-13`).
  3. Upgrade `WorkerOutputValidator` to enforce structured schema + acceptance-criteria evidence checks (including `"security_implementation"` pre-exec escalation) (`A-03`).
  4. Gate `tools` forwarding on verified `tool_calling=True` in all hosted adapters and `execute_routed()` (`A-09`).
  5. Reconcile contradictory capability flags (`A-11`), implement `CodexSDKProvider.get_events()` & preserve unknown event types without mapping to `TEXT_DELTA` (`A-12`), replace `len//4` total-context loophole with real conservative token estimator across the full prompt (`A-13`), release worker-pool semaphores during backoff & handle non-429 auth/quota errors (`A-16`), rank models by parameter count + empirical `ModelMetricsCollector` scores + opt-in capability smoke probes (`A-17`), propagate `escalate_to_coding_agent` to `BLOCKED` (`A-18`), and enforce explicit `--confirm` for `ReasoningProfile.MAXIMUM` (`A-19`).
- **Dependencies:** Depends on Workstream B (DB session hygiene) and Workstream C (observability & usage storage).
- **Implementation Order:** Usage persistence (`A-01`, `C-09`) → tool-calling gates (`A-09`) → keyword routing & security precedence (`A-07`, `D-13`) → `WorkerOutputValidator` & escalation (`A-03`, `A-18`) → context budget & pool backoff (`A-13`, `A-16`) → capability reconciliation, probe flow & `MAXIMUM` guard (`A-11`, `A-12`, `A-17`, `A-19`).
- **Risks & Rollback:** Strict `tool_calling=True` gating may initially exclude unprobed hosted models until probed — desirable fail-closed behavior; pair with clear CLI hint to run capability probe.
- **Verification Requirements:**
  - *Unit:* `ProviderUsage` round-trip (`OBSERVED`/`UNKNOWN`); word-boundary routing matrix (`prefix`, `author`, `dockerize`, `Security fix`); validator rejection of empty/off-topic outputs; `MAXIMUM` raises without opt-in; semaphore released during backoff.
  - *Integration:* Hosted adapter stub verifies `tools` omitted when `tool_calling` is `None`/`False`; `NoEligibleModelError(escalate_to_coding_agent=True)` sets `BLOCKED` + `needs_senior_escalation=True`.
  - *E2E:* Real Ollama `gemma3:1b` bounded subtask records context checksum, real token counts, and truthful validator verdict; Codex coding run records non-empty `usage_json` (when account returns it).
- **Definition of Done:** Honest capability & usage records, zero unverified tool forwarding, measurable delegation acceptance/rejection gates, `FREE_ONLY` invariant preserved.
- **Exit Criteria:** Passes **Gate 4 (AI/ML & Agent Quality)**.

---

### Workstream E — Product and Terminal UX

- **Objectives:** Deliver a clear, responsive, recoverable, honest terminal coding experience with discoverable commands, real progress feedback, real line editing, and high-signal regression tests.
- **Source Findings & Consolidated IDs:**
  - `CON-18` (`D-03`, `D-04`, `D-05`, `D-08`, `D-09`, `D-10`) — No spinner/streaming, `/apply` help & flag ordering + 5 empty-arg bugs, 36 flat commands & truncated IDs, raw `input()`, silent mock execution, `Ctrl+C`/traceback/`/exit` issues
  - `CON-20` (`C-19`) — Test-suite coverage gaps, weak assertions, mock/env divergence
  - `CON-25` (`D-11`, `D-14`, `D-15`, `D-17`, `E-13`) — Unescaped `/diff`, `/workflow <spec>` dead end, stale docs/hints, overlapping `providers`/`setup` entry points
  - `CON-26` (`A-20`, `A-21`, `D-18`, `D-19`, `D-20`) — Workflow idempotency/parent task, discovery latency/`codex` version, multiline `EOFError`, responsive tables, `NO_COLOR`/accessibility
- **Affected Components & Directories:**
  - `backend/app/tui/shell.py`, `backend/app/cli.py`, `backend/app/workforce/workflows.py`, `backend/app/providers/discovery.py`
  - `backend/app/tests/` (shared prod-matching SQLite fixture + real behavior regression suite)
  - `docs/cli/`, `README.md`, `Makefile`
- **Required Changes:**
  1. Add live spinner, elapsed timer, and streamed event summary during real coding turns (`D-03`).
  2. Add `/apply` to `SLASH_COMMANDS`/`/help`, fix `--allow-protected` flag ordering, fix the 5 empty-arg `Unknown command` bugs (`D-04`), organize `/help` into grouped categories, and accept both short prefixes and full IDs consistently (`D-05`).
  3. Add **`prompt_toolkit` as a core CLI dependency** (Decision 3) providing history, line editing, completion, multiline input without losing buffer on `EOFError`, terminal resizing, and graceful `Ctrl+C`/`Ctrl+D`, while keeping clean non-TTY/piped `stdin` behavior without interactive terminal features and optional rendering where practical (`D-08`, `D-18`, `E-14`).
  4. Never silently run mock execution in `agentos run`; require explicit `--mock` flag and label every line `[MOCK]` (`D-09`).
  5. Handle `Ctrl+C` gracefully (cancel active turn, transition DB session cleanly, print concise actionable errors instead of raw tracebacks, truthful `/exit` message) (`D-10`).
  6. Escape Rich markup in `/diff`, add stats/header/pager (`D-11`); add save/apply flow for `/workflow <spec>` (`D-14`); link workflow steps to root `parent_task_id` (`A-20`); fix `discover_providers()` Codex version & gate Copilot `/user` probe (`A-21`); make Rich tables responsive at 80 cols with `NO_COLOR`/text-legend badges (`D-19`, `D-20`); reconcile CLI docs & entry points (`D-15`, `D-17`, `E-13`).
  7. Replace weak/source-string tests (`test_markdown_memory_initialize_api_matches_shell_caller`, fake cancel test, masked `vm_stat`, skipped `--sql` range) with real behavioral regression tests sharing production SQLite PRAGMAs (`C-19`).
- **Dependencies:** Depends on Workstreams A–D being stabilized so UX and regression tests verify final authoritative contracts.
- **Implementation Order:** Silent mock fix + `/apply` help/flags + `Ctrl+C` handling → live spinner/streaming & safe `/diff` → `prompt_toolkit` + grouped help + consistent IDs → `/workflow` save & doc sync → responsive tables & `NO_COLOR` → comprehensive regression suite (`C-19`).
- **Risks & Rollback:** `prompt_toolkit` is locked as a core CLI dependency (Decision 3); keep clean non-TTY/piped `stdin` fallback when `not sys.stdin.isatty()` and include `prompt_toolkit` in clean-room wheel verification.
- **Verification Requirements:**
  - *Unit:* Command parser matrix (empty args, flags in any order, short/full IDs); `/diff` markup escaping with `[bold red]` literals; `NO_COLOR=1` legend output; `agentos run` fails/prompts without `--mock` when unconfigured.
  - *Integration:* Full regression suite (`C-19`) running against prod-matching SQLite fixture (`WAL`, `foreign_keys=ON`, `busy_timeout=5000`, `expire_on_commit=False`).
  - *E2E:* Real PTY smoke test covering launch, history, tab completion, multiline input, `Ctrl+C`, resize (80 cols), and piped non-TTY invocation.
- **Definition of Done:** Every slash command matches `/help` and docs; zero silent mocks; live PTY test passing; regression suite verifies cancellation, `MERGE_FAILED`, concurrency, `vm_stat`, and offline Alembic.
- **Exit Criteria:** Passes **Gate 5 (Product & Usability)**.

---

### Workstream F — Native Product Installation and Maintenance

- **Objectives:** Enable another developer on native macOS (Apple Silicon) to install, configure, diagnose, upgrade, back up, roll back, and use AgentOS without manual venv repairs.
- **Source Findings & Consolidated IDs:**
  - `CON-09` (`E-01`, `E-02`, `E-04`) — Non-editable wheel install, clean venv outside iCloud
  - `CON-06` (`E-05`, `C-10`) — Packaged Alembic migrations, upgrade/rollback UX
  - `CON-24` (`E-09`, `E-10`, `E-11`, `E-14`) — `pyproject.toml` metadata/extras cleanup, discovery subprocess leak & Homebrew `codex`, Ollama timeout cache, `agentos connect` `is_terminal` guard
  - `CON-25` (`E-13`) — README/Makefile/docs synchronization
  - `CON-26` (`B-19`, `E-15`) — Hash-verified lockfile, `.gitignore` & stray repo artifact hygiene
- **Affected Components & Directories:**
  - `backend/pyproject.toml`, new lockfile (`uv.lock` or hashed requirements), `backend/app/cli.py` (`doctor`, `setup`, `db`), `backend/app/providers/discovery.py`, `backend/app/inference/providers/ollama/adapter.py`, `README.md`, `Makefile`, `docs/cli/`, `.gitignore`
- **Required Changes:**
  1. Clean duplicate/dead extras in `backend/pyproject.toml` (align `pytest` pin, include `prompt_toolkit` as a core CLI dependency per Decision 3, decide optional `[mcp]` extras) and commit a hash-verified lockfile (`E-09`, `B-19`).
  2. Standardize install path on `pipx install` / wheel into a clean venv outside iCloud-synced `~/Desktop` (`E-01`, `E-04`).
  3. Add `agentos doctor` checking Python version, venv integrity/iCloud location, app-data permissions, DB revision & integrity, Keychain backend, `vm_stat` memory headroom, installed coding agents, and Ollama health.
  4. Fix `providers/discovery.py` subprocess termination on timeout + Codex timeout + Homebrew `codex` lookup (`E-10`), and stop `OllamaInferenceProvider._get_client()` from caching the 5s health-check timeout onto real inference/unload calls (`E-11`).
  5. Add `is_terminal` guard in `agentos connect` (`E-14`); sync `README.md`, `Makefile`, and `docs/cli/` (`E-13`); document `.gitignore` hygiene & backup/restore/upgrade procedures (`E-15`).
- **Dependencies:** Depends on Workstream B (wheel migrations, `AppPaths`, backup/restore) and Workstream E (`prompt_toolkit` decision, final CLI commands).
- **Implementation Order:** `pyproject.toml` cleanup + lockfile → discovery/Ollama timeout fixes → `agentos doctor` & `connect` `is_terminal` guard → wheel build & clean-room install guide → README/Makefile/docs sync.
- **Risks & Rollback:** Keep existing `backend/.venv` and stray repo artifacts untouched during automated upgrades; provide explicit user-run cleanup instructions rather than destructive scripts.
- **Verification Requirements:**
  - *Unit:* `discovery.py` timeout kills subprocess; Ollama inference call uses full timeout after health check; `doctor` flags iCloud path & wrong perms.
  - *Integration:* `pip-audit` reports zero critical/high CVEs; `pip check` clean; wheel built and inspected to confirm `alembic/` present and zero test/DB/secret leakage.
  - *E2E:* Clean-room install into a fresh macOS venv outside `~/Desktop` succeeds from unrelated CWD, runs `agentos doctor`, `agentos setup`, `agentos db backup`, and `agentos db upgrade`.
- **Definition of Done:** Reproducible installable wheel + lockfile + `doctor` + accurate installation/backup/upgrade docs verified on a clean Python 3.13 venv.
- **Exit Criteria:** Passes **Gate 2** (install/upgrade) and contributes to **Gate 6 & Gate 7**.

---

## 2. Dependency-Aware Implementation Sequence (Stages 0–5)

| Stage | Name | Workstreams / Consolidated Themes | Why Now | Prerequisites | Unlocks | Blocked Until Complete |
|---:|---|---|---|---|---|---|
| **Stage 0** | **Execution Safety & Trust Boundaries** | Workstream A (P0 core): `CON-01`, `CON-02` (excl. `PolicyConfig` migration), `CON-03`, `CON-10` (elevated P0), `CON-11` (elevated P0) | Must eliminate RCE, unenforced `READ_ONLY`/`PLAN`, unauthenticated MCP, ACP token leaks, arbitrary read/write, fail-open ownership, and secret commits **before** any real provider execution occurs. | External sign-off on Phase 6.1 plan. Stage 0 defines path-policy **interfaces** only and does **not** depend on unimplemented Stage 1 `AppPaths`. | Safe real-provider testing & shared security primitives (`SafeFilePolicy`, `SecretRedactor`, `SubprocessEnvSanitizer`). | Running real coding agents or untrusted-repo checks. |
| **Stage 1** | **Database, Packaging & Session Isolation Foundation** | Workstream B: `CON-09`, `CON-06`, `CON-07`, `C-12` + `E-09` (wheel basics, incl. `prompt_toolkit` core) | Implements `AppPaths`, canonical app-data directory management, `agentos db import --source <path>`, `session_scope()`, offline Alembic, bundled wheel migrations, and backup/restore. **No schema migration may occur before Alembic, backup, and restore foundations pass Gate 2.** | Stage 0 security interfaces defined (no circular dependency). | Safe schema migrations, multi-project isolation, concurrent async DAG execution, clean wheel installs. | Any new Alembic migration (`PolicyConfig`, worker persistence, outbox) or concurrent DB stress test. |
| **Stage 2** | **Core Workflow Integrity, Worktree Lifecycle & 8 GB Stability** | Workstream C: `CON-04`, `CON-05`, `CON-08`, `CON-14`, `CON-15`, `CON-16`, `CON-19`, `CON-22` + `B-18` migration (`PolicyConfig` + append-only `AuditLog`) | With safe boundaries and Gate 2 DB/packaging foundations underneath, fix `/resume`, external app-data state (Decision 2), macOS `vm_stat`, merge retry/completion, worktree GC, stable worker IDs, outbox idempotency, and structured logging. | Stages 0 & 1 complete (Gate 2 passed before schema migrations). | End-to-end reliable real coding workflows without traps, leaks, or false 8 GB memory aborts. | Reliable restart recovery & controlled workflow evaluations. |
| **Stage 3** | **AI/ML Orchestration, Quality Validation & Security Hardening** | Workstream D: `CON-13`, `CON-17`, `CON-21` + Workstream A (P2 hardening): `CON-12`, `CON-23` | Accurate usage accounting, capability-gated tool calls, semantic validation, anchored routing, SSRF pinning, and prompt-injection quarantine build on stable orchestration & observability. | Stages 0–2 complete. | Trustworthy autonomous delegation, honest metrics, hardened research/retrieval. | Declaring AI/ML delegation & research production-grade. |
| **Stage 4** | **Product UX, Native Distribution & Regression Suite** | Workstream E: `CON-18`, `CON-20`, `CON-25`, `CON-26` + Workstream F: `CON-24`, `CON-25`, `CON-26` | Polish UX (`prompt_toolkit`, progress spinner, `/apply`, `[MOCK]` clarity, `Ctrl+C`, `/diff`), finish native install (`doctor`, lockfile, docs), and lock down behavior with the real regression suite (`C-19`). | Stages 0–3 APIs and behaviors frozen. | Developer-ready native macOS product & automated pass/fail test harness. | Controlled sample-project evaluation. |
| **Stage 5** | **Integrated Release-Gate Verification** | Gates 1–6 → Controlled Sample-Project Evaluation → Gate 7 | Separates *implementation complete* (**Gate 6**) from *production ready* (**Gate 7**) via real evidence on disposable projects. | Stages 0–4 complete; all unit/integration tests green. | Honest sign-off on local production readiness (or targeted bugfix loop). | Declaring AgentOS locally production-ready. |

---

## 3. Explicitly Deferred Scope (Must Not Become Hidden Dependencies)

- Docker / container runtime sandboxing.
- Remote deployment, cloud-hosted orchestration, and multi-tenant APIs.
- Web dashboard / browser UI.
- Paid inference or search fallback (`FREE_ONLY` remains default and enforced).
- Unbounded concurrent multi-provider local coding agents on 8 GB Apple Silicon hardware.

---

## 4. Final Locked Architecture Decisions (Phase 6.1)

All five prior open architectural choices are now **locked** (full normative rules in [PRODUCTION_ARCHITECTURE.md §8](file:///Users/rishabhkapur/Desktop/agentos/PRODUCTION_ARCHITECTURE.md)):

1. **Decision 1 — Legacy DB Migration:** Explicit `agentos db import --source <path>` command only. `agentos setup` may detect/explain both root and backend legacy databases, never silently import, merge, replace, or delete. Verified backup first; original untouched; conflict/duplicate reporting; never auto-combine divergent SQLite DBs.
2. **Decision 2 — AgentOS-Generated Memory:** All generated AgentOS runtime state (Markdown projections, LadybugDB graphs, context caches, session-derived state, worktree metadata, agent-generated history) resides under `~/Library/Application Support/AgentOS/projects/<project_id>/`. User-authored repo files (e.g., `AGENTS.md`) remain user-managed; never silently created, overwritten, or committed.
3. **Decision 3 — Terminal UX Dependency:** `prompt_toolkit` is a **core CLI dependency** (history, line editing, completion, multiline, resizing, graceful `Ctrl+C`/`Ctrl+D`), preserving plain non-TTY/piped `stdin` behavior and included in native install & clean-room verification.
4. **Decision 4 — MCP Authentication:** Per-client, project-scoped **cryptographic capability tokens** stored in macOS Keychain; client config holds only a non-secret credential reference resolved at stdio server launch (fail closed on error; bound to client ID, `project_id`, scopes, expiry, revocation; `caller_session_id` is attribution metadata only; never logged or passed in CLI args).
5. **Decision 5 — Verification Command Execution:** Default **DENY** unless explicitly approved (distinct pre-execution approval, separate from mutation permission and merge approval), bound to canonical repo root, config `SHA-256`, exact argv list, permitted cwd, explicit scopes, and expiry/revocation. Config change invalidates approval. Argv-only execution, sanitized env, output/time limits, redacted stdout/stderr, auditable approval. **Explicit non-sandbox warning:** runs with current user's OS privileges; env sanitization alone is never OS sandboxing.
