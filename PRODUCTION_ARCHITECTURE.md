# AgentOS — Target Production Architecture

**Status:** Phase 6 Target Architecture (Planning-Only — Not Yet Implemented)  
**Target Product:** Local-first, terminal-first, native macOS (Apple Silicon, 8 GB unified memory) multi-agent coding orchestration platform  
**System of Record:** SQLite (WAL mode) managed exclusively via Alembic  
**Deferred Scope:** Docker, remote/cloud deployment, multi-tenant web dashboard, paid provider fallback, unbounded multi-provider coding concurrency

---

## 1. Architectural Principles & Design Decisions

1. **Preserve SQLite WAL as the sole transactional system of record.** The Phase 5 audit found concurrency and path defects (`C-02`, `E-02`, `C-01`), not fundamental SQLite inadequacy. Per-task short-lived sessions (`session_scope()`), canonical app-data storage, and Alembic migrations resolve these without introducing Postgres, Redis, or background daemons unsuitable for an 8 GB Mac.
2. **Externalize AgentOS runtime state from target Git repositories.** Databases, graph projections, memory projections, logs, backups, and worktrees live under `~/Library/Application Support/AgentOS/` (`0700` dirs / `0600` files) by default — eliminating `.agentos/` dirty-tree merge traps (`A-04`, `C-06`, `D-02`, `E-07`). Optional committed project rules (e.g., `AGENTS.md`) remain explicitly user-managed.
3. **Fail closed across every trust boundary.** Permissions (`READ_ONLY`, `PLAN`, `ASK`, `AUTO_EDIT`), file ownership, MCP caller auth, safe-file read/write policies, verification commands, and SSRF checks deny by default unless explicitly authorized.
4. **One authoritative helper per cross-cutting policy.** Replace duplicated inline checks with shared primitives (`AppPaths`, `session_scope()`, `SafeFilePolicy`, `SecretRedactor`, `SubprocessEnvSanitizer`, `SystemResourceProbe`).
5. **CLI orchestrates backend services directly.** `AgentOSTerminal` and `agentos` commands call Python services in-process; the MCP stdio server exists solely for external clients (e.g., Antigravity) with mandatory caller authentication and project scoping.
6. **Free-first, 8 GB-aware resource discipline.** Up to `3` senior coding agents, each in a window of its own and each on another account (the owner raised it from `1` on 2026-12-25; short memory still allows only one), + `1` local inference worker + bounded lightweight tools. `FREE_ONLY` policy resides in dedicated config state (never derived from mutable `audit_logs`).

---

## 2. Canonical macOS App-Data Layout & Project Isolation

```text
~/Library/Application Support/AgentOS/          (mode 0700)
├── config.toml                                 (mode 0600) non-secret policy: routing_mode, permission_mode, reasoning_profile
├── agentos.db                                  (mode 0600) single canonical SQLite WAL database
├── agentos.db-wal / agentos.db-shm             (mode 0600)
├── backups/                                    (mode 0700)
│   └── agentos-<YYYYMMDDTHHMMSSffffffZ>-<rev>.db (mode 0600) verified SQLite online backups
├── logs/                                       (mode 0700)
│   └── agentos.jsonl                           (mode 0600) rotating structured redacted logs
├── cache/                                      (mode 0700) transient HTTP/research/discovery caches
└── projects/                                   (mode 0700)
    └── <project_id>/                           (mode 0700) deterministic ID keyed by canonical git root
        ├── graph/                              (mode 0700) LadybugDB projection (derived from SQLite + disk)
        ├── memory/                             (mode 0700) Markdown projections + microsecond history/
        │   ├── rules.md / architecture.md / context.md
        │   └── history/                        (mode 0700) <doc>-<YYYYMMDDTHHMMSSffffffZ>-<sha8>.md (0600)
        └── worktrees/                          (mode 0700) isolated git worktrees (GC-managed)
```

- **Resolution override:** `AGENTOS_HOME` overrides app-data root (used by tests and isolated profiles); `AGENTOS_DATABASE_URL` overrides DB URL (never printed if containing credentials).
- **Project isolation model:** Every CLI/TUI/MCP operation resolves the target repository's canonical `git rev-parse --show-toplevel` (realpath) and maps it to a unique `Project.id` row. `Project.first()` fallback queries (`E-12`) are eliminated everywhere; unindexed repositories trigger explicit initialization or fail closed.

---

## 3. Shared Cross-Cutting Primitives

| Primitive | Target Module | Replaces / Eliminates Findings | Responsibility |
|---|---|---|---|
| `AppPaths` | `backend/app/config.py` | `E-02`, `E-04`, `E-07`, `B-17`, `A-04` | Resolves `~/Library/Application Support/AgentOS/` (or `AGENTOS_HOME`), creates dirs `0700`, exposes canonical paths for DB, config, backups, logs, and per-project dirs. |
| `session_scope()` | `backend/app/database/session.py` | `C-02`, `C-13`, `A-15` | Context-managed short-lived SQLAlchemy `Session` factory per unit of work / asyncio task; services never silently commit caller-owned transactions or share sessions across concurrent coroutines. |
| `SafeFilePolicy` | `backend/app/security/file_policy.py` | `B-05`, `B-06`, `B-07`, `B-08`, `B-20`, `E-08` | Single allowlist/denylist governing reads, searches, `list_directory`, memory writes, `FileOwnership` glob matching (`**` vs `*` segment-aware), symlink realpath escape checks, and selective Git staging. |
| `SecretRedactor` | `backend/app/security/redaction.py` | `B-10`, `B-18`, `E-06` | Single redaction engine covering API keys, Bearer tokens, PEM blocks, GitHub/AWS/Slack/JWT patterns, URL userinfo, and custom registered provider secrets across logs, errors, prompts, audit records, and diffs. |
| `SubprocessEnvSanitizer` | `backend/app/security/env_policy.py` | `B-01`, `B-04`, `E-10` | Minimal per-provider environment allowlists (e.g., Antigravity never receives `GH_TOKEN`/`GITHUB_TOKEN`/`COPILOT_*`; verification commands run without provider secrets). |
| `SystemResourceProbe` | `backend/app/workforce/resources.py` | `A-08`, `C-03`, `E-03` | Single async-safe macOS memory probe parsing `vm_stat` page size dynamically and summing `free + inactive + speculative + purgeable` pages (reclaimable memory) without blocking the event loop. |

---

## 4. Target Subsystem Specifications (15 Core Components)

| # | Subsystem | Primary Modules | Responsibilities | Public / Internal Interfaces | Owned Data | Key Changes vs Current State |
|---:|---|---|---|---|---|---|
| 1 | **Entry Points & Terminal Interface** | `backend/app/cli.py`, `backend/app/tui/shell.py` | Interactive coding terminal (`agentos`), headless commands (`run`, `setup`, `connect`, `doctor`, `db`, `logs`, `mcp`), **`prompt_toolkit` (core CLI dependency)** for editing/history/completion/multiline/resize + clean non-TTY/piped fallback, live progress/timers, `NO_COLOR`/compact tables, graceful `Ctrl+C`/`Ctrl+D`. | Typer commands + `AgentOSTerminal` calling `ChiefOrchestrator` & services directly. | UI session state only (persisted preferences live in `config.toml` / `AgentConfig`). | Fix `/resume` (`A-02`), `/apply` help & flag order (`D-04`), safe escaped `/diff` (`D-11`), explicit `[MOCK]` labeling (`D-09`), honest banner (`D-07`), `isatty` guards (`E-14`). |
| 2 | **Chief Orchestrator & Workflow Engine** | `backend/app/workforce/orchestrator.py`, `backend/app/workforce/workflows.py` | Classifies user objectives (word-boundary/structured intent, never unanchored substrings), instantiates DAG workflows under a root objective `Task`, enforces approval gates, coordinates custom workflow save/apply. | `submit_objective()`, `instantiate_workflow()`, `save_custom_workflow()`. | Workflow run metadata & root-child task linkage in SQLite. | Replace substring heuristics (`A-07`, `D-13`); detect actual `default_branch`; add root `parent_task_id` & idempotency (`A-20`); enforce explicit `--confirm` on `MAXIMUM` (`A-19`). |
| 3 | **Task DAG & Scheduler** | `backend/app/core/dag_scheduler.py`, `backend/app/core/task_state.py`, `backend/app/workforce/parallel.py` | Deterministic priority DAG execution, strict `TRANSITIONS` enforcement, asyncio-native cancellation, lease-based `AdaptiveResourceManager`, bounded backpressure retry/wait. | `run_dag()`, `transition_task()`, `cancel_task()`, `acquire_lease()`. | `Task`, `TaskDependency`, `TaskCheckpoint` via short-lived `session_scope()`. | Eliminate shared async `Session` (`C-02`), `asyncio.run()` inside sync paths & `BaseException` swallowing (`C-08`), silent backpressure exit & double-release (`A-08`, `C-16`). |
| 4 | **Workforce & Agent Lifecycle** | `backend/app/workforce/manager.py`, `backend/app/services/session_service.py` | Registers/rehydrates persistent worker identities, preserves provider category (`coding_agent` vs `inference`), manages live session handle cache, handles graceful restart recovery & `continue_session()`. | `rehydrate_from_db()`, `get_active_workers()`, `continue_session()`. | `Agent`, `Session`, `WorkerRun` rows in SQLite; transient live process handles in `ProviderManager`. | Keep original worker IDs on restart (`A-05`, `C-15`, `D-06`), persist provider category (`A-05`), fix stateful handle cache (`A-06`), separate active vs idle vs historical counts. |
| 5 | **Senior Coding-Agent Interfaces & Adapters** | `backend/app/providers/{base,manager,events,discovery}.py`, `{antigravity,codex,copilot}/` | Unified `SeniorAgentInterface` for Antigravity ACP, Codex SDK, and Copilot ACP. Normalizes streamed events, enforces native sandbox/permission flags, captures `ProviderUsage`, manages clean subprocess shutdown. | `start_session()`, `send_turn()`, `stream_events()`, `cancel()`, `close()`. | Normalized `ExecutionEvent` & `ProviderUsage` persisted via `TaskDispatchService`. | Enforce `READ_ONLY`/`PLAN`/`ASK`/`AUTO_EDIT` in adapters (`B-02`, `D-01`), isolate ACP env (`B-04`), serialize `ProviderUsage` accurately (`A-01`, `C-09`), fix discovery timeouts & Homebrew lookup (`E-10`, `A-21`). |
| 6 | **Inference Workers & Routing** | `backend/app/inference/` | Capability-verified routing across Ollama + 6 hosted adapters (`FREE_ONLY` default), token-aware context budgeting, rate limiting (semaphores released during backoff), opt-in capability smoke probes, escalation signals. | `InferenceRouter.route()`, `InferenceWorkerPool.execute_routed()`, `probe_capabilities()`. | `ModelProfile`, `UsageRecord`, quota/rate-limit windows in SQLite. | Gate `tools` forwarding on verified `tool_calling=True` (`A-09`), rank by parameter count + empirical metrics (`A-17`), fix Ollama timeout cache (`E-11`), propagate `escalate_to_coding_agent` (`A-18`), fix `delegation/quality.py` (`A-03`). |
| 7 | **Universal Tool Registry & Authorization Boundary** | `backend/app/tools/{registry,broker,policy,dev_tools,code_intel}.py`, `backend/app/mcp/server.py` | Single authoritative tool registry for internal agents and external MCP clients. Enforces **Keychain-backed per-client, project-scoped cryptographic capability tokens** (MCP config holds only a non-secret credential reference resolved at server launch; `caller_session_id` is attribution metadata only, never auth proof), `SafeFilePolicy`, `FREE_ONLY`, approval class, and bounded output sizes. | `ToolBroker.execute()`, `AgentOSMCPServer.call_tool()` (with mandatory capability-token validation bound to client ID, `project_id`, scopes, expiry, and revocation). | `ToolAudit` records (redacted) in SQLite; token secrets live exclusively in macOS Keychain. | Authenticate MCP callers with Keychain capability tokens & fail closed on Keychain/token errors (`B-03`), enforce `SafeFilePolicy` on `get_memory`/`search_project_files`/`list_directory` (`B-05`, `B-20`), cap MCP `stdio` line reads (`B-20`). |
| 8 | **Security & Approval Services** | `backend/app/security/`, `backend/app/workforce/permissions.py`, `backend/app/services/approval_service.py`, `backend/app/credentials/` | macOS Keychain secret storage (`keyring`), `PermissionGuard` (allowlisted actors), diff-hash-bound `Approval` records, re-verified `--allow-protected` merges, append-only `AuditLog` with SHA-256 chain. | `PermissionGuard.check()`, `ApprovalService.verify_for_merge()`, `CredentialManager.get()`. | `ProviderCredential` (metadata only), `Approval`, append-only `AuditLog`, separate `PolicyConfig` table. | Move `routing_mode` & `permission_mode` out of mutable `audit_logs` (`B-18`, `D-12`), add SQLite `BEFORE UPDATE/DELETE` triggers (`B-18`), fix `ChainerBackend` (`B-12`), enforce `PermissionGuard.set_mode()` allowlist (`B-20`), re-verify `Approval` on `--allow-protected` (`B-14`). |
| 9 | **Workspace, Git Worktree & Integration Lifecycle** | `backend/app/workspaces/{ownership,locks,integration,proposals,verification}.py`, `backend/app/services/workspace_service.py` | Per-task isolated worktrees under app-data, fail-closed segment-aware `FileOwnership`, non-committing `WorkspaceLockManager`, secret-filtered selective Git staging, retryable merge state machine, worktree GC. | `create_worktree()`, `checkpoint()`, `create_proposal()`, `apply_merge()`, `gc_worktrees()`. | `Workspace`, `FileOwnershipClaim`, `WorkspaceLock`, `IntegrationProposal` in SQLite. | Fail-closed ownership & segment-aware globs (`B-07`), replace `git add -A` (`B-08`, `C-06`, `E-08`), add `RETRYABLE_PREFLIGHT_FAILED` / retry from `MERGE_FAILED` & `VERIFYING`→`COMPLETED` (`C-04`), worktree `remove`/`prune` (`C-05`), `rmtree` root guard (`B-20`), fix lock TOCTOU (`C-13`). |
| 10 | **SQLite Transactional System of Record** | `backend/app/database/{models,session}.py` | Single canonical WAL DB at `~/Library/Application Support/AgentOS/agentos.db` (`0600`), `foreign_keys=ON`, `busy_timeout=5000`, `session_scope()`, zero runtime `create_all()`. | `session_scope()`, `get_db()`, `verify_schema_revision()`. | All authoritative entities: projects, tasks, sessions, workers, ownership, locks, proposals, approvals, messages, outbox, usage, audit. | Eliminate CWD split-brain (`E-02`), eliminate shared async `Session` (`C-02`), enforce `0600` file permissions (`B-17`), fix `MessageService.deliver()` claim locking (`C-14`). |
| 11 | **Alembic Migration & Backup Architecture** | `backend/alembic/`, `backend/app/database/backup.py` | Migrations bundled inside wheel (`package-data`), offline `--sql`-compatible revisions, pre-upgrade automatic SQLite online backup + integrity verification, rollback restore command, and explicit non-destructive legacy import (`agentos db import --source <path>`). | `agentos db upgrade`, `agentos db backup`, `agentos db restore <file>`, `agentos db import --source <path>`, `agentos db status`. | Versioned `.db` snapshots in `backups/` (`0600`) + `alembic_version`. | Fix 5 offline `--sql` revisions (`C-01`), package `alembic*` in wheel (`C-10`, `E-05`), remove `create_all()` from `cli.py:db()` (`D-16`), add automated backup/restore (`C-12`) & explicit legacy DB importer (Decision 1). |
| 12 | **LadybugDB & Markdown Memory Projections** | `backend/app/memory/{coordinator,graph_store,markdown_store,indexer,session_bootstrap}.py` | Derived read projections fed exclusively via SQLite transactional outbox (`idempotency_key` + claim lease). Restricts memory writes to approved project memory dir. Prunes deleted files & qualifies module names. | `MemoryCoordinator.propose_update()`, `process_outbox()`, `ProjectIndexer.index_project()`. | `MemoryOutbox` in SQLite; derived LadybugDB & Markdown files under `projects/<id>/`. | Never commit caller txn or drop events when `graph_store=None` (`A-15`, `C-07`), strict write allowlist blocking arbitrary repo files (`B-06`), microsecond archive filenames & pruned/qualified indexing (`A-14`, `C-17`), store under app-data (`E-07`). |
| 13 | **Research & Retrieval Subsystem** | `backend/app/research/{engine,search,browser,schemas}.py` | Multi-provider search adapters, pinned-IP streaming `PageRetriever` (byte cap + redirect re-validation), prompt-injection quarantine boundary separating untrusted external text from trusted instructions. | `ResearchEngine.search()`, `PageRetriever.fetch()`. | Redacted cached results in `cache/`; citations with provenance. | Pin resolved IP to stop DNS-rebinding TOCTOU, block `100.64.0.0/10` CGNAT & zone IDs (`B-09`), stream responses with max byte cap (`B-15`), quarantine untrusted HTML/injection text (`B-11`), block URL userinfo & validate Cloudflare `account_id` (`B-16`). |
| 14 | **Structured Logs, Metrics & Usage Accounting** | `backend/app/observability/`, `backend/app/inference/usage_tracker.py`, `backend/app/routing/metrics.py` | Rotating redacted JSONL file logger (`logs/agentos.jsonl`, `0600`), crash diagnostics, real `agentos logs --follow` tailing, accurate `ProviderUsage` persistence distinguishing `OBSERVED` vs `ESTIMATED` vs `UNKNOWN`. | `get_logger()`, `record_usage()`, `tail_logs()`. | Redacted JSONL logs + `UsageRecord` / `turn.usage_json` rows in SQLite. | Replace zero-logging state & stubbed `logs --follow` (`E-06`), fix dropped Codex `usage_json` (`A-01`, `C-09`), unify `SecretRedactor` (`B-10`). |
| 15 | **Native Installation & Configuration System** | `backend/pyproject.toml`, `backend/app/cli.py`, `docs/cli/` | Standard wheel-first installation (`pipx` / clean venv outside `~/Desktop` iCloud), `alembic*` bundled, lockfile with hashes, `agentos doctor` diagnosing venv/iCloud/DB/Keychain/providers/memory, accurate docs. | `agentos setup`, `agentos doctor`, `agentos connect`, `agentos db ...`. | `config.toml` (`0600`), Keychain refs, installed wheel metadata. | Remove `pip install -e` hints (`E-01`), clean venv guidance avoiding iCloud (`E-04`), fix duplicate/dead extras & pin drift (`E-09`, `B-19`, `C-10`), sync README/Makefile/docs (`E-13`, `D-15`, `D-17`). |

---

## 5. Boundaries Matrix (Trust, Credential, Transaction & Concurrency)

| Boundary | Rule | Enforced At |
|---|---|---|
| **Trust Boundary 1 — External Repo Verification Config** | Default **DENY**. Untrusted `.agentos.json` / `pyproject.toml` verification commands require explicit **verification-command execution approval** (distinct from mutation permission and integration/merge approval) bound to canonical repo root, config `SHA-256`, exact executable + argv list, permitted cwd, explicit scopes, and expiry/revocation. Config changes invalidate prior approval. Execute via argv list (no shell), sanitized env, output-size & timeout limits, and redacted stdout/stderr. **Warning:** Approval + sanitized env is **not** OS-level sandboxing — native macOS commands run with the current user's OS privileges. | `VerificationRunner` + `ApprovalService` + `SubprocessEnvSanitizer` + `SecretRedactor` (`B-01`, `C-11`, Decision 5). |
| **Trust Boundary 2 — External MCP Clients** | Every MCP call requires a valid **per-client, project-scoped cryptographic capability token** stored in macOS Keychain. MCP client config stores only a non-secret credential reference resolved at server launch (never logged or passed in CLI args). Authorization binds to client ID, `project_id`, scopes, expiry, and revocation. Missing/invalid/expired/revoked tokens or Keychain lookup failures **fail closed**. `caller_session_id` is attribution/context metadata only, never authentication proof. File access goes through `SafeFilePolicy`. | `AgentOSMCPServer` + `CredentialManager` (`B-03`, `B-05`, `B-06`, `B-20`, Decision 4). |
| **Trust Boundary 3 — Untrusted Web / Tool Content** | Retrieved pages, search snippets, and external files are wrapped as untrusted data blocks, never merged into system instructions, and checked by `SecretRedactor` + injection quarantine before synthesis. | `PageRetriever` + `ResearchEngine` + `ContextPackager` (`B-09`, `B-11`, `B-15`). |
| **Trust Boundary 4 — Pictures** (owner's yes, 2026-12-24) | A picture goes only to a model at Groq or at Cloudflare itself (`@cf/`) that a person allowed and that has named the colours of a test picture. All other providers refuse the whole request. Text, place, time and previews are taken out first. What may come from a private file stays here. `ASK` asks once for each task; what can show the person's own photos is asked about in every mode. Words about such a photo go no further than the photo. | `may_see` in `inference/free_models.py`, `InferenceProvider._checked`, `InferenceWorkerPool`, `core/pictures.py`, `services/pictures.py`, `services/photos.py` |
| **Trust Boundary 5 — Browser** (owner's yes, 2026-12-24) | An installed browser, invisible, with an empty profile and no network. AgentOS answers each request: from the files of the change, or for public pages with the checks of Boundary 3. Only reading requests. No sign-in, form, download, second window, other app or call between browsers. One at a time, never beside a local model. | `core/page_view.py`, `services/pages.py`, `research/browsing.py` |
| **Trust Boundary 6 — Folders of the person** (owner's yes, 2026-12-24) | Files outside of projects are only moved or renamed, by a person at a terminal, after a yes for exactly the list that was shown, in every mode. Nothing is replaced or deleted, and each run can be undone. No agent, model or MCP tool has a way in. | `services/file_moves.py`, `tui/files.py` |
| **Credential Boundary** | Secrets exist only in macOS Keychain (retrieved in-memory for the single owning adapter call). ACP subprocesses receive only their own provider's allowlisted env vars. Secrets never enter SQLite, logs, Markdown memory, prompts, diffs, or Git commits. | `CredentialManager` + `SubprocessEnvSanitizer` + `SecretRedactor` + `SafeFilePolicy` (`B-04`, `B-10`, `B-17`). |
| **Transaction Boundary** | Each discrete state transition or task step opens a short-lived `session_scope()`. Memory outbox rows commit in the *same* SQLite transaction as their domain update; LadybugDB/Markdown projections run asynchronously outside the transaction with idempotent replay. | `session_scope()` + `MemoryCoordinator` (`C-02`, `C-07`, `C-13`, `C-14`). |
| **Concurrency Boundary (8 GB Default)** | Default caps: `max_coding_agents=3` (`AGENTOS_CODING_AGENTS`; a further agent needs 1,024 MB free; one session for each account), `max_local_inference_workers=1`, `max_loaded_ollama_models=1`, `max_lightweight_tools=2`. Leases are lock-guarded single-use tokens; `InferenceWorkerPool` releases semaphores during retry backoff. | `AdaptiveResourceManager` + `SystemResourceProbe` + `InferenceWorkerPool` (`C-03`, `C-16`, `A-08`, `A-16`). |

---

## 6. Persistent vs Transient State & Failure Recovery Semantics

- **Persistent (authoritative, backed up):** SQLite `agentos.db` (`Project`, `Task`, `TaskDependency`, `Session`, `Agent`, `WorkerRun`, `Workspace`, `FileOwnershipClaim`, `WorkspaceLock`, `IntegrationProposal`, `Approval`, `Message`, `MemoryOutbox`, `UsageRecord`, `PolicyConfig`, append-only `AuditLog`); `config.toml`; macOS Keychain items.
- **Persistent (derived, rebuildable):** `projects/<id>/graph/` (LadybugDB), `projects/<id>/memory/` (Markdown + microsecond history), `backups/`, `logs/agentos.jsonl`.
- **Transient (ephemeral, safe to lose on restart):** Live ACP/SDK subprocess handles, `AdaptiveResourceManager` leases, rate-limit backoff timers, in-memory stream buffers, `cache/`.
- **Crash / restart recovery contract:** On restart, `WorkforceManager.rehydrate_from_db()` restores exact persisted worker IDs & categories, detects orphaned `RUNNING` tasks/sessions and transitions them to `INTERRUPTED`/`FAILED` (never silently orphaned), rebuilds context from SQLite + memory projections, replays unacknowledged `MemoryOutbox` rows idempotently, and leaves unapproved proposals intact for explicit retry or approval.

---

## 7. Architecture Diagrams (Mermaid)

### 7.1 Overall System Architecture

```mermaid
flowchart TD
    User["Developer (macOS Terminal)"] --> CLI["CLI / AgentOSTerminal (prompt_toolkit + Rich)"]
    ExtMCP["External MCP Client (e.g., Antigravity)"] --> MCP["MCP stdio Server (Token + project_id Auth)"]

    CLI --> Orch["ChiefOrchestrator & WorkflowEngine"]
    MCP --> ToolBroker["ToolBroker & ToolRegistry"]
    Orch --> Sched["DAGScheduler & ParallelWorkforceRunner"]
    Sched --> ResMgr["AdaptiveResourceManager + SystemResourceProbe"]
    Sched --> WM["WorkforceManager (Stable Worker IDs)"]

    WM --> Senior["Senior Agents: Antigravity ACP | Codex SDK | Copilot ACP"]
    WM --> InfPool["InferenceWorkerPool & InferenceRouter (FREE_ONLY)"]
    Orch --> ToolBroker
    ToolBroker --> Safe["SafeFilePolicy + SecretRedactor + SubprocessEnvSanitizer"]
    ToolBroker --> Research["ResearchEngine & PageRetriever (Pinned IP, Byte Cap)"]
    ToolBroker --> WS["Workspace / Worktree / Ownership / Lock / Integration"]

    Orch --> DB[("SQLite WAL (App Support/AgentOS/agentos.db)")]
    Sched --> DB
    WM --> DB
    WS --> DB
    Safe --> KC["macOS Keychain (keyring)"]
    Safe --> Audit["Append-Only AuditLog & JSONL Logs"]

    DB --> Outbox["MemoryOutbox Worker (Idempotent)"]
    Outbox --> Graph["LadybugDB Graph Projection"]
    Outbox --> MD["Markdown Memory Projection"]
```

### 7.2 Real Coding Workflow (Objective → Approval-Gated Integration)

```mermaid
sequenceDiagram
    participant U as User
    participant T as AgentOSTerminal
    participant O as ChiefOrchestrator
    participant S as DAGScheduler
    participant P as PermissionGuard & Policy
    participant A as Senior Coding Agent
    participant W as WorkspaceService / Worktree
    participant V as VerificationRunner
    participant I as IntegrationProposalService

    U->>T: Natural-language objective
    T->>O: submit_objective(project_id, text)
    O->>O: Intent classification + root Task + DAG (word-boundary rules)
    O->>S: run_dag(per-task session_scope)
    S->>P: Check permission_mode + FileOwnership (fail-closed)
    P-->>S: Authorized scope & sanitized env
    S->>W: Create isolated worktree (under App Support)
    S->>A: Execute turn (native sandbox flags + live progress)
    A-->>S: Streamed events + ProviderUsage + file edits
    S->>W: Selective git stage (SafeFilePolicy, no .pyc/.env/.agentos)
    S->>P: Check verification-command approval (repo root, config SHA-256, argv, cwd — distinct from mutation & merge approval)
    P-->>S: Verification approved (explicit non-sandbox warning; sanitized env)
    S->>V: Execute argv list (no shell, timeout & output caps, redacted stdout/stderr, no bytecode)
    V-->>I: Evidence-based pass/fail result
    I-->>U: Create diff-hash-bound IntegrationProposal
    U->>I: Explicit /approve (merge approval — distinct from verification approval; re-verifies Approval row)
    I->>W: Merge to target branch, transition task -> COMPLETED, GC worktree
```

### 7.3 Tool Authorization and Execution Boundary

```mermaid
flowchart LR
    Req["Tool Call (Internal Agent or External MCP)"] --> Auth{"Caller Auth & project_id Match?"}
    Auth -- "No / Missing" --> Deny1["DENY (Fail Closed) + Audit"]
    Auth -- "Yes" --> Cap{"Capability & FREE_ONLY Policy OK?"}
    Cap -- "No" --> Deny2["DENY + Suggest Escalation"]
    Cap -- "Yes" --> Perm{"PermissionGuard Mode Allows Action?"}
    Perm -- "Denied" --> Deny3["DENY (READ_ONLY / PLAN)"]
    Perm -- "ASK" --> Confirm["Explicit User Approval"]
    Confirm -- "Rejected" --> Deny3
    Perm -- "Allowed" --> FileCheck["SafeFilePolicy (Realpath, Ownership, Secret Denylist)"]
    Confirm -- "Approved" --> FileCheck
    FileCheck -- "Blocked" --> Deny4["DENY + Redacted Audit"]
    FileCheck -- "Pass" --> Exec["Execute (Sanitized Env, Bounded Output, Timeout)"]
    Exec --> Redact["SecretRedactor + Untrusted-Data Framing"]
    Redact --> Out["Return Result + Persist ToolAudit"]
```

### 7.4 SQLite Outbox & Memory Projection Flow

```mermaid
flowchart LR
    Svc["Domain Service (short-lived session_scope)"] --> Tx["Single SQLite Transaction"]
    Tx --> Domain["Domain Row Update (Task / Artifact / Memory)"]
    Tx --> OutboxRow["MemoryOutbox Row (PENDING, idempotency_key)"]
    OutboxRow --> Worker["Outbox Processor (Lease Claim + Retry)"]
    Worker --> CheckGraph{"graph_store available?"}
    CheckGraph -- "No" --> Keep["Keep PENDING (Never Silent Drop)"]
    CheckGraph -- "Yes" --> Allow{"Target in Approved Memory Dir?"}
    Allow -- "No" --> Reject["Mark REJECTED + Audit (B-06)"]
    Allow -- "Yes" --> Apply["Update LadybugDB + Atomic Markdown (us backup, 0600)"]
    Apply --> Ack["Mark APPLIED in SQLite"]
    Apply -- "Error" --> Retry["Exponential Backoff / Dead-Letter Visibility"]
```

### 7.5 Failure, Checkpoint, Retry and Recovery Flow

```mermaid
flowchart TD
    Run["Task RUNNING (Worktree Isolated)"] --> Check{"Outcome"}
    Check -- "Ctrl+C / Crash" --> Orphan["On Restart: Mark INTERRUPTED, Preserve Worker ID & Session"]
    Orphan --> Resume["/resume <session-id> (Async Continuation + Context Rebuild)"]
    Check -- "Pre-flight Dirty / Conflict" --> Retryable["PREFLIGHT_FAILED (Retryable, Not Terminal)"]
    Retryable --> Fix["Clean / Refresh Worktree & Retry Proposal"]
    Check -- "Verification Failed" --> Failed["FAILED (Evidence Preserved, Escalate or Fix)"]
    Check -- "Merge Applied" --> Done["Transition VERIFYING -> COMPLETED + Worktree GC"]
    Check -- "Memory Pressure" --> Defer["Bounded Wait / Backpressure Status (No Silent Exit)"]
```

### 7.6 Native macOS Installation, Initialization & Upgrade Flow

```mermaid
flowchart TD
    Install["Install Wheel (pipx / Clean Venv Outside ~/Desktop iCloud)"] --> Check["pip check Clean"]
    Check --> Launch["agentos setup / doctor"]
    Launch --> Dirs["Create ~/Library/Application Support/AgentOS/ (0700)"]
    Dirs --> Backup{"Existing agentos.db?"}
    Backup -- "Yes" --> Snap["Auto SQLite Online Backup (0600) + Integrity Check"]
    Backup -- "No" --> InitDB["Run Bundled Alembic upgrade head"]
    Snap --> InitDB
    InitDB --> Verify["Verify Revision + PRAGMA integrity_check + 0600 Perms"]
    Verify --> Keys["Detect Native Coding Agents & Optional Keychain Setup"]
    Keys --> Ready["Ready (FREE_ONLY Default, Explicit Real vs Mock Indicator)"]
```

---

## 8. Final Architecture Decisions (Locked — Phase 6.1)

These five decisions are **final and locked** prior to Stage 0 implementation:

1. **Decision 1 — Legacy Database Migration (`agentos db import --source <path>`):** `agentos setup` may detect legacy databases (both root `agentos.db` and `backend/agentos.db`) and explain available choices, but must **never** silently import, merge, replace, or delete any database. The user explicitly selects the source via `agentos db import --source <path>`. Before importing, AgentOS creates and verifies a backup, leaves the original database untouched, detects duplicate project IDs and conflicting records, reports records that cannot be safely imported, and never automatically combines divergent SQLite databases.
2. **Decision 2 — AgentOS-Generated Memory (External App-Data Only):** All generated AgentOS runtime state lives under `~/Library/Application Support/AgentOS/projects/<project_id>/` — including Markdown memory projections, LadybugDB graph databases, context caches, session-derived internal state, worktree metadata, and agent-generated internal history. User-authored repository files such as `AGENTS.md` remain user-managed; AgentOS must not silently create, overwrite, or commit memory files in user repositories. Any explicitly approved modification to user-authored files uses the normal permission and approval system.
3. **Decision 3 — Terminal UX Dependency (`prompt_toolkit` Core):** `prompt_toolkit` is a **core CLI dependency** providing history, line editing, completion, multiline input, terminal resizing, and graceful `Ctrl+C`/`Ctrl+D` handling. Non-TTY/piped `stdin` continues using plain standard behavior without interactive terminal features; terminal rendering stays optional where practical. `prompt_toolkit` is included in native wheel packaging and clean-room verification.
4. **Decision 4 — MCP Authentication (Keychain Capability Tokens):** MCP uses **per-client, project-scoped cryptographic capability tokens** protected through macOS Keychain (compatible with stdio MCP launch):
   - Token secrets are stored exclusively in Keychain; MCP client config holds only a **non-secret credential reference**.
   - At MCP server launch, the server resolves the credential reference from Keychain (failing closed on Keychain/resolution failure).
   - Authorization binds to client identity, `project_id`, scopes, expiry, and revocation state; missing, invalid, expired, or revoked tokens are rejected.
   - `caller_session_id` is **attribution/context metadata only** — never proof of authentication.
   - Tokens are never logged or passed via command-line arguments.
5. **Decision 5 — Verification Command Execution (Explicit Hash-Bound Approval, Non-Sandbox Warning):** Default policy is **DENY** unless explicitly approved. Approval is a **distinct pre-execution authorization step** (separate from mutation permission and integration/merge approval) tied to: canonical repository root, `SHA-256` of the verification configuration, exact executable and argument list, permitted working directory, explicit verification command scopes, and approval expiry/revocation. Any config change invalidates prior approval. Execution uses argv lists (no shell interpolation), sanitized environment variables (no provider API keys or unrelated credentials), output-size and execution-time limits, redacted stdout/stderr before persistence, and auditable approval records. **Explicit non-sandbox warning:** Approval does *not* equal OS-level sandboxing; on native macOS execution without verified OS-level isolation, commands execute with the current user's operating-system privileges. Environment sanitization alone is never claimed to provide a sandbox.

---

## 9. Explicitly Deferred Scope

The following are **intentionally excluded** from the target local-first product and must never become hidden dependencies:
- Docker / container sandboxing runtime.
- Remote deployment, cloud-hosted orchestration, and multi-tenant API servers.
- Web dashboard / browser control plane.
- Automatic paid-provider fallback (`FREE_ONLY` remains default and enforced).
- Unbounded concurrent local multi-provider coding agents on 8 GB Apple Silicon hardware.
