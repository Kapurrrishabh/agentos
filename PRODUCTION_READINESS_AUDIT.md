# AgentOS — Phase 5 Consolidated Production Readiness Audit

**Target Repository:** `/Users/rishabhkapur/Desktop/agentos` (current working tree, `main` `HEAD = 39acf93`, uncommitted Phase 4 / 4.5 changes preserved)  
**Rescue Branch:** `rescue/phase45-accidental-commit` → `e157fd0` (intact, unmodified)  
**Audit Mode:** Independent, **read-only**, five-role audit (zero source, test, doc, config, dependency, database, or Git-history modifications)  
**Target Environment:** Local macOS (Apple Silicon, 8 GB unified memory, Python 3.13)

> [!CAUTION]
> **Overall Local Production-Readiness Verdict: NOT READY FOR LOCAL PRODUCTION**  
> Across five independent audits, **95 raw findings** were recorded (`0` BLOCKER, `11` CRITICAL, `41` HIGH, `35` MEDIUM, `8` LOW), consolidating into **26 distinct architectural/operational themes**. While Phase 4.5 proved a narrow single-agent workflow demonstration, severe security (untrusted-config RCE, unenforced permission modes, unauthenticated fail-open MCP), reliability (shared async SQLAlchemy session, broken offline migrations, broken macOS `vm_stat` probe, `.agentos/` dirty-merge trap, `/resume` runtime crash), and packaging defects (broken macOS Python 3.13 editable install, CWD-relative DB split-brain, corrupted `backend/.venv`, missing Alembic migrations in wheel) prevent declaring AgentOS locally production-ready.

---

## 1. Role Completion & Recovery Matrix (Roles A–E)

A prior status summary mistakenly stated *"Roles A, B, C and B's reports were cut off mid-text"* (repeating Role B). Direct inspection of every subagent's `transcript_full.jsonl` resolved that ambiguity completely: **all five independent subagents finished their full reports prior to any post-completion 429 quota notifications.** Roles A, B, and C only appeared truncated in the parent conversation inbox because their `send_message` payloads (`50.9–56.5 KB`) exceeded the ~48.5 KB parent message-delivery buffer. **Zero subagents required re-running**, and zero findings were omitted or rewritten.

| Role | Audit Area | Report File | Subagent ID | Payload Size | Original Inbox State | Transcript Recovery Status | B | C | H | M | L | Total |
|---|---|---|---|---:|---|---|---:|---:|---:|---:|---:|---:|
| **A** | AI/ML & Multi-Agent Architecture | [AI_ML_AGENT_ARCHITECTURE_AUDIT.md](file:///Users/rishabhkapur/Desktop/agentos/AI_ML_AGENT_ARCHITECTURE_AUDIT.md) | `7aa1142e-9e7b-4c63-9b25-14316b60ee3f` | 52,998 chars | Truncated mid-`A-19` (`-4,262 B`) | **Recovered 100% verbatim** (`line 77`) | 0 | 1 | 9 | 9 | 2 | **21** |
| **B** | Security & Privacy | [SECURITY_PRIVACY_AUDIT.md](file:///Users/rishabhkapur/Desktop/agentos/SECURITY_PRIVACY_AUDIT.md) | `7335f6cf-f436-4d6d-88b8-ee2ab234cd49` | 56,553 chars | Truncated mid-`B-18` (`-7,775 B`) | **Recovered 100% verbatim** (`line 87`) | 0 | 3 | 8 | 7 | 2 | **20** |
| **C** | QA, Reliability & Test Engineering | [QA_RELIABILITY_AUDIT.md](file:///Users/rishabhkapur/Desktop/agentos/QA_RELIABILITY_AUDIT.md) | `996dfc80-abd2-41c1-887f-30ca32c03ad3` | 50,955 chars | Truncated mid-`C-19` (`-2,185 B`) | **Recovered 100% verbatim** (`line 84`) | 0 | 3 | 10* | 6 | 0 | **19** |
| **D** | Product Design & Terminal UX | [PRODUCT_TERMINAL_UX_AUDIT.md](file:///Users/rishabhkapur/Desktop/agentos/PRODUCT_TERMINAL_UX_AUDIT.md) | `c959877c-ae74-4c0d-a406-ed93910899c1` | 48,271 chars | Complete | **Verified verbatim** (`line 55`) | 0 | 2 | 8 | 7 | 3 | **20** |
| **E** | Platform, Packaging & Forward-Deployed | [PLATFORM_PACKAGING_AUDIT.md](file:///Users/rishabhkapur/Desktop/agentos/PLATFORM_PACKAGING_AUDIT.md) | `43626cfb-160c-40c9-bed7-c8f3407f34ba` | 42,297 chars | Complete | **Verified verbatim** (`line 81`) | 0 | 2 | 6 | 6 | 1 | **15** |
| **All** | **Raw Findings Sum (Un-deduplicated)** | **6 deliverables total** | — | **251,074 chars** | 3 inbox-truncated, 2 complete | **5 / 5 complete (0 re-runs)** | **0** | **11** | **41** | **35** | **8** | **95** |

*\*Note on Role C arithmetic:* Role C's original verdict sentence reads `9 HIGH findings (C-04–C-12, C-19)`. That list contains **10** finding IDs (`C-04`, `C-05`, `C-06`, `C-07`, `C-08`, `C-09`, `C-10`, `C-11`, `C-12`, `C-19`). Role C's original text is preserved verbatim in `QA_RELIABILITY_AUDIT.md`; this consolidated report uses the exact count **10 HIGH** (yielding **41 HIGH** and **95 total**).

---

## 2. Executive Assessment & Verdict

AgentOS has a strong conceptual architecture and several well-implemented security/data foundations — verified during Role B's audit:
- Live macOS Keychain backend (`keyring.backends.macOS.Keyring`, `is_secure=True`) rejecting insecure fallbacks (`backend/app/credentials/security.py`).
- Parameterized Cypher queries with strict `NODE_TYPES`/`REL_TYPES` allowlists in LadybugDB (`backend/app/memory/graph_store.py`).
- Clean Alembic URL precedence without credential logging in `backend/alembic/env.py`.
- Zero secret-pattern hits across both `backend/agentos.db` (31 tables) and root `agentos.db` (14 tables).
- Metadata-only `ProviderCredential` table and hidden secret prompt (`hide_input=True`) in `agentos connect`.
- Strong policy defaults inside `backend/app/tools/policy.py` (`FREE_ONLY`, approval gates, caller restrictions).

However, **the runtime wiring between components breaks several core safety, reliability, UX, and packaging guarantees:**
1. **Security boundaries fail open or are bypassed** at execution entry points (untrusted verification commands execute with full `os.environ`; `/permission` modes are not enforced in Codex, Copilot, or Antigravity real turns; MCP lacks authentication and fails open without `caller_session_id`; ACP subprocesses leak cross-provider tokens; `MemoryCoordinator` / `propose_memory_update` can write arbitrary project files; `FileOwnership` returns `True` when no/expired claims exist).
2. **Core operational flows break or silently discard state** (`/resume <session-id>` crashes at runtime due to missing `asyncio.run`, missing kwargs, and dict-subscripting a Pydantic model; Codex/senior `usage_json` is silently dropped as `{}`; `apply_merge()` is trapped by AgentOS's own `.agentos/` directory pollution; `MERGE_FAILED` lacks retry and merged tasks stay `VERIFYING`; single SQLAlchemy `Session` is shared across concurrent `asyncio` tasks).
3. **Packaging and multi-repo isolation are fragile on macOS** (editable install `.pth` hidden-flag bug on Python 3.13; CWD-relative `sqlite:///./agentos.db` has already produced a split-brain root `agentos.db` [14 tables, unmigrated] vs `backend/agentos.db` [31 tables, `a7b5c2d4e608`]; active `backend/.venv` is corrupted; wheel excludes `alembic*`; offline `--sql` migrations fail across 5 revisions; broken `vm_stat` probe reports false critical memory pressure on 8 GB Macs).
4. **Tests provide false confidence** (`139` mocks across `135` tests; `inspect.getsource()` string test instead of runtime execution; a test named `..._and_single_cancel` that never cancels a task; `memory_probe=lambda: 2048.0` masking `C-03`; zero tests for `MERGE_FAILED`, concurrent DB sessions, or `vm_stat` parsing).

**Verdict: NOT READY FOR LOCAL PRODUCTION.** AgentOS should remain classified as a **working prototype / Phase 4.5 workflow demonstration** until at minimum the **P0** and **P1** consolidated items below pass objective verification gates.

---

## 3. Verification of the 11 Mandatory Phase 4.5 Follow-Up Checks

> *Editorial errata (Phase 6 review):* Replaced the earlier mixed list with the exact 11 Phase 4.5 follow-up checks, explicitly distinguishing source-code inspection from live end-to-end verification. Additional production defects surfaced during the five-role audit are listed separately under **Additional Production Audit Discoveries**.

| # | Phase 4.5 Follow-Up Check | Source-Code Finding | Evidence Available | Classification | Live E2E Test Performed? | Mapped Findings |
|---:|---|---|---|---|---|---|
| 1 | `.agentos/` target-repository pollution and dirty merge | `MarkdownMemoryStore` and `ProjectGraphStore` write unignored `.agentos/` directly into target repos without `.gitignore` management, tripping merge pre-flight dirty-tree checks. | Source inspection across 4 roles + Phase 4.5 dirty-tree merge failure evidence. | **CONFIRMED** | **Yes** (observed in Phase 4.5 workflow) | `A-04`, `C-06`, `D-02`, `E-07` |
| 2 | `__pycache__` inclusion in task commits | `WorkspaceService.checkpoint_successful_changes()` runs blind `git add -A`, staging `__pycache__/*.pyc` (and potential secrets / `.agentos/`). | Source inspection across 3 roles + Phase 4.5 checkpoint diff evidence. | **CONFIRMED** | **Yes** (observed in Phase 4.5 checkpoint) | `B-08`, `C-06`, `E-08` |
| 3 | Worker ID stability after restart | `rehydrate_from_db()` mints new worker IDs on restart instead of preserving persisted IDs (breaking correlation with logs and audits). | Source inspection across 3 roles + Phase 4.5 restart ID mutation (`W-c27acbe1` → `W-53d2336a`). | **CONFIRMED** | **Yes** (observed in Phase 4.5 restart) | `A-05`, `C-15`, `D-06` |
| 4 | Ollama provider classification after restart | `_ensure_provider()` omits `capabilities_json={"category": "inference"}`, causing Ollama to be misclassified as a coding agent after restart/rehydration. | Source inspection (`A-05`, `D-07`) + Phase 4.5 banner observation. | **CONFIRMED** | **Yes** (observed in Phase 4.5 restart) | `A-05`, `D-07` |
| 5 | Workforce banner accuracy | Banner counts all registered workers as `active`, shows `Agent.capability_profile` str/dict mismatch, leaks cross-project `Project.first()`, and hardcodes `8 GB class`. | Source inspection across 4 roles + Phase 4.5 banner output. | **CONFIRMED** | **Yes** (observed in Phase 4.5 launch) | `A-05`, `C-15`, `D-07`, `E-12` |
| 6 | Codex usage persistence | `shell.py:388,395` checks `isinstance(res.usage, dict)` against Pydantic `ProviderUsage` (always `{}`); `task_dispatch_service.py:486-494` never writes `turn.usage_json`; `codex/adapter.py:228-242` uses `str(usage_value)` and marks `OBSERVED` even when `None`. | Source inspection across 2 roles + Phase 4.5 persisted `usage_json == {}` observation. | **CONFIRMED** | **Yes** (observed in Phase 4.5 run) | `A-01`, `C-09` |
| 7 | Interactive TTY behavior | Raw `input()` with no `prompt_toolkit`/readline/history/tab-completion/resize handling, missing `is_terminal` guard in `agentos connect`, and multiline `EOFError` drop. | Source inspection (`D-08`, `E-14`, `D-18`). No real interactive PTY test executed. | **PARTIALLY CONFIRMED** | **No** (live PTY acceptance test unverified) | `D-08`, `E-14`, `D-18` |
| 8 | 8 GB Mac resource-pressure detection | `default_free_memory_mb()` counts only `Pages free:` (ignoring inactive/reclaimable memory), hardcodes 16 KB pages, blocks the event loop, and triggers false critical pressure causing `run_dag()` to exit silently. | Source inspection across 3 roles + live read-only `vm_stat` observations (`~64–187 MB` free vs `~1.16–1.34 GB` inactive). | **CONFIRMED** | **No** (no full concurrent workload benchmark performed) | `A-08`, `C-03`, `E-03` |
| 9 | Permission-mode enforcement | `/permission` mode is ignored on real runs: Codex hardcodes `workspace_write`; Copilot omits `allowed_write_root` in `shell.py` so `--deny-tool=shell` is skipped; `shell.py` bypasses `PermissionGuard.check()` and `approval_resolver`; `PermissionGuard.set_mode()` only rejects `actor == "worker"`; mode resets on restart. | Source inspection (`A-10`, `B-02`, `B-20`, `D-01`, `D-12`). | **CONFIRMED** | **No** (live negative `READ_ONLY`/`PLAN` write-block test not run in Phase 5) | `A-10`, `B-02`, `B-20`, `D-01`, `D-12` |
| 10 | `/resume <session-id>` behavior | `shell.py:630-645` calls `SessionService.continue_session(arg)` synchronously without `asyncio.run`, omits required `backend` and `cwd` kwargs, and subscripts the returned Pydantic model as a dict (`cont['continuation_mode']`, `cont['session_id']`). | Source inspection (`A-02`) showing deterministic runtime failure on invocation. | **CONFIRMED** | **No** (live `/resume` invocation not executed during read-only audit) | `A-02` |
| 11 | Mock-provider fallback behavior in `agentos run` | First-run onboarding disconnects from `agentos run`, which silently falls back to mock execution without prominent `[MOCK]` labeling or setup guidance. | Source inspection (`D-09`). | **CONFIRMED** | **No** (live `agentos run` fallback test not executed during read-only audit) | `D-09` |

### Additional Production Audit Discoveries

These significant production-readiness defects were discovered during the five-role audit beyond the original 11 Phase 4.5 follow-up checks:

- **Editable install broken on macOS Python 3.13 (`UF_HIDDEN` `.pth`) & corrupted `backend/.venv`:** Runtime hints still recommend `pip install -e '.[inference]'`; `backend/.venv` exhibits `--no-deps` drift (`pytest 9.2.0` vs `<9`, `pip check` failures) and iCloud-synced `~/Desktop` `* 2*` artifacts (`E-01`, `E-04`, `C-10`).
- **CWD-relative database split-brain:** `sqlite:///./agentos.db` has already created two divergent DBs — root `agentos.db` (`14` tables, no `alembic_version`) vs `backend/agentos.db` (`31` tables, `a7b5c2d4e608`) (`E-02`).
- **Offline Alembic `--sql` failures & missing wheel migrations:** Offline `--sql` fails across 5 revisions (`sa.inspect(op.get_bind())`); built wheels exclude `alembic*`; `cli.py:db()` calls `create_all()` bypassing Alembic (`C-01`, `C-10`, `D-16`, `E-05`).
- **`MERGE_FAILED` pre-flight trap, missing retry & stuck `VERIFYING`:** Pre-flight failures trap proposals in `MERGE_FAILED` without a retry path; merged tasks stay `VERIFYING`; zero worktree cleanup/pruning (`C-04`, `C-05`).
- **Ollama tiny-model validation, tool-calling & routing gaps:** `WorkerOutputValidator` uses weak substring/length heuristics and misses `"security_implementation"`; hosted adapters forward `tools` when `tool_calling` is `None`; `len // 4` context budgeting; `size_bytes` quality proxy; dropped `escalate_to_coding_agent` (`A-03`, `A-09`, `A-13`, `A-17`, `A-18`).
- **Execution-safety, MCP & redaction findings:** Untrusted verification command RCE (`B-01`), unauthenticated fail-open MCP (`B-03`), ACP cross-provider credential leakage (`B-04`), arbitrary file read/write via MCP/memory (`B-05`, `B-06`), fail-open `FileOwnership` (`B-07`), SSRF/prompt-injection gaps (`B-09`, `B-11`), shared `SecretRedactor` gaps (`B-10`), and mutable `AuditLog` storing `routing_mode_changed` (`B-18`).
- **Concurrent async SQLAlchemy session & test-suite gaps:** Single `Session` shared across concurrent `asyncio` tasks (`C-02`); `139` mocks across `135` tests, source-string assertions, and a cancel test that never cancels (`C-19`).

---

## 4. Consolidated Findings by Severity

### Raw Severity Distribution Across All 5 Roles
- **BLOCKER:** `0`
- **CRITICAL:** `11` (A:1, B:3, C:3, D:2, E:2)
- **HIGH:** `41` (A:9, B:8, C:10, D:8, E:6)
- **MEDIUM:** `35` (A:9, B:7, C:6, D:7, E:6)
- **LOW:** `8` (A:2, B:2, C:0, D:3, E:1)
- **Total Raw Findings:** **95**

### Consolidated Themes (`CON-01` – `CON-26`)

> Consolidated severity takes the **highest severity** assigned by any contributing role (disagreements are documented explicitly in §6).

#### CRITICAL Consolidated Findings (9 themes, covering 11 raw CRITICALs)

| ID | Theme | Consolidated Severity | Contributing Raw Findings | Core Impact |
|---|---|---|---|---|
| **CON-01** | Arbitrary Host Command Execution via Untrusted Verification Config | **CRITICAL** | `B-01` | Untrusted `.agentos.json` / `pyproject.toml` verification commands execute on the host inheriting full `os.environ`. |
| **CON-02** | Unenforced Permission Modes & Missing Agent Sandboxing / Governance Bypass | **CRITICAL** | `B-02`, `D-01`, `A-10`, `C-18`, `D-12`, `B-20` (partial) | `READ_ONLY`/`PLAN` modes still run `workspace_write` in Codex; Copilot skips `--deny-tool=shell`; `shell.py` bypasses `PermissionGuard.check()`, `transition_task()`, and `approval_resolver`; modes reset on restart. |
| **CON-03** | Unauthenticated, Fail-Open MCP Server & Cross-Project Exposure | **CRITICAL** | `B-03`, `B-20` (partial) | Missing caller authentication, fail-open optional `caller_session_id`, cross-project DB access, and unbounded `stdio` line reads. |
| **CON-04** | Broken `/resume <session-id>` Runtime Path | **CRITICAL** | `A-02` | Crashes deterministically at runtime (sync call to async method, missing `backend`/`cwd` kwargs, dict-subscripting Pydantic model). |
| **CON-05** | `.agentos/` Target-Repo Pollution & Dirty-Tree Merge Trap | **CRITICAL** | `D-02`, `A-04`, `C-06` (partial), `E-07` | Writing unignored `.agentos/` into target repos breaks `apply_merge()` pre-flight checks on AgentOS's own artifacts. |
| **CON-06** | Offline Alembic `--sql` Failures & Missing Migrations in Wheel | **CRITICAL** | `C-01`, `C-10`, `E-05`, `D-16` | Offline `--sql` fails across 5 revisions (`sa.inspect(op.get_bind())`); wheels exclude `alembic*`; runtime `create_all()` bypasses Alembic. |
| **CON-07** | Shared SQLAlchemy `Session` Across Concurrent `asyncio` Tasks | **CRITICAL** | `C-02` | `DAGScheduler` and `ParallelWorkforceRunner` share one session across concurrent coroutines, risking state corruption and `InvalidRequestError`. |
| **CON-08** | Broken macOS `vm_stat` Memory Probes & Silent Backpressure Abort | **CRITICAL** | `C-03`, `A-08`, `E-03` | Probes count only `Pages free:` (ignoring inactive/reclaimable memory), hardcode 16 KB pages, block the event loop, trigger false critical pressure on 8 GB Macs, and cause `run_dag()` to exit silently. |
| **CON-09** | Broken macOS Python 3.13 Editable Install & CWD-Relative DB Split-Brain | **CRITICAL** | `E-01`, `E-02`, `E-04`, `E-12` | `UF_HIDDEN` `.pth` breaks editable installs while hints still recommend `pip install -e`; CWD-relative `sqlite:///./agentos.db` already split DBs (root `14` tables vs `backend/` `31` tables); `backend/.venv` corrupted by `--no-deps`/iCloud artifacts; `Project.first()` leaks across repos. |

#### HIGH Consolidated Findings (11 themes)

| ID | Theme | Consolidated Severity | Contributing Raw Findings | Core Impact |
|---|---|---|---|---|
| **CON-10** | Cross-Provider Token Leakage, Arbitrary File Read/Write, & Redaction Gaps | **HIGH** | `B-04`, `B-05`, `B-06`, `B-10`, `B-20` (partial) | ACP subprocess inherits cross-provider tokens (`COPILOT_*`, `GH_TOKEN`, `GITHUB_TOKEN`); MCP `get_memory`/search/context can read `.env`/secrets; `MemoryCoordinator` / `propose_memory_update` can overwrite/append arbitrary repo files; unshared/incomplete `SecretRedactor`. |
| **CON-11** | Fail-Open File Ownership & Blind `git add -A` Checkpointing | **HIGH** | `B-07`, `B-08`, `C-06` (partial), `E-08` | `is_write_authorized()` returns `True` on zero/expired claims; `fnmatch` `*` crosses `/`; `git add -A` commits `.pyc`, `.agentos/`, and secrets. |
| **CON-12** | SSRF TOCTOU/CGNAT Gaps & Advisory-Only Prompt Injection Defenses | **HIGH** | `B-09`, `B-11` | DNS rebinding TOCTOU, unblocked `100.64.0.0/10`, fail-open zone-ID parsing; hidden HTML extracted and flagged prompt-injection text still reaches synthesis. |
| **CON-13** | Dropped Codex / Senior Agent Token Usage (`usage_json == {}`) | **HIGH** | `A-01`, `C-09` | Usage metrics silently discarded in TUI (`isinstance(..., dict)` bug) and `TaskDispatchService`; `codex/adapter.py` misreports `OBSERVED` even when `None`. |
| **CON-14** | `MERGE_FAILED` Trap, No Retry, Stuck `VERIFYING`, & Leaked Worktrees | **HIGH** | `C-04`, `C-05` | Pre-flight failures trap proposals in `MERGE_FAILED` with no retry; merged tasks stay `VERIFYING`; zero `git worktree remove`/`prune` leaks `/tmp/.agentos-worktrees/`. |
| **CON-15** | Worker Identity Loss, Provider Misclassification & Dishonest Banner | **HIGH** | `A-05`, `C-15`, `D-06`, `D-07` | Restart mints new worker IDs; Ollama misclassified as coding agent; `Agent.capability_profile` str/dict mismatch; banner counts all workers as `active` and shows inaccurate metadata. |
| **CON-16** | Stateful Session Loss, DAG/Outbox Concurrency & Verification Reliability | **HIGH** | `A-06`, `C-07`, `C-08`, `C-11`, `C-12` | `ProviderManager.get()` loses live session handles; `MemoryCoordinator` premature commit & silent outbox drop when `graph_store=None`; `DAGScheduler` `asyncio.run()`/`BaseException` hazards; `VerificationRunner` `shlex.split`/silent invalid config/`skip_execution` fake pass; zero automated SQLite backup/restore. |
| **CON-17** | Weak Output Validation, Misrouting Keywords & Unverified Tool Forwarding | **HIGH** | `A-03`, `A-07`, `A-09`, `D-13` | Substring/length heuristics miss semantic criteria and `"security_implementation"`; unanchored keywords (`prefix`→`fix`, `author`→`auth`, `Security fix`→bug workflow) bypass security review; hosted adapters forward `tools` when `tool_calling` is `None`. |
| **CON-18** | Interactive Terminal UX Gaps, Progress Blindness & Silent Mock Run | **HIGH** | `D-03`, `D-04`, `D-05`, `D-08`, `D-09`, `D-10` | No spinner/streaming during long runs; `/apply` missing from `/help` + flag-order bug + 5 empty-arg `Unknown command` bugs; 36 flat slash commands & truncated IDs; raw `input()` with no readline/history/completion/PTY test; silent mock execution in `agentos run`; `Ctrl+C`/traceback/`/exit` issues. |
| **CON-19** | Missing Structured Logging, File Logging & Working `logs --follow` | **HIGH** | `E-06` | Zero structured/file logging or crash diagnostics; `agentos logs --follow` is a stub. |
| **CON-20** | Test Coverage Gaps, Weak Assertions & Environment Divergence | **HIGH** | `C-19` | `139` mocks across `135` tests; source-string assertions instead of execution; cancel test never cancels; masked `vm_stat`, `--sql`, and `MERGE_FAILED` paths; test DB fixture diverges from prod PRAGMAs. |

#### MEDIUM & LOW Consolidated Findings (6 themes)

| ID | Theme | Consolidated Severity | Contributing Raw Findings | Core Impact |
|---|---|---|---|---|
| **CON-21** | Capability/Adapter Integrity, Context Budgeting & Escalation Gaps | **MEDIUM** | `A-11`, `A-12`, `A-13`, `A-16`, `A-17`, `A-18`, `A-19` | Contradictory/inflated capability flags; `CodexSDKProvider` event truncation/`get_events()` stub; crude `len//4` context budget; pool holds semaphores during backoff; `size_bytes` quality proxy; dropped `escalate_to_coding_agent`; bypassed `MAXIMUM` opt-in guard. |
| **CON-22** | Graph Indexing, Memory History & Lock/Message Race Conditions | **MEDIUM** | `A-14`, `A-15`, `C-13`, `C-14`, `C-16`, `C-17` | LadybugDB stale/ghost nodes & stem collisions; silent outbox drop & split transactions; `WorkspaceLockManager` commits caller txn & `reclaim_stale()` TOCTOU; `MessageService.deliver()` race; `AdaptiveResourceManager` missing lock & double-release; 1-second backup overwrite. |
| **CON-23** | Security Hardening & Data Protection (Local Files, AuditLog, HTTP, Approvals) | **MEDIUM** | `B-12`, `B-13`, `B-14`, `B-15`, `B-16`, `B-17`, `B-18` | `ChainerBackend` verification bug; `skip_execution` fake `all_passed: True`; `--allow-protected` missing `Approval` re-check; non-streaming `PageRetriever.fetch()` OOM DoS; URL credentials & Cloudflare `account_id` path interpolation; `0644` world-readable DBs/backups; mutable `AuditLog` storing `routing_mode_changed`. |
| **CON-24** | Packaging Metadata, Discovery Timeouts & Ollama Client Timeout Cache | **MEDIUM** | `E-09`, `E-10`, `E-11`, `E-14` | Duplicate/dead `pyproject.toml` extras; leaked timed-out discovery subprocesses & missing Homebrew `codex` lookup; `OllamaInferenceProvider._get_client()` caches 5s health-check timeout onto real calls; missing `is_terminal` guard in `agentos connect`. |
| **CON-25** | CLI Workflow Dead-Ends, Diff Viewer Safety & Documentation Drift | **MEDIUM** | `D-11`, `D-14`, `D-15`, `D-17`, `E-13` | Unescaped `/diff` Rich markup; `/workflow <spec>` has no save/approve path; stale docs/`python -m app`/`"deferred Phase 3"` labels; overlapping `providers` & `agentos`/`setup` entry points; README/Makefile drift. |
| **CON-26** | Low-Severity Hygiene, Supply Chain, Accessibility & Minor UX | **LOW** | `A-20`, `A-21`, `B-19`, `D-18`, `D-19`, `D-20`, `E-15` | Workflow instantiation lacks idempotency/parent task; `discover_providers()` runs live Copilot `/user` prompt & misses Codex version; no hash-verified lockfile; multiline `EOFError` drop; wide Rich tables at 80 cols; `NO_COLOR`/legend accessibility; stray untracked repo artifacts (`Desktop/`, root `agentos.db*`, `.venv-clean`, `.venv-wheel`, `backend/build/`). |

---

## 5. Complete 95-Row Finding Traceability Matrix

All **95 unique raw findings** from Roles A, B, C, D, and E are mapped below with original role IDs and original severities preserved unchanged.

> *Multi-theme mappings (intentional, not duplicates):*
> - `B-20` (compound low-severity defensive gaps) maps to `CON-02` (`PermissionGuard.set_mode` actor trust), `CON-03` (unbounded MCP `stdio` line reads), and `CON-10` (`list_directory` incomplete secret exclusions).
> - `C-06` (compound checkpointing finding) maps to `CON-05` (`.agentos/` dirty-tree check mismatch) and `CON-11` (`git add -A` staging `__pycache__/*.pyc` and `.agentos/`).

| Raw ID | Role | Raw Severity | Title (Short / Verbatim) | Consolidated ID |
|---|---|---|---|---|
| `A-01` | A | HIGH | Codex & Senior Agent Token Usage Silently Dropped (`usage_json == {}`) | `CON-13` |
| `A-02` | A | CRITICAL | `/resume` Session Continuation Path Is Broken at Runtime | `CON-04` |
| `A-03` | A | HIGH | `WorkerOutputValidator` Uses Weak Substring/Length Heuristics With No Semantic or Criteria Verification | `CON-17` |
| `A-04` | A | HIGH | Workspace Pollution: `.agentos/` Written Directly Into Target Repos Without `.gitignore` Management | `CON-05` |
| `A-05` | A | HIGH | Restart Recovery Identity Loss & Provider Category Misclassification | `CON-15` |
| `A-06` | A | HIGH | `ProviderManager.get()` Returns Stateless New Instances, Losing Live Session Handles | `CON-16` |
| `A-07` | A | HIGH | `WorkflowEngine` Keyword Heuristics Misroute Objectives & Bypass Security Workflows | `CON-17` |
| `A-08` | A | HIGH | `ParallelWorkforceRunner.run_dag()` Silently Drops Backpressured Tasks & Lacks Resource Cleanup | `CON-08` |
| `A-09` | A | HIGH | Hosted Inference Adapters Unconditionally Forward `tools` When `tool_calling` Is Unverified | `CON-17` |
| `A-10` | A | HIGH | `AgentOSTerminal._run_real_coding_turn()` Bypasses State Machine & Permission Resolver | `CON-02` |
| `A-11` | A | MEDIUM | Contradictory & Inflated Provider Capability Declarations | `CON-21` |
| `A-12` | A | MEDIUM | `CodexSDKProvider` Incomplete Adapter Surface & Event Truncation | `CON-21` |
| `A-13` | A | MEDIUM | Context Budgeting Enforced Only on `supplied_context` With Crude `len // 4` Token Estimate | `CON-21` |
| `A-14` | A | MEDIUM | LadybugDB Indexer Stem Collisions, Ghost Nodes & Global Entity Leakage | `CON-22` |
| `A-15` | A | MEDIUM | Memory Outbox Silently Drops Graph Updates & Splits Transaction Boundary | `CON-22` |
| `A-16` | A | MEDIUM | `InferenceWorkerPool` Holds Semaphores During Backoff & Ignores Non-429 Auth/Quota Failures | `CON-21` |
| `A-17` | A | MEDIUM | `InferenceRouter` Uses Quantized File Bytes as Quality/Tier Proxy & Lacks Unverified-Capability Probe Flow | `CON-21` |
| `A-18` | A | MEDIUM | `DelegationService` Silently Drops `escalate_to_coding_agent` Signal on Routing Failure | `CON-21` |
| `A-19` | A | MEDIUM | `MAXIMUM` Reasoning Profile Explicit Opt-In Guard Bypassed in Facade & TUI | `CON-21` |
| `A-20` | A | LOW | `WorkflowEngine.instantiate_workflow()` Lacks Idempotency & Parent Task Linkage | `CON-26` |
| `A-21` | A | LOW | `discover_providers()` Runs Live CLI Prompt for Copilot & Returns `version=None` for Codex | `CON-26` |
| `B-01` | B | CRITICAL | Arbitrary Host Command Execution via Untrusted Verification Config | `CON-01` |
| `B-02` | B | CRITICAL | Unenforced `permission_mode` and Missing Shell/Write Sandboxing in Senior Coding Agent Adapters | `CON-02` |
| `B-03` | B | CRITICAL | MCP Server Lacks Caller Authentication, Fails Open on Optional `caller_session_id`, and Allows Cross-Project Access | `CON-03` |
| `B-04` | B | HIGH | Cross-Provider Credential Leakage via Shared ACP Subprocess Environment | `CON-10` |
| `B-05` | B | HIGH | Arbitrary File Read and Secret Exposure via MCP `get_memory`, `search_project_files`, and `ContextManager` | `CON-10` |
| `B-06` | B | HIGH | Arbitrary File Overwrite/Append Inside Project Root via `MemoryCoordinator` / MCP `propose_memory_update` | `CON-10` |
| `B-07` | B | HIGH | Fail-Open File Ownership Checks and Over-Permissive Glob Matching | `CON-11` |
| `B-08` | B | HIGH | Blind `git add -A` in `WorkspaceService` Commits Secrets and Build Artifacts | `CON-11` |
| `B-09` | B | HIGH | SSRF via DNS Rebinding (TOCTOU), Unblocked CGNAT `100.64.0.0/10`, and Fail-Open Zone-ID Parsing | `CON-12` |
| `B-10` | B | HIGH | Secret Redaction Gaps, Unshared Redactor Instances, and Unredacted Error Paths | `CON-10` |
| `B-11` | B | HIGH | Prompt Injection Defenses Are Advisory-Only Across Research, Tools, and Agent Context | `CON-12` |
| `B-12` | B | MEDIUM | `ChainerBackend` Verification Bug & Weak Keychain/Env Fallback Semantics | `CON-23` |
| `B-13` | B | MEDIUM | `skip_execution=True` / MCP `run_verification=False` Produces Fake `all_passed: True` | `CON-23` |
| `B-14` | B | MEDIUM | Protected Branch Approval Flag (`--allow-protected`) & Missing `Approval` Row Re-Verification | `CON-23` |
| `B-15` | B | MEDIUM | Non-Streaming HTTP Body Read in `PageRetriever.fetch()` (Memory / OOM DoS) | `CON-23` |
| `B-16` | B | MEDIUM | URL Credentials Allowed & Unvalidated `account_id` Path Interpolation in Cloudflare Adapter | `CON-23` |
| `B-17` | B | MEDIUM | World-Readable Local SQLite Databases, Backups, and Memory History Files (`0o644`) | `CON-23` |
| `B-18` | B | MEDIUM | Mutable, Non-Tamper-Evident `AuditLog` and Missing Input Redaction/Size Caps | `CON-23` |
| `B-19` | B | LOW | Dependency & Supply-Chain Risks (No Lockfile, Loose Ranges, Unverified Optional Installs, Constraint Drift) | `CON-26` |
| `B-20` | B | LOW | Minor Defensive Gaps: Unbounded MCP `stdio` Read, `list_directory` Incomplete Exclusions, `rmtree` Guard, `PermissionGuard.set_mode` Trust | `CON-02`, `CON-03`, `CON-10` |
| `C-01` | C | CRITICAL | Offline Alembic `--sql` migrations fail across 5 revisions | `CON-06` |
| `C-02` | C | CRITICAL | Single SQLAlchemy `Session` shared across concurrent `asyncio` tasks | `CON-07` |
| `C-03` | C | CRITICAL | `default_free_memory_mb()` mismeasures macOS memory, hardcodes 16 KB pages, and blocks the event loop | `CON-08` |
| `C-04` | C | HIGH | `MERGE_FAILED` triggered by pre-flight checks, no direct retry path, and merged tasks stay `VERIFYING` | `CON-14` |
| `C-05` | C | HIGH | Zero worktree cleanup/pruning logic; leaks `/tmp/.agentos-worktrees/` and breaks branch recreation | `CON-14` |
| `C-06` | C | HIGH | `git add -A` stages `__pycache__/*.pyc` and `.agentos/`; dirty-tree check mismatch | `CON-05`, `CON-11` |
| `C-07` | C | HIGH | `MemoryCoordinator` premature commit, missing outbox idempotency/locking, and silent event drop | `CON-16` |
| `C-08` | C | HIGH | `DAGScheduler` cancellation/event-loop hazards and `BaseException` swallowing | `CON-16` |
| `C-09` | C | HIGH | Codex `usage_json` silently discarded as `{}` in TUI and never persisted in `TaskDispatchService` | `CON-13` |
| `C-10` | C | HIGH | Install/upgrade regression risks: migrations excluded from wheel, `create_all()` at runtime, `pytest 9.2.0` vs `<9` pin | `CON-06` |
| `C-11` | C | HIGH | `VerificationRunner` reliability gaps (`shlex.split`, silent invalid config, `skip_execution`, bytecode) | `CON-16` |
| `C-12` | C | HIGH | No automated SQLite backup/restore tooling | `CON-16` |
| `C-13` | C | MEDIUM | `WorkspaceLockManager` silently commits caller transactions and has `reclaim_stale()` TOCTOU | `CON-22` |
| `C-14` | C | MEDIUM | `MessageService.deliver()` lacks claim locking and can strand messages in `delivered` | `CON-22` |
| `C-15` | C | MEDIUM | `rehydrate_from_db()` worker ID mismatch & banner misreporting | `CON-15` |
| `C-16` | C | MEDIUM | `AdaptiveResourceManager` concurrency gaps & silent backpressure exit in `ParallelWorkforceRunner` | `CON-22` |
| `C-17` | C | MEDIUM | `ProjectIndexer` stale-node retention, stem collisions, and 1-second backup overwrite | `CON-22` |
| `C-18` | C | MEDIUM | TUI prints wrong checkpoint key (`changed_files`) and bypasses `transition_task()` | `CON-02` |
| `C-19` | C | HIGH | Significant test-suite coverage gaps, weak assertions, and mock/env divergence | `CON-20` |
| `D-01` | D | CRITICAL | `/permission` mode is ignored by Codex real coding runs (`READ_ONLY` / `PLAN` still run `workspace_write`) | `CON-02` |
| `D-02` | D | CRITICAL | AgentOS self-dirties target git repo with `.agentos/`, causing `/apply` dirty-tree trap & premature `MERGE_FAILED` | `CON-05` |
| `D-03` | D | HIGH | No progress indicator, elapsed timer, or streaming output during long-running real provider turns | `CON-18` |
| `D-04` | D | HIGH | `/apply` missing from `SLASH_COMMANDS` (`/help`), docs, and fails on `--allow-protected` flag ordering; 5 commands silently report `Unknown command` when args omitted | `CON-18` |
| `D-05` | D | HIGH | High cognitive load across 36 flat slash commands + inconsistent ID domains + truncated IDs incompatible with lookup | `CON-18` |
| `D-06` | D | HIGH | Rehydrated worker IDs mutate across restarts & break references to previous logs/audits | `CON-15` |
| `D-07` | D | HIGH | Banner & status output misrepresent active workforce, session state, provider categories, and memory | `CON-15` |
| `D-08` | D | HIGH | Interactive terminal lacks line editing, history, tab-completion, resize handling, and TTY-aware prompting | `CON-18` |
| `D-09` | D | HIGH | First-run onboarding disconnect & silent mock execution in `agentos run` | `CON-18` |
| `D-10` | D | HIGH | `Ctrl+C` during real coding turns, raw tracebacks in CLI, and misleading `/exit` persistence claim | `CON-18` |
| `D-11` | D | MEDIUM | `/diff` viewer lacks syntax highlighting, diff stats, header context, pager, and safe markup escaping | `CON-25` |
| `D-12` | D | MEDIUM | In-memory `permission_mode` and `reasoning_profile` silently reset on restart (unlike `routing_mode`) | `CON-02` |
| `D-13` | D | MEDIUM | Workflow keyword routing substring false positives & `default_branch="main"` mismatch | `CON-17` |
| `D-14` | D | MEDIUM | `/workflow <spec>` proposes a custom workflow with no way to approve or save it from the shell | `CON-25` |
| `D-15` | D | MEDIUM | Stale/contradictory CLI docs, wrong `/graph` command hint, and stale `"deferred Phase 3"` labels | `CON-25` |
| `D-16` | D | MEDIUM | `cli.py:db()` bypasses Alembic migrations with `Base.metadata.create_all()` | `CON-06` |
| `D-17` | D | MEDIUM | `agentos` vs `agentos setup` & duplicate `providers` commands create unclear onboarding entry points | `CON-25` |
| `D-18` | D | LOW | Multiline input mode (`"""` / `\`) has no escape hint and silently drops buffered lines on `EOFError` | `CON-26` |
| `D-19` | D | LOW | Provider table column widths & wide Rich tables lack responsive/compact formatting | `CON-26` |
| `D-20` | D | LOW | Accessibility: color-only status cues in `_status_badge` / ANSI output lack `NO_COLOR` / non-color legend verification | `CON-26` |
| `E-01` | E | CRITICAL | Editable install broken on macOS Python 3.13 (`UF_HIDDEN` `.pth`), yet runtime error hints still tell users to run `pip install -e` | `CON-09` |
| `E-02` | E | CRITICAL | CWD-relative SQLite DB path and `.env` discovery cause silent multi-repo split-brain and bypass Alembic | `CON-09` |
| `E-03` | E | HIGH | Broken macOS `vm_stat` memory probes trigger false-positive critical memory pressure on 8 GB Apple Silicon Macs | `CON-08` |
| `E-04` | E | HIGH | Active `backend/.venv` is corrupted by `--no-deps` installs and iCloud Drive (`~/Desktop`) sync artifacts | `CON-09` |
| `E-05` | E | HIGH | Wheel excludes Alembic migrations; no packaged upgrade, rollback, backup, or restore workflow | `CON-06` |
| `E-06` | E | HIGH | Zero structured logging, file logging, or crash diagnostics; `agentos logs --follow` is a stub | `CON-19` |
| `E-07` | E | HIGH | `MarkdownMemoryStore` and `ProjectGraphStore` pollute target repos with unignored `.agentos/`, blocking merges | `CON-05` |
| `E-08` | E | HIGH | `WorkspaceService` checkpoints run `git add -A`, staging `__pycache__/*.pyc` in un-ignored repos | `CON-11` |
| `E-09` | E | MEDIUM | Packaging dependency boundary and metadata defects in `backend/pyproject.toml` | `CON-24` |
| `E-10` | E | MEDIUM | Local provider discovery leaks timed-out subprocesses and lacks Codex timeout / executable lookup parity | `CON-24` |
| `E-11` | E | MEDIUM | `OllamaInferenceProvider._get_client()` caches the 5s health-check timeout onto subsequent requests | `CON-24` |
| `E-12` | E | MEDIUM | Cross-project isolation leak when querying `Project.first()` across multiple repos | `CON-09` |
| `E-13` | E | MEDIUM | Substantial documentation and launcher drift (`README.md`, `Makefile`, `docs/cli/`, `cli.py`) | `CON-25` |
| `E-14` | E | MEDIUM | Interactive TTY fragility and missing `is_terminal` guard in `agentos connect` | `CON-24` |
| `E-15` | E | LOW | Stray/untracked repository artifacts and `.gitignore` coverage gaps | `CON-26` |

---

## 6. Cross-Role Overlaps, Severity Disagreements & Architectural Dependencies

### Highest-Signal Multi-Role Convergence (Independently Confirmed by 3–4 Roles)
- **`.agentos/` dirty-tree merge trap:** `A-04`, `C-06`, `D-02`, `E-07` (**4 roles**).
- **Direct `/permission` enforcement defect:** `A-10`, `B-02`, `D-01`, `D-12` (**3 roles**). *(Related execution-governance / state-machine defect `C-18` — wrong `checkpoint.get('changed_files')` key and `transition_task()` bypass — is tracked separately below rather than conflated with `/permission` enforcement.)*
- **Related execution-governance / state-machine bypass (`transition_task()` & checkpoint key):** `A-10`, `C-18` (**2 roles**).
- **Broken macOS `vm_stat` memory probe on 8 GB Macs:** `A-08`, `C-03`, `E-03` (**3 roles**).
- **Blind `git add -A` checkpointing:** `B-08`, `C-06`, `E-08` (**3 roles**).
- **Rehydrated worker ID mismatch & banner distortion:** `A-05`, `C-15`, `D-06`, `D-07` (**3 roles**).
- **Missing Alembic migrations in wheel / runtime `create_all()`:** `C-10`, `D-16`, `E-05` (**3 roles**).
- **Dropped Codex `usage_json`:** `A-01`, `C-09` (**2 roles**).

### Preserved Severity Disagreements (Not Flattened Away)
1. **Unenforced `permission_mode`:** `B-02` (**CRITICAL**) and `D-01` (**CRITICAL**) vs `A-10` (**HIGH**). *Resolution:* Consolidated as **CRITICAL** because violating user-selected `READ_ONLY`/`PLAN` boundaries is a core trust and security breach. *(Note: `C-18` [**MEDIUM**] is a related checkpoint-key and `transition_task()` state-machine defect, not direct evidence of `/permission` mode enforcement, and `D-12` [**MEDIUM**] covers restart reset of in-memory mode.)*
2. **`.agentos/` target-repo pollution:** `D-02` (**CRITICAL**) vs `A-04` (**HIGH**), `C-06` (**HIGH**), and `E-07` (**HIGH**). *Resolution:* Consolidated as **CRITICAL** because it breaks AgentOS's own primary `/apply` workflow out of the box.
3. **Broken macOS `vm_stat` probe:** `C-03` (**CRITICAL**) vs `A-08` (**HIGH**) and `E-03` (**HIGH**). *Resolution:* Consolidated as **CRITICAL** because it blocks execution on the sole target hardware class (8 GB Apple Silicon).
4. **CWD-relative DB split-brain & editable install:** Rated **CRITICAL** by Role E (`E-01`, `E-02`), while Role C rated missing wheel migrations **HIGH** (`C-10`) and Role D rated `create_all()` bypass **MEDIUM** (`D-16`). *Resolution:* Consolidated as **CRITICAL** because split-brain data loss has already occurred locally (`agentos.db` vs `backend/agentos.db`).
5. **`skip_execution=True` fake `all_passed: True`:** `C-11` (**HIGH**, reliability) vs `B-13` (**MEDIUM**, security). Both angles preserved.

### Key Architectural Dependencies
- **Data-path & packaging foundation first:** Fixing `E-02` (canonical DB/config path) and `C-01`/`E-05` (offline Alembic + packaged migrations + `C-12` backup/restore) must precede any schema migrations needed by `B-18` (append-only `AuditLog` / separating `routing_mode`), `A-05` (persistent worker IDs/categories), or `A-01`/`C-09` (usage persistence).
- **Shared safe-file & secret-redaction helper:** `B-05` (read/search exclusions), `B-06` (write allowlist), `B-08` (`git add -A` exclusions), `B-10` (shared `SecretRedactor`), and `B-20` (`list_directory`) should converge on one central policy helper rather than five diverging blocklists.
- **Git worktree & merge state machine:** Fixing `A-04`/`E-07` (`.agentos/` isolation or `.gitignore`) and `B-08`/`E-08` (selective staging) must accompany `C-04` (`MERGE_FAILED` retry & `VERIFYING`→`COMPLETED`) and `C-05` (worktree pruning).
- **Permission & state-machine boundary:** `B-02`/`D-01` (adapter sandbox enforcement) and `A-10`/`C-18` (`shell.py` going through `PermissionGuard` + `transition_task()`) should land before enabling richer TUI flows (`D-03`, `D-04`, `D-08`) or `/resume` (`A-02`).

---

## 7. Domain Risk Summaries

- **Security & Privacy Risks:** Untrusted-repo verification commands (`B-01`), unenforced `permission_mode` (`B-02`), fail-open MCP without auth (`B-03`), cross-provider env token leaks (`B-04`), arbitrary read/write via MCP/memory (`B-05`, `B-06`), fail-open ownership (`B-07`), and `git add -A` secret commits (`B-08`) make AgentOS unsafe to point at untrusted repositories or shared environments today.
- **Reliability & Data-Integrity Risks:** Shared async SQLAlchemy session (`C-02`), DB split-brain (`E-02`), broken offline migrations (`C-01`), silent outbox drops (`A-15`, `C-07`), premature `MERGE_FAILED` (`C-04`), zero worktree GC (`C-05`), and lack of automated SQLite backup/restore (`C-12`).
- **Biggest Technical Debt:** Duplicate/diverging logic across `shell.py`, `cli.py`, `orchestrator.py`, and backend services (bypassing `transition_task()`, `PermissionGuard`, `SecretRedactor`, and Alembic); weak/mocked test suite (`C-19`) giving green signals over broken runtime paths; `AuditLog` doubling as mutable policy store (`B-18`).
- **Installation & Onboarding Risks:** Broken macOS Python 3.13 editable install (`E-01`), corrupted `backend/.venv` inside iCloud-synced `~/Desktop` (`E-04`), wheel missing `alembic*` (`E-05`), silent mock execution in `agentos run` (`D-09`), and stale install hints (`E-13`).
- **AI/ML Orchestration Limits:** Unverified capability forwarding (`A-09`), byte-size quality scoring (`A-17`), unanchored keyword workflow routing (`A-07`), weak substring output validation (`A-03`), `len//4` context budgeting (`A-13`), dropped escalation signal (`A-18`), and missing Codex usage capture (`A-01`).
- **8 GB Apple Silicon Mac Constraints:** Broken `vm_stat` probe (`C-03`/`E-03`) sees ~64–187 MB "free" while ignoring ~1.16–1.34 GB reclaimable inactive pages, triggering false critical memory pressure and silent `run_dag()` exits (`A-08`). Non-streaming `PageRetriever.fetch()` (`B-15`), unbounded MCP `stdio` reads (`B-20`), and leaked discovery subprocesses (`E-10`) exacerbate OOM risk.

---

## 8. Recommended Remediation Priority Order (Priorities Only — Updated Phase 6 Reassessment)

> *Phase 6 priority reassessment (original auditor severities preserved unchanged):* Five `HIGH`-severity security findings directly endanger live coding runs on real repositories and are therefore **elevated from P1 to P0 (Execution Safety)** — `B-04` (cross-provider ACP credential leakage), `B-05` (arbitrary file read/secret exposure via MCP/context), `B-06` (arbitrary file overwrite/append via `MemoryCoordinator`/`propose_memory_update`), `B-07` (fail-open `FileOwnership`), and `B-08` (blind `git add -A` staging secrets). The shared `SecretRedactor` core (`B-10`) is elevated alongside them for safe logging/error output, while exhaustive secondary error-path redaction completes in P1. All original auditor severity labels (`HIGH`) remain unmodified in the individual role reports and traceability matrix.

1. **P0 — Execution Safety, Data-Loss & Runtime-Crash Risks:**
   - **Execution Safety:** `CON-01` (verification command RCE — `B-01`), `CON-02` (permission enforcement & sandbox — `B-02`, `D-01`, `A-10`, `D-12`, `C-18`), `CON-03` (MCP auth & `caller_session_id` — `B-03`), `CON-10` (**elevated P1→P0**: ACP credential isolation `B-04`, safe file read/write `B-05`/`B-06`, shared `SecretRedactor` core `B-10`), `CON-11` (**elevated P1→P0**: fail-closed ownership `B-07` & selective Git staging `B-08`).
   - **Data Integrity & Runtime Crashes:** `CON-04` (`/resume` crash — `A-02`), `CON-07` (per-task SQLAlchemy sessions — `C-02`), `CON-09` (canonical DB path, clean venv outside iCloud, fix editable-install hints — `E-01`, `E-02`, `E-04`, `E-12`).
2. **P1 — Core Workflow Integrity, 8 GB Mac Stability & High-Impact Quality/UX:** `CON-05` (`.agentos/` isolation), `CON-06` (offline Alembic + packaged migrations + backup/restore), `CON-08` (shared macOS `vm_stat` probe + backpressure handling), `CON-13` (usage persistence), `CON-14` (`MERGE_FAILED` retry, `VERIFYING`→`COMPLETED`, worktree GC), `CON-15` (stable worker IDs, provider categories, honest banner), `CON-16` (stateful handles, outbox idempotency, verification integrity, backup/restore), `CON-19` (structured logging & `logs --follow`).
3. **P2 — Hardening, AI/ML Quality, UX & Regression Tests:** `CON-12` (SSRF pinning + prompt-injection quarantine), `CON-17` (semantic validator, anchored routing, capability-gated tool forwarding), `CON-18` (progress spinner, `/apply` docs/flags, readline/TTY, `Ctrl+C`, `[MOCK]` banner), `CON-20` (real regression test suite replacing source-string/stubbed tests), `CON-23` (`AuditLog` append-only triggers & separating `routing_mode`, `0600`/`0700` local file perms, approval re-check, streaming fetch cap).
4. **P3 — Polish, Hygiene & Supply Chain:** `CON-21`, `CON-22`, `CON-24`, `CON-25`, `CON-26` (capability probes, graph stem collisions, package metadata, doc sync, lockfile, table responsiveness, accessibility, stray repo cleanup).

---

## 9. Explicitly Deferred Items

- **Docker / containerization** (out of scope for local macOS Phase 5 audit).
- **Remote / cloud deployment, multi-tenant auth, and hosted web dashboard** (AgentOS remains CLI-first and local-only).
- **True concurrent multi-provider local coding agents** on 8 GB Apple Silicon RAM (hardware-constrained; keep 1 coding agent + 1 inference worker default until memory headroom is verified).
- **Live hosted inference and search providers** without user-configured Keychain credentials (Groq, Gemini, OpenRouter, SambaNova, Cloudflare Workers AI, NVIDIA NIM, Tavily, Brave, Exa).

---

## 10. Objective Criteria Required for Local Production Readiness

AgentOS should **not** be declared locally production-ready until **all** of the following measurable gates pass:
1. **Security gates:** Untrusted verification configs default to DENY and require distinct pre-execution hash-bound approval + argv/sanitized env (with explicit non-sandbox warning); `READ_ONLY`/`PLAN` block writes/shell across Codex, Antigravity, and Copilot in live negative tests; MCP enforces Keychain-backed cryptographic capability tokens (`caller_session_id` is attribution only, never auth proof) and rejects cross-project calls; `FileOwnership` fails closed; ACP subprocesses expose only their own provider's env vars; `git add -A` is replaced with secret-filtered staging; `AuditLog` is append-only and separated from mutable policy config; local DBs/backups use `0600`.
2. **Data & packaging gates:** Single canonical DB path under `~/Library/Application Support/AgentOS/` (zero split-brain when invoked from arbitrary CWDs) with explicit `agentos db import --source <path>` for legacy DBs; fresh wheel (including `prompt_toolkit` core dependency) installs cleanly into a non-iCloud Python 3.13 venv with `pip check` passing; wheel bundles Alembic migrations; `alembic upgrade head --sql` succeeds cleanly offline; automated SQLite backup/restore passes round-trip integrity check.
3. **Reliability & 8 GB Mac gates:** Concurrent `asyncio` DAG stress test uses isolated DB sessions with zero `InvalidRequestError`; shared macOS `vm_stat` probe reports reclaimable memory accurately; `.agentos/` never pollutes target-repo `git status`; `MERGE_FAILED` supports retry and merged proposals transition tasks to `COMPLETED`; worktree GC cleans stale worktrees; `/resume <session-id>` succeeds end-to-end across restarts; worker IDs remain stable; `usage_json` persists non-empty token counts.
4. **Verification & UX gates:** Regression tests replace source-string/mocked assertions and genuinely execute cancellation, `MERGE_FAILED`, concurrency, and `vm_stat` paths; `agentos run` never silently mocks without explicit opt-in/`[MOCK]` labeling; long provider turns render live progress/timer; `Ctrl+C` exits cleanly without orphaning active DB sessions.

---

## 11. Governance Log, Live State & Unverified Areas

### Repository & Database Safeguards
- **Initial `main` `HEAD`:** `39acf93` (`Complete Phases 1-3: senior agents, onboarding credentials, and universal tool fabric`) — unchanged.
- **Rescue branch:** `rescue/phase45-accidental-commit` → `e157fd0` — intact and untouched.
- **Live DB (`backend/agentos.db`, read-only `mode=ro`):** `31` tables, `alembic_version = a7b5c2d4e608`, `PRAGMA integrity_check = ok`, `401,408` bytes — unchanged.
- **Split-brain root DB (`agentos.db`, read-only `mode=ro`, evidence for `E-02`):** `14` tables, no `alembic_version` table, `PRAGMA integrity_check = ok`, `4,096` bytes — unchanged.
- **Pre-existing dirty working tree preserved:** All Phase 4/4.5 modified and untracked files (`.agentos/implementation_state.json`, `backend/app/cli.py`, `backend/app/tests/test_milestone10_tui.py`, `backend/app/tui/shell.py`, `docs/implementation/roadmap.md`, `AGENTOS_NATIVE_WORKSPACE_ACCEPTANCE.md`, `Desktop/`, `PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md`, `backend/app/tests/test_phase4_*.py`, `backend/app/workforce/`, `docs/cli/`, `docs/workforce/`) were left completely untouched.
- **Only files created in Phase 5:** The 6 `*_AUDIT.md` Markdown deliverables at repository root.

### Unverified / Not Executed During This Read-Only Audit
- Live API calls against unconfigured hosted inference or search providers (no credentials, `FREE_ONLY` preserved, zero paid API calls).
- Live destructive penetration testing, SSRF probing against external hosts, or live untrusted-repo execution.
- Live concurrent multi-provider coding sessions on 8 GB RAM.
- Interactive PTY resize/keybinding tests across Terminal.app / iTerm2 / Warp and screen-reader accessibility checks.
- Clean-room re-run of full `pytest` and wheel install inside a fresh non-iCloud venv (skipped to avoid mutating or adding caches/artifacts during audit-only phase).
