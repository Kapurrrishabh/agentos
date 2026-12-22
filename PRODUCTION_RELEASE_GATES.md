# AgentOS — Production Release Gates

**Status (2026-12-22, night):** Gates 1 to 5 accepted internally, except the live-agent part of `G1-02`. Gate 6: the part without live agents is complete for the state described in `docs/agent-coordination/stages/stage-5/gate-6-evidence.md`; it waits for the owner. Gate 7: not started. The owner then asked for API models at senior level, which will need its own check. The text of the gates below is unchanged.  
**Aligned Documents:** [PRODUCTION_ARCHITECTURE.md](file:///Users/rishabhkapur/Desktop/agentos/PRODUCTION_ARCHITECTURE.md) | [PRODUCTION_IMPLEMENTATION_ROADMAP.md](file:///Users/rishabhkapur/Desktop/agentos/PRODUCTION_IMPLEMENTATION_ROADMAP.md) | [PRODUCTION_GAP_REGISTER.md](file:///Users/rishabhkapur/Desktop/agentos/PRODUCTION_GAP_REGISTER.md)

> **Evaluation Rule:** Every criterion uses an objective binary **PASS / FAIL** condition backed by repeatable automated or recorded live evidence. Partial passes, source-string assertions, and mocked-out failure paths do **not** satisfy a gate.

---

## Gate 1 — Security and Execution Safety

**Covers:** `CON-01`, `CON-02`, `CON-03`, `CON-10` (P0), `CON-11` (P0), `CON-12` (P2), `CON-23` (P2)

| Check ID | Criterion | Objective PASS Condition | FAIL Condition | Evidence Type |
|---|---|---|---|---|
| `G1-01` | Untrusted verification config (Decision 5) | Default **DENY**. A **distinct pre-execution verification-command approval** (separate from mutation permission and merge approval) binds to canonical repo root, config `SHA-256`, exact executable + argv list, permitted cwd, explicit command scopes, and expiry/revocation. Config changes invalidate prior approval. Execution uses argv list (no shell), sanitized env (no provider keys/unrelated creds), timeout & output-size limits, redacted stdout/stderr, `PYTHONDONTWRITEBYTECODE=1`, and emits an explicit warning that native macOS execution runs with user OS privileges (**not** OS sandboxing). | Any command runs without valid hash-bound approval, reuses merge approval, uses shell interpolation, inherits provider creds, skips limits/redaction, or claims env sanitization is an OS sandbox. | Automated integration test |
| `G1-02` | `READ_ONLY` & `PLAN` enforcement | Negative tests across Codex SDK, Antigravity ACP, and Copilot ACP confirm file writes and shell commands are blocked when mode is `READ_ONLY` or `PLAN`. | Any adapter modifies a file or executes shell commands in `READ_ONLY`/`PLAN`. | Live negative E2E test (disposable repo) |
| `G1-03` | `ASK` mode confirmation | Mutating actions in `ASK` mode pause and invoke `approval_resolver`; denying aborts without modifying files; allowing executes only the approved action. | Mutation proceeds without interactive/explicit approval callback. | Automated integration + E2E test |
| `G1-04` | MCP cryptographic capability-token auth (Decision 4) | **Cryptographic capability-token validation is mandatory.** Per-client, project-scoped token secrets live in macOS Keychain; MCP config contains only a non-secret credential reference resolved at stdio server launch (fail closed on Keychain/resolution error). Authorization binds to client ID, `project_id`, scopes, expiry, and revocation. Missing, invalid, expired, or revoked tokens are rejected. Self-asserted `caller_session_id` is attribution/context metadata only and **must never authorize a request**. Tokens are never logged or passed in CLI args. Oversized `stdio` lines return JSON-RPC error without OOM. | Any tool executes using `caller_session_id` alone, with a missing/invalid/expired/revoked token, with Keychain failure, or leaks a token in logs/CLI args/config. | Automated stdio MCP test |
| `G1-05` | Cross-project denial | MCP/CLI session scoped to Project A attempting to read/write/query Project B returns denial. | Any Project B row, file, or memory content is returned. | Automated multi-project test |
| `G1-06` | ACP credential isolation | Subprocess env inspection proves Antigravity never receives `COPILOT_*`/`GH_TOKEN`/`GITHUB_TOKEN`; Copilot never receives OpenAI/Gemini/Groq keys; verification never receives any provider key. | Any cross-provider or unrelated secret var present in child env. | Automated unit/integration test |
| `G1-07` | Sensitive file read/write protection | `get_memory`, `search_project_files`, `list_directory`, and `ContextManager` block `.env`, `*.pem`, `*.key`, `id_rsa`, `credentials.json`, `*.db`, and symlink escapes. `MemoryCoordinator` writes only inside approved project memory dir (rejects `AGENTS.md`, `.git/hooks/*`, source files). | Any secret file read/listed or outside-memory file written. | Automated security unit/integration suite |
| `G1-08` | Fail-closed file ownership | `FileOwnership.is_write_authorized()` returns `False` when zero claims exist or claims are expired; `*` does not cross `/` (only `**` matches nested segments). | Empty/expired claims allow writes or `a/*.py` matches `a/b/c.py`. | Automated unit test |
| `G1-09` | Safe Git checkpointing | Selective staging excludes `.env*`, `*.pem`, `*.key`, `__pycache__/`, `*.pyc`, `*.db`, and `.agentos/`; secret scanner blocks staged matches before commit. | Any secret, bytecode, or AgentOS artifact enters checkpoint commit. | Automated Git repo test |
| `G1-10` | Shared secret redaction | `SecretRedactor` masks API keys, Bearer tokens, PEM blocks, GitHub/AWS/Slack/JWT tokens, and URL userinfo across logs, errors, prompts, diffs, and tool audits. | Any test secret fixture appears unredacted in emitted output/log. | Automated corpus test |
| `G1-11` | Audit-log integrity & policy separation | `UPDATE`/`DELETE` on `audit_logs` fails via SQLite trigger; `routing_mode` & `permission_mode` reside in `PolicyConfig` (inserting fake `routing_mode_changed` into `audit_logs` has zero effect); `PermissionGuard.set_mode()` allows only allowlisted human/CLI actors. | `audit_logs` row mutated/deleted, policy changed via `audit_logs`, or `"inference_worker"` alters mode. | Automated DB trigger & policy test |
| `G1-12` | SSRF, fetch cap, prompt injection & local perms | `PageRetriever.fetch()` pins resolved IP, blocks `100.64.0.0/10` & zone IDs, enforces streaming byte cap, and quarantines untrusted HTML/injection text. DB/backup/config files have mode `0600`; dirs have `0700`. | Any forbidden IP/zone ID connects, unbounded body loads into RAM, or DB created `0644`. | Automated unit/integration test |
| `G1-13` | Protected merge `Approval` re-check | `--allow-protected` fails closed unless a valid, unexpired, diff-hash-matched `Approval` row exists in SQLite. | Flag bypasses missing/mismatched `Approval` record. | Automated integration test |

---

## Gate 2 — Database and Packaging

**Covers:** `CON-09` (P0), `CON-06` (P1), `C-12` (P1), `CON-24` (P3), `B-19` (P3)

| Check ID | Criterion | Objective PASS Condition | FAIL Condition | Evidence Type |
|---|---|---|---|---|
| `G2-01` | One canonical DB across CWDs & explicit legacy import (Decision 1) | Invoking `agentos` from repo root, `backend/`, and `/tmp` resolves to the exact same `~/Library/Application Support/AgentOS/agentos.db` (or `AGENTOS_HOME/agentos.db`). `agentos setup` detects/explains legacy DBs (root and backend) without mutating them; `agentos db import --source <path>` creates & verifies a backup, leaves the source untouched, detects duplicate project IDs/conflicts, reports unimportable records, and never auto-combines divergent SQLite DBs. | Any secondary `agentos.db` created in CWD, or any silent import/merge/replace/delete of legacy DBs. | Automated multi-CWD & import CLI test |
| `G2-02` | Clean Alembic offline & online migrations | `alembic upgrade head --sql` succeeds with exit 0; online upgrade from empty DB and from `a7b5c2d4e608` succeeds; zero runtime `create_all()` calls exist. | Offline `--sql` errors or runtime invokes `Base.metadata.create_all()`. | Automated migration test |
| `G2-03` | Fresh wheel installation (incl. `prompt_toolkit` core) | Wheel built from source bundles `alembic/` & `alembic.ini`, declares **`prompt_toolkit` as a core CLI dependency** (Decision 3), and installs cleanly into a brand-new Python 3.13 venv **outside** `~/Desktop` (no editable `.pth`, no manual patching, no `pip install -e` hints). | Missing migrations, missing `prompt_toolkit`, failed import from unrelated CWD, or manual patch needed. | Clean-room macOS install test |
| `G2-04` | Dependency & supply-chain integrity | `pip check` exits 0 in the fresh venv; hash-verified lockfile exists; zero critical/high `pip-audit` CVEs (or documented accepted exception). | `pip check` fails or version pins drift (e.g. `pytest 9.2.0` vs `<9`). | Automated CLI check |
| `G2-05` | Backup & restore round trip | `agentos db backup` creates a `0600` online snapshot passing `PRAGMA integrity_check`; `agentos db restore` restores exact table & row counts into a fresh DB. | Missing snapshot, `integrity_check != ok`, or row mismatch. | Automated round-trip test |
| `G2-06` | Restrictive DB & app-data permissions | App-data dirs are `0700`; `agentos.db`, WAL/SHM, backups, logs, and `config.toml` are `0600`. | Any world/group-readable bit set on DB, backup, or config. | Automated stat check |
| `G2-07` | Upgrade & rollback verification | Upgrading a copy of a prior-revision DB auto-snapshots first, migrates cleanly to `head`, and rolling back via `agentos db restore` returns to working prior state. | Upgrade mutates DB without snapshot or rollback fails to reopen. | Automated upgrade/rollback test |

---

## Gate 3 — Runtime Reliability

**Covers:** `CON-04` (P0), `CON-05` (P1), `CON-07` (P0), `CON-08` (P1), `CON-14` (P1), `CON-15` (P1), `CON-16` (P1), `CON-19` (P1), `CON-22` (P3)

| Check ID | Criterion | Objective PASS Condition | FAIL Condition | Evidence Type |
|---|---|---|---|---|
| `G3-01` | Concurrent DB isolation | Async stress test with 10+ concurrent tasks executing reads/writes via `session_scope()` completes with zero `InvalidRequestError`, deadlocks, or lost updates. | Any shared-session exception or lost row. | Automated concurrency stress test |
| `G3-02` | DAG dependency & cancellation order | Tasks execute strictly after dependencies complete; cancelling one running task cancels only that task/dependents without swallowing `CancelledError` or freezing the loop. | Dependent runs early, cancel test is a no-op, or `BaseException` swallowed. | Automated DAG test |
| `G3-03` | `/resume` & restart recovery | Restarting AgentOS preserves exact worker IDs (`W-...`), provider category (`coding_agent` vs `inference`), marks orphaned `RUNNING` tasks `INTERRUPTED`, and `/resume <session-id>` succeeds end-to-end. | Worker ID mutates, Ollama misclassified as coding agent, or `/resume` throws. | Automated + disposable E2E test |
| `G3-04` | Clean target repo (no generated `.agentos/` state — Decision 2) | All generated AgentOS runtime state (Markdown memory projections, LadybugDB graphs, context caches, session-derived internal state, worktree metadata, agent-generated internal history) resides under `~/Library/Application Support/AgentOS/projects/<project_id>/`. User-authored files (e.g., `AGENTS.md`) remain user-managed and unmodified unless explicitly approved. Running a full workflow leaves `git status --porcelain` clean after merge. | Target repo contains AgentOS-generated `.agentos/` or silently modified memory files. | Automated E2E workflow test |
| `G3-05` | Merge retry & task completion | Dirty-tree pre-flight failure enters retryable `PREFLIGHT_FAILED` (can retry cleanly after cleanup); applied merge transitions task `VERIFYING` → `COMPLETED`. | Proposal trapped in terminal `MERGE_FAILED` or merged task stuck in `VERIFYING`. | Automated merge lifecycle test |
| `G3-06` | Worktree cleanup & root guard | After merge/cancel/GC, stale worktrees are removed via `git worktree remove`/`prune`; `rmtree` refuses paths outside the canonical worktree root. | Worktrees leak on disk or branch recreation fails. | Automated worktree GC test |
| `G3-07` | Accurate 8 GB Mac memory probe & backpressure | `SystemResourceProbe` parses `vm_stat` page size dynamically (tested on 4 KB & 16 KB fixtures), sums reclaimable pages asynchronously, uses single-use locked leases (no double-release), and waits/reports explicitly on backpressure. | Hardcoded 16 KB, counts only `Pages free:`, blocks event loop, or exits silently. | Unit fixture + live `vm_stat` check |
| `G3-08` | Outbox, locks & message reliability | `MemoryCoordinator` commits outbox atomically with domain write (never silent drop when `graph_store=None`, idempotent replay); `WorkspaceLockManager` never commits caller txn; `MessageService.deliver()` claims atomically. | Dropped outbox event, duplicate projection, or premature caller commit. | Automated integration tests |
| `G3-09` | Structured logs & `logs --follow` | Rotating redacted JSONL logs written to `logs/agentos.jsonl` (`0600`); `agentos logs --follow` streams live entries cleanly. | No log file created, stubbed `--follow`, or unredacted secret in log. | Automated CLI/file test |

---

## Gate 4 — AI/ML and Agent Quality

**Covers:** `CON-13` (P1), `CON-17` (P2), `CON-21` (P3)

| Check ID | Criterion | Objective PASS Condition | FAIL Condition | Evidence Type |
|---|---|---|---|---|
| `G4-01` | Truthful capability declarations | Capability registry matches verified adapter behavior; hosted adapters omit `tools` when `tool_calling` is `None`/`False`; contradictory flags removed. | `tools` forwarded to unverified model or unprobed capability marked `True`. | Automated contract test |
| `G4-02` | Evidence-based output validation | `WorkerOutputValidator` rejects empty, off-topic, or schema-invalid outputs and triggers escalation (`"security_implementation"` included). | Trivial length/substring heuristic passes invalid output. | Automated validator suite |
| `G4-03` | Evidence-based verification results | `skip_execution=True` / `run_verification=False` reports `SKIPPED` (never `all_passed: True`); invalid verification config raises explicit error instead of silent pass. | Unexecuted verification reports `all_passed: True`. | Automated unit test |
| `G4-04` | Token usage accounting | Senior & inference runs persist `usage_json` accurately using `ProviderUsage` model serialization; Codex never labels `None` as `OBSERVED`. | `usage_json == {}` when usage returned, or `None` labeled `OBSERVED`. | Automated + live provider check |
| `G4-05` | Context budgeting & escalation | Conservative token estimator enforces budgets across the *full* prompt (not just `supplied_context`); `NoEligibleModelError(escalate_to_coding_agent=True)` sets child `BLOCKED` with `needs_senior_escalation=True`; `MAXIMUM` requires explicit opt-in. | Prompt overflows budget silently or escalation signal dropped. | Automated delegation test |
| `G4-06` | Intent routing & `FREE_ONLY` invariant | Word-boundary routing classifies `prefix`, `author`, `dockerize`, and `Security fix` accurately (security precedes bug/feature); `FREE_ONLY` blocks all paid/unknown-cost models. | Substring false positive bypasses security workflow or paid model selected. | Automated routing test matrix |

---

## Gate 5 — Product and Usability

**Covers:** `CON-18` (P2), `CON-20` (P2), `CON-25` (P3), `CON-26` (P3), `E-14` (P3)

| Check ID | Criterion | Objective PASS Condition | FAIL Condition | Evidence Type |
|---|---|---|---|---|
| `G5-01` | Understandable first-run setup | `agentos setup` + `agentos doctor` diagnose venv/iCloud/DB/Keychain/providers/memory clearly and guide users without requiring manual `.env`/YAML edits. | Cryptic tracebacks or stale `pip install -e` hints appear. | Clean-room user walkthrough |
| `G5-02` | Honest real vs mock execution | `agentos run` never silently uses mock provider; requires explicit `--mock` flag and prefixes mock output with `[MOCK]`. | Unconfigured run prints simulated success without `[MOCK]`. | Automated CLI test |
| `G5-03` | Interactive PTY & piped execution | Real PTY test passes launch, arrow-key editing, history, tab completion, multiline input (no buffer loss on `EOFError`), 80-col resize, and clean piped non-TTY execution (`agentos connect` respects `is_terminal`). | Raw `input()` defects, garbled 80-col tables, or hung non-TTY prompt. | Live PTY + piped E2E test |
| `G5-04` | Progress, streaming & recoverable errors | Long turns display live spinner/elapsed timer/events; `Ctrl+C` cancels cleanly and updates DB session (no orphaned `RUNNING` rows, no raw tracebacks); `/diff` escapes Rich markup. | Silent freeze during coding turn, orphaned session on `Ctrl+C`, or Rich markup crash. | Automated + live PTY test |
| `G5-05` | Command, help & doc parity | `/apply` appears in `/help` with order-independent `--allow-protected`; zero empty-arg `Unknown command` bugs; short/full IDs work consistently; `README.md`, `Makefile`, and `docs/cli/` match actual commands. | Any command missing from `/help`, broken flag order, or stale doc command. | Automated parser + doc audit test |
| `G5-06` | Regression suite integrity | Zero `inspect.getsource()` tests masking runtime calls; test DB fixture matches prod PRAGMAs; all Phase 5 defect regressions covered by behavior tests; `NO_COLOR=1` preserves readable text legends. | Fake/weak test assertions masking broken paths. | Automated test-suite audit |

---

## Gate 6 — Full-System Acceptance (Entry to Controlled Sample-Project Evaluation)

> **Purpose:** Gate 6 marks **Implementation Complete**. Controlled sample-project evaluation **may not begin** until every Gate 6 condition passes. Gate 6 remains strictly distinct from **Gate 7**.

1. **All P0 and P1 release checks must pass:** Every applicable P0 and P1 criterion across **Gates 1–5** (`G1-01..G1-13`, `G2-01..G2-07`, `G3-01..G3-09`, and all bound P0/P1 checks) is `PASS`.
2. **All Gate 4 and Gate 5 requirements pass:** `G4-01..G4-06` and `G5-01..G5-06` pass on the clean-room Python 3.13 wheel installation, including live checks when explicitly specified (e.g., live PTY test for `G5-03`/`G5-04`, live usage check for `G4-04`).
3. **Full regression suite and clean-room installation green:** Ruff clean + full `pytest` suite green (zero skipped-masking regression tests) inside a clean non-iCloud venv with `pip check` exit `0` and `prompt_toolkit` installed as a core dependency.
4. **Zero open P0 or P1 findings** in `PRODUCTION_GAP_REGISTER.md` (with evidence links recorded per item).
5. **External review authorization** explicitly approving transition to the controlled sample-project evaluation programme.

---

## Gate 7 — Local Production Readiness (Final Product Gate)

> **Purpose:** Gate 7 is **distinct from Gate 6** and determines whether AgentOS can be declared a complete, locally production-ready native macOS product.

1. **Gate 6 passed** in full.
2. **Controlled sample-project evaluation passed** on ≥2 real disposable repositories (including multi-file feature implementation, bug fix, and security-tagged task) using a clean-room wheel installation with real coding agent execution, bounded real local inference delegation, verification evidence, approval-gated merge, clean target-repo `git status`, worktree GC, and restart/`/resume`.
3. **Zero open `BLOCKER`, `CRITICAL`, P0, or P1 defects** across security, DB/packaging, reliability, AI/ML, and UX.
4. **All Gate 1–5 live checks verified** (including live negative `READ_ONLY`/`PLAN` tests across configured coding agents, real PTY test, live `vm_stat` headroom under active workload, and backup/restore/upgrade/rollback round trip).
5. **Deferred scope non-blocking:** Docker, remote deployment, cloud orchestration, web dashboard, paid provider fallback, and unbounded concurrent local coding remain cleanly excluded with zero runtime dependency.
6. **External reviewer approval** confirming evidence completeness before updating product status to `LOCALLY PRODUCTION READY`.

---

## P0 / P1 Theme-to-Gate Coverage Matrix

| Consolidated ID | Priority | Title (Short) | Bound Release Gate(s) | Primary Check IDs |
|---|---|---|---|---|
| `CON-01` | **P0** | Untrusted verification command RCE | Gate 1 | `G1-01` |
| `CON-02` | **P0** | Unenforced `permission_mode` & governance bypass | Gate 1, Gate 3 | `G1-02`, `G1-03`, `G1-11`, `G3-02` |
| `CON-03` | **P0** | Unauthenticated fail-open MCP & cross-project access | Gate 1 | `G1-04`, `G1-05` |
| `CON-04` | **P0** | Broken `/resume <session-id>` crash | Gate 3 | `G3-03` |
| `CON-07` | **P0** | Shared async SQLAlchemy `Session` | Gate 3 | `G3-01` |
| `CON-09` | **P0** | Editable install, DB split-brain, iCloud venv, `Project.first()` | Gate 1, Gate 2 | `G1-05`, `G2-01`, `G2-03`, `G2-04` |
| `CON-10` | **P0** *(elevated)* | ACP token leak, arbitrary read/write, `SecretRedactor` | Gate 1 | `G1-06`, `G1-07`, `G1-10` |
| `CON-11` | **P0** *(elevated)* | Fail-open `FileOwnership` & blind `git add -A` | Gate 1, Gate 3 | `G1-08`, `G1-09`, `G3-04` |
| `CON-05` | **P1** | `.agentos/` dirty-tree merge trap | Gate 3 | `G3-04` |
| `CON-06` | **P1** | Offline Alembic `--sql` & wheel migrations | Gate 2 | `G2-02`, `G2-03`, `G2-07` |
| `CON-08` | **P1** | Broken macOS `vm_stat` probe & silent backpressure | Gate 3 | `G3-07` |
| `CON-13` | **P1** | Dropped Codex / senior `usage_json` | Gate 4 | `G4-04` |
| `CON-14` | **P1** | `MERGE_FAILED` trap, stuck `VERIFYING`, leaked worktrees | Gate 3 | `G3-05`, `G3-06` |
| `CON-15` | **P1** | Worker ID mutation, Ollama misclassification, banner | Gate 3, Gate 5 | `G3-03`, `G5-01` |
| `CON-16` | **P1** | Stateless handles, outbox drop, DAG/verification/backup | Gate 2, Gate 3, Gate 4 | `G2-05`, `G3-02`, `G3-08`, `G4-03` |
| `CON-19` | **P1** | Structured logs & `logs --follow` | Gate 3 | `G3-09` |
