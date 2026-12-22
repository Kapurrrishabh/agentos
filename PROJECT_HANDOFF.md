# AgentOS — Project handoff to Claude Code

**Implementation role:** AgentOS - Coder  
**Repository:** `/Users/rishabhkapur/Desktop/agentos`  
**Current continuation point:** Stage 2R2 accepted; next implementation stage is Stage 3.  
**Target:** locally production-ready, native macOS, local-first, terminal-first multi-agent coding CLI.  
**Not in scope:** deployment or cross-platform work.

## 1. Mission

Complete AgentOS as the product defined in the repository's production architecture and implementation roadmap. Do not redesign the system, replace its architecture with a new stack, or turn this into a cloud product. Continue from the actual checked-out code, preserve all valid work from earlier stages, close the remaining registered gaps, and prove readiness through repeatable tests and independent review.

AgentOS is intended to be a local-first, terminal-first coding orchestration platform for Apple Silicon macOS, designed around a constrained 8 GB unified-memory environment. It orchestrates senior coding agents (Antigravity ACP, Codex SDK, GitHub Copilot ACP), inference workers (Ollama and configured providers), project/task DAGs, permission and approval boundaries, MCP tools, isolated worktrees, verification, memory projections, logging, and a Typer/Rich/prompt_toolkit CLI.

## 2. Authoritative project documents

Claude must inspect these files in the live repository before acting:

1. `PRODUCTION_ARCHITECTURE.md` — normative architecture and locked design decisions.
2. `PRODUCTION_IMPLEMENTATION_ROADMAP.md` — dependency-aware workstreams and Stages 0–5.
3. `PRODUCTION_GAP_REGISTER.md` — all 26 consolidated themes (`CON-01`–`CON-26`) and 95 raw findings.
4. `PRODUCTION_RELEASE_GATES.md` — binary acceptance checks `G1-*` through `G5-*`, Gate 6 implementation acceptance, and Gate 7 local production readiness.

The stage reports, activity logs, implementation-state files, reviewer responses, and test outputs in the repository provide progress evidence. If a file is absent, locate an equivalent existing project artifact rather than inventing a new architecture document.

**Important status caveat:** The gap register/release-gate documents originated as baseline specifications and may still contain stale `NOT STARTED` labels. Reconcile actual status from source, tests, reports, and review evidence. Preserve original finding definitions and severity labels; update progress/evidence fields carefully and explicitly.

## 3. Current checkpoint and historical evidence

### Stage 0 and Stage 1

- Stage 0 security remediation (including later Stage 0R2 work) has already been implemented and reviewed in prior work. Do not replay the old audit or reimplement accepted fixes without a concrete current regression or reviewer finding.
- Stage 1R2 was reported complete with Ruff passing, 49 targeted tests passing, and the full suite at 491 passed / 2 skipped. Installed-wheel CLI checks passed from `/tmp`; the historical live DB SHA-256 was unchanged at `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`.

### Stage 2 and remediations

- Stage 2 was reported with a full suite of 507 passed / 2 skipped.
- Stage 2R1 was reported with 65 targeted tests passing and the full suite at 515 passed / 2 skipped; wheel/CLI smoke checks, Ruff, diff check, and the protected DB hash check were reported clean.
- Stage 2R2 added runtime policy/TUI work and regression coverage. The activity log records the wheel rebuild/CLI smoke checks, Ruff, `git diff --check`, and 32/32 tests in `test_stage2_state_policy_tui.py` passing. It then records a 525-test full-suite run being started and Codex review submission attempts failing due to a usage quota.
- **Project-owner checkpoint supplied in the current handoff:** Stage 2R2 was subsequently **ACCEPTED by the independent Codex Reviewer in the ChatGPT conversation**. That acceptance was not sent into the Coder thread. Treat the acceptance as valid project-owner-provided review state, record it transparently in the current project ledger/report, and do not claim that the old activity log itself contains the verdict.
- The activity log available to the handoff does not show the final Stage 2R2 full-suite totals. Inspect `STAGE_2_COMPLETION_REPORT.md`, any later run logs, and the live repository. If exact totals are not present, record them as unavailable/unverified and reproduce the full suite in an isolated environment as part of the baseline confirmation. Do not invent a 525-test pass result.

### Persistent independent reviewer

Existing Codex Reviewer session ID (preserve this exact session):

```text
01a298a1-6891-7f72-99eb-0e25fe4adf5e
```

The Reviewer is a separate, read-only reviewer. It must inspect actual source/diffs/evidence and return one of:

- `ACCEPTED`
- `REMEDIATION_REQUIRED`
- `INSUFFICIENT_EVIDENCE`
- `BLOCKED`

It must not implement application code. Never create a replacement reviewer session or represent Claude's own subagent review as Codex acceptance. Claude cannot assume it can directly resume a Codex session just because it can read this ID. Check the installed `codex` CLI and its current `queue --help` syntax before attempting any message delivery. Use only the exact existing session ID. If cross-tool message delivery is unavailable, produce the review packet and a paste-ready prompt for the user.

## 4. Product architecture and locked decisions

- **System of record:** SQLite WAL, managed through Alembic. Do not replace SQLite with Postgres, Redis, or a new service architecture.
- **Persistence and data paths:** canonical app data under `~/Library/Application Support/AgentOS/`; default directories `0700`, sensitive files `0600`; `AGENTOS_HOME` remains an override.
- **Transactions:** short-lived SQLAlchemy sessions via `session_scope()`; do not share a mutable ORM `Session` across concurrent tasks.
- **Generated state:** all AgentOS-generated memory projections, LadybugDB graph state, context caches, session-derived state, worktree metadata, and internal history live under `~/Library/Application Support/AgentOS/projects/<project_id>/`, outside target Git repos.
- **User files:** user-authored files such as `AGENTS.md` remain user-managed. Never silently create, overwrite, modify, or commit them.
- **Permissions:** fail closed across `READ_ONLY`, `PLAN`, `ASK`, and `AUTO_EDIT`; enforce policy within adapters and service boundaries, not only in the CLI.
- **MCP:** per-client, project-scoped cryptographic capability tokens in macOS Keychain; config carries only a non-secret credential reference; bind client/project/scopes/expiry/revocation; `caller_session_id` is attribution only, never authorization; fail closed.
- **Verification command execution:** default DENY. Distinct pre-execution approval is bound to canonical repo root, config SHA-256, exact executable/argv, permitted cwd, scopes, expiry/revocation. Use argv-only execution, sanitized environment, limits, redaction, and truthful SKIPPED results. Explicitly state native verification commands run with the current user's OS privileges and are not OS sandboxed.
- **Provider boundaries:** ACP subprocesses receive only the owning provider's allowlisted environment variables. No provider secret enters prompts, SQLite, logs, Markdown memory, diffs, or Git.
- **Routing and cost policy:** `FREE_ONLY` remains the default and must be enforced; no automatic paid-provider/search fallback.
- **Resource policy for 8 GB Apple Silicon:** conservative default caps: one senior coding agent, one local inference worker, one loaded Ollama model, two lightweight tools. Use measured macOS memory and bounded backpressure, not unbounded concurrency.
- **CLI:** Typer/Rich with `prompt_toolkit` as a core dependency and explicit non-TTY/piped stdin fallback.

### Five final locked decisions

1. Legacy DB migration is explicit `agentos db import --source <path>` only. Setup may detect and explain legacy DBs; it must never silently import, merge, replace, or delete them. Back up first and leave the source untouched.
2. AgentOS-generated runtime memory/state lives under Application Support per project. User-managed repository instructions stay user-managed.
3. `prompt_toolkit` is a core CLI dependency, with a plain non-TTY/piped fallback.
4. MCP uses per-client, project-scoped cryptographic Keychain-backed capability tokens; no token in CLI args/logs/config; caller session metadata is never auth proof.
5. Verification execution defaults to DENY and requires a distinct exact-config/hash/argv/cwd/scope/time-bound approval. Environment sanitization is not a sandbox.

## 5. Remaining delivery sequence

### Stage 3 — AI/ML orchestration, output quality, and security hardening

Primary work: `CON-13`, `CON-17`, `CON-21`, plus remaining hardening in `CON-12` and `CON-23`.

- Correctly serialize `ProviderUsage`; persist `turn.usage_json`; distinguish `OBSERVED`, `ESTIMATED`, and `UNKNOWN`; never report `None` as observed usage.
- Replace substring-based intent routing with word-boundary/multi-signal rules; security intent must take precedence; detect the repository's real default branch.
- Upgrade `WorkerOutputValidator` to schema and acceptance-evidence checks, including security implementation escalation.
- Forward hosted tools only when `tool_calling=True` is verified.
- Reconcile capability flags; implement Codex `get_events()` and preserve unknown event types; use conservative full-prompt context token estimation; release worker-pool semaphores during backoff; handle non-429 auth/quota errors; collect empirical model metrics and opt-in capability probes; propagate escalation into `BLOCKED`; require explicit confirmation for `MAXIMUM` reasoning profile.
- SSRF: pin resolved addresses, deny CGNAT `100.64.0.0/10` and zone IDs, stream with byte caps, revalidate redirects, block URL userinfo, validate Cloudflare account IDs.
- Quarantine untrusted HTML and prompt-injection content so it never becomes trusted instruction text.
- Fix ChainerBackend verification; `skip_execution`/disabled verification must report `SKIPPED`, never fake a pass; protected merge must re-check valid approval; preserve local permissions and append-only audit-log integrity.
- Exit: Gate 4 and all Stage 3-bound Gate 1 hardening checks pass with reproducible evidence.

### Stage 4 — Product UX, native distribution, and regression suite

Primary work: `CON-18`, `CON-20`, `CON-24`, `CON-25`, `CON-26` and remaining Workstream E/F items.

- Live progress/spinner, elapsed time, streamed event summary; clean cancellation and state transitions on Ctrl+C.
- `/apply` discoverable in help; robust flag ordering and empty arguments; grouped help; consistent short/full IDs.
- `prompt_toolkit` history, line editing, completion, multiline input, resizing, graceful Ctrl+C/Ctrl+D; retain piped/non-TTY behavior.
- Never silently run mock mode; require explicit `--mock` and label all output `[MOCK]`.
- Escape Rich markup in `/diff`, add stats/pager, fix save/apply for `/workflow <spec>`, ensure workflow parent/idempotency semantics, responsive 80-column tables, `NO_COLOR` accessibility.
- Replace weak/source-string/mock-only tests with behavioral regression tests and production-matching SQLite PRAGMAs. Include real PTY tests.
- Native install/maintenance: clean pyproject metadata/extras, hash-verified lockfile, clean wheel containing Alembic migrations, Python 3.13 clean-room install outside iCloud-synced Desktop, `pip check`, `pip-audit`, `agentos doctor`, provider discovery timeout/Homebrew Codex lookup, Ollama timeout fix, `connect` non-TTY guard, README/Makefile/docs parity.
- Do not delete Desktop artifacts or the existing venv during cleanup. Provide explicit cleanup guidance rather than destructive cleanup.
- Exit: Gate 5 passes; clean-room wheel and installation evidence captured.

### Stage 5 — Integrated release and sample-project verification

Two separate gates:

**Gate 6 — Implementation Complete**
- All applicable P0/P1 checks across Gates 1–5 pass.
- Gate 4 and Gate 5 checks pass, including live PTY and usage checks where required.
- Full pytest + Ruff clean in clean non-iCloud Python 3.13 environment; `pip check` exit 0; no skipped test hiding a required regression.
- No open P0/P1 findings; register links every status to evidence.
- External Reviewer authorizes sample-project evaluation.

**Gate 7 — Locally Production Ready**
- Gate 6 passed.
- At least two real disposable repositories pass feature, bug-fix, and security-tagged tasks using clean-room wheel install, real coding-agent execution, bounded real local inference, verification evidence, human-approved merge, clean target-repo Git status, worktree GC, restart and `/resume`.
- Zero open BLOCKER/CRITICAL/P0/P1 defects.
- All required live Gate 1–5 checks verified, including negative READ_ONLY/PLAN checks across configured coding agents, live memory headroom, real PTY, backup/restore/upgrade/rollback.
- Deferred scope is not a dependency and is absent from the runtime.
- External Codex Reviewer approves final evidence before status changes to `LOCALLY PRODUCTION READY`.

Do not declare Gate 6 and Gate 7 equivalent. Passing unit tests alone is not Gate 7.

## 6. Explicitly excluded scope

- Docker or container-runtime sandboxing.
- Remote/cloud deployment or hosted orchestration.
- Multi-tenant APIs.
- Web dashboard/browser UI.
- Paid provider or paid search fallback.
- Unbounded concurrent local coding agents.
- Cross-platform distribution (Linux/Windows) in this delivery. Cross-platform `HostRuntime` work is a future, separate stage after local production readiness.

## 7. Protected operational rules

- No `git commit`, `push`, `merge`, `reset`, `rebase`, `stash`, or `clean` without explicit user approval.
- Never delete/recreate branches, worktrees, rescue branches, DBs, backups, or Desktop artifacts as a shortcut.
- Never run migrations or tests against the user's live DB. All tests use an isolated temporary `AGENTOS_HOME` and disposable DB/repository.
- Before changes, record branch, HEAD, status, existing diffs, and worktree list. Preserve user/uncommitted modifications.
- Do not overwrite previous agent changes. Review every diff before staging or reporting.
- Do not print or expose secrets. Never place tokens in command-line args, logs, prompts, or report files.
- Do not use `--yolo`, `--dangerously-skip-permissions`, or bypass approvals.
- No test-only shortcut, fake green status, swallowed errors, skipped gate, or source-string assertion may count as acceptance.
- If a provider, Keychain item, account, or live integration is unavailable, mark that exact check `BLOCKED`/`NOT VERIFIED` and continue with independent work that does not rely on it. Never simulate a live pass.
