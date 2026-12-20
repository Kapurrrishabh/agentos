# AgentOS Master Build Specification

This is the canonical implementation document for AgentOS. `AGENTOS_BUILD_SPEC.md` contains the original detailed requirements and remains the architectural reference; this document reconciles it with the implemented CLI-first decision and records actual milestone status.

## Product decision

AgentOS V1 is a CLI-first, local-first macOS application. It uses Typer and Rich, direct service invocation, SQLite, SQLAlchemy, Alembic, bounded async provider processes, and no mandatory web server or dashboard. Textual and future interfaces must reuse the same orchestration services.

## Architecture

```text
agentos command
  -> Typer/Rich CLI
  -> orchestration core
  -> provider process manager
  -> provider adapters
  -> SQLite registry and event log
```

## Milestone status

- Milestone 0: complete for environment discovery and blocked real-provider evidence.
- Milestone 1: complete. CLI, SQLite, migrations, stable session identity, task transitions, mock provider and bounded concurrency are passing.
- Milestone 2: implemented as adapters and discovery; real-provider authentication, session, execution and concurrency validation are pending.
- Milestone 2A: complete. Copilot, Antigravity and Codex are real-validated; remaining subscription quota can remain UNKNOWN when no official remaining-quota source exists.
- Milestone 3: complete. Structured planning, validated DAG persistence, deterministic bounded scheduling, checkpoints, retries and lifecycle CLI commands are mock-tested.
- Milestone 4: complete for the single-provider real DAG acceptance gate. Copilot 1.0.129 executed a real two-task dependent DAG in disposable task worktrees; outputs, tests, task/session/turn/event/approval persistence and restart survival were verified. Cross-provider concurrent DAG execution is deferred due current macOS memory pressure.
- Milestone 5: complete for local workspace ownership, atomic SQLite locking with safe stale recovery, Git integration/conflict checks, real command verification gates, durable integration proposals with diff-bound approval invalidation, protected-branch enforcement, Alembic migration `d4e2f8a1b305`, and CLI commands (`workspaces`, `tasks ownership`, `integration`). Verified on disposable Git repositories and temporary SQLite databases (`50 passed, 1 skipped`). See `docs/implementation/MILESTONE_5_REPORT.md` and `docs/adr/0005-workspace-ownership-locking-integration.md`.
- Milestone 6: complete for two-category provider architecture, independent inference providers (Ollama HTTP API, Groq `AsyncGroq`, Gemini `google-genai`), dynamic model/capability registry, rate-limit/cooldown handling, budget enforcement (`paid_api_usage.enabled=False`), targeted context caching, permission-controlled tool execution reusing M5 ownership/locks, deterministic 7-mode router, bounded worker pool & queue, Alembic migration `e5f3a9b2c406`, and CLI commands (`models`, `inference`, `routing`, `queue`, `usage`, `providers configure`). Verified offline (`56 passed, 2 skipped`) plus opt-in real local Ollama `gemma3:1b` smoke test (`1 passed in 4.92s`). Groq and Gemini live smoke tests await optional SDK install and local API keys. See `docs/implementation/MILESTONE_6_REPORT.md` and `docs/adr/0006-inference-pool-and-routing.md`.

## Persistent identity

AgentOS uses separate identities for logical sessions, provider sessions/conversations, provider turns, tasks and workspaces. Provider IDs are never primary keys.

## Provider architecture

Antigravity and Copilot share an ACP subprocess transport. Codex uses the native `openai-codex` AsyncCodex SDK. Provider-specific logic remains inside adapters and is excluded from scheduler implementation.

## Permission safety

ACP permission requests are denied/cancelled by default. Explicit CLI-mediated approval is required for each permitted tool action. Approval decisions are persisted and audited. AgentOS never adds allow-all or yolo flags.

## Quota telemetry

Quota uses VERIFIED, OBSERVED, MANUAL and UNKNOWN confidence states. Per-turn token usage is not remaining subscription quota. UNKNOWN remains the default when no official remaining-quota source exists.

## CPU and concurrency

AgentOS defaults to two concurrent provider executions. The limit is configurable through `AGENTOS_MAX_GLOBAL_CONCURRENCY` and must remain bounded on 8 GB Apple Silicon systems.

## Local provider installations

### Antigravity

Official CLI documentation: `https://antigravity.google/docs/cli/acp/`

- Install or verify the official Antigravity App/CLI surface.
- Authenticate with `agy acp --login` or the official interactive login flow.
- Verify `agy --version`, `agy login --status`, `agy acp --help`, and usage support.

### GitHub Copilot

Official installation documentation: `https://docs.github.com/en/copilot/how-tos/set-up/install-copilot-cli`

- macOS official methods: Homebrew `brew install --cask copilot-cli`, npm `npm install -g @github/copilot`, or the official install script.
- Authenticate with `copilot login`.
- Verify the account through `/user` in an interactive Copilot session.
- Verify `copilot --version` and `copilot --acp --stdio --help` or the installed version's ACP help.

### OpenAI Codex

Official repository: `https://github.com/openai/codex`

- Official CLI: `npm install -g @openai/codex`, `brew install --cask codex`, or the official installer.
- Sign in with `codex` and select Sign in with ChatGPT.
- Verify `codex --version` and `codex login status` when supported.
- Preserve `openai-codex==0.179.0` SDK compatibility and verify account discovery, thread creation and one opt-in turn.

## Evidence rules

A provider is only marked authenticated or executable after a local command or SDK account call proves the status. OAuth requires personal browser/device interaction and is never automated or logged by AgentOS.

## Database and migrations

SQLite WAL mode, foreign keys and busy timeout remain mandatory. Every schema change uses Alembic. Provider turns and approval records are persisted separately from logical sessions.

## Milestone 2A checklist

- [x] Canonical specification resolved.
- [x] Clean normal wheel install produces `agentos` entrypoint.
- [x] Pending approval persistence and timeout implemented.
- [x] CLI-mediated approval/rejection implemented.
- [x] Antigravity 1.6.1 installed and authenticated evidence captured.
- [x] Copilot installed and authenticated evidence captured.
- [x] Codex CLI/SDK authenticated evidence captured.
- [x] Real individual smoke tests completed for Antigravity, Copilot and Codex.
- [x] Real three-provider concurrent smoke test completed.
- [x] Provider process cleanup and independent worktree diffs verified.
- [x] Milestone 2A report updated.

## Milestone 3 implementation

Milestone 3 uses a deterministic rule-based Pydantic planner to transform natural-language objectives into validated task plans. The DAG is persisted with `tasks` and `task_dependencies`; cycles and unknown dependencies are rejected before execution.

The scheduler:

- evaluates dependency completion before readiness;
- orders ready tasks by descending priority and stable task ID;
- assigns providers through the existing provider registry abstraction, never inside the planner;
- uses `ProviderProcessManager` with `AGENTOS_MAX_GLOBAL_CONCURRENCY`, defaulting to two;
- persists task state transitions and execution checkpoints;
- supports pause, resume, cancel, retry and bounded automatic failure recovery.

Mock provider execution is the required automated test path. Real-provider smoke tests remain opt-in and do not change scheduler behavior or concurrency limits.

CLI cost guard: `agentos run` and `agentos tasks execute` use mock providers by default. Real execution requires both `--real` and an explicit provider, for example `agentos tasks execute --real --provider codex`.

## Milestone 4 implementation

Milestone 4 separates task planning, DAG scheduling, provider dispatch and Git workspace execution:

- `TaskDispatchService` deterministically selects enabled, authenticated, healthy providers within provider concurrency and active-session limits.
- CLI execution defaults to mock providers; real-provider execution requires explicit `--real --provider <type>` selection.
- Provider adapters remain behind `ProviderManager`; planner and scheduler code contain no provider-specific logic.
- Dispatch persists AgentOS sessions, provider sessions, turns, events and task checkpoints.
- ACP file-write permissions are deny-by-default; interactive real CLI runs can approve a single write only when its resolved path is inside the task worktree. Non-interactive runs deny by default.
- ACP notification queues and captured Codex turn events are capped at 128 entries and 8 KiB per event; when the ACP queue fills, its oldest buffered event is discarded and oversized payloads are reduced to a short preview.
- ACP adapters recover assistant output from streamed text events when the prompt response omits a response field.
- `WorkspaceService` creates task-ID worktrees on task-specific branches and preserves failed Git changes by checkpoint commit.
- Scheduler completion requires a provider dispatch result; mock execution is the standard automated path.
- An `implementer` task must produce a worktree diff before it can complete; a provider no-op is recorded as a non-retryable task failure to avoid false success and repeated provider cost.
- `tasks execute --real` enables discovered real-adapter execution; the opt-in real DAG test uses a disposable Git repository.

### Milestone 4 real acceptance evidence

- Provider: authenticated GitHub Copilot CLI 1.0.129, selected alone; global worker limit was 1 and retries were disabled for the smoke.
- DAG: Task A created `calculator.py`; dependent Task B created `test_calculator.py` in a separate task branch inheriting Task A's commit. The tests passed.
- Persisted state: both tasks completed in order; provider sessions, AgentOS turns, final outputs, execution events and two per-session workspace-scope approvals were written. The test closed and reopened SQLite before checking task state.
- Isolation: both task worktrees were preserved; the disposable repository remained on `main` and clean.
- Resource evidence: run duration 40.2 s; child-process peak RSS high-water 203,243,520 bytes. The smoke used one provider and made no concurrent provider calls.
- Antigravity 1.6.1 remains separately blocked for shell execution: its `AUTO` preset and sandbox are enabled, but the ACP provider issued an internal `run_command` denial without an ACP permission request. No global permission rules were changed.
- Codex 0.179.0 remains un-retried after exit 137. This confirms SIGKILL, but available Codex logs contain no OOM/SIGKILL evidence; cause remains undetermined.
- Two-real-provider concurrent DAG validation was not attempted: macOS reported roughly 6.2 GB swap in use and about 29% memory free. Concurrency remains at its existing default of two; no limit was increased.

Unknown quota remains informational and is never treated as unlimited. The single-provider real DAG acceptance gate is complete; multi-provider concurrency remains a documented limitation rather than an unverified claim.

## Milestone 5 implementation

Milestone 5 extends `WorkspaceService`, `TaskDispatchService`, and `ApprovalService` via `backend/app/workspaces/`:

- `ownership.py`: normalized file/directory/glob ownership with symlink/traversal/cross-project security, conflict detection, release, expiry, and transfer.
- `locks.py`: persistent SQLite read/write locks using `BEGIN IMMEDIATE` for atomic overlap-aware acquisition, heartbeat renewal, idempotent release, and evidence-backed stale recovery.
- `integration.py`: repository baseline checks (no blind `main` assumption), branch/worktree/diff inspection, dependency ancestry validation, sibling overlap checks, non-destructive `git merge-tree` conflict detection, and protected-branch merge gating (never auto-pushes).
- `verification.py`: executes real validation commands from `.agentos.json`, `pyproject.toml` `[tool.agentos.verification]`, or safe defaults, persisting exit codes, timing, and bounded output in `integration_checks`.
- `proposals.py`: durable 10-state proposal lifecycle integrated with `ApprovalService`; approval binds to `proposal_version` and SHA-256 `diff_hash`, and branch/diff drift invalidates stale approvals automatically.
- CLI: `workspaces` (`inspect`, `locks`, `ownership`), `tasks ownership`, and `integration` (`proposals`, `inspect`, `diff`, `approve`, `reject`, `apply`) via `python -m app`.

## Milestone 6 implementation

Milestone 6 adds an independent inference layer (`backend/app/inference/`) without forcing single-request models into coding-agent sessions:

- Providers: Ollama (official HTTP API via `httpx`), Groq (`groq.AsyncGroq`, lazy-imported), Gemini (`google.genai.Client`, lazy-imported). Optional SDKs live under `[project.optional-dependencies] inference`.
- Persistence: Alembic migration `e5f3a9b2c406` adds `model_profiles`, `worker_runs`, `rate_limit_events`, `routing_decisions`, and `model_usage_snapshots`.
- Routing & execution: 7 modes (`economy`, `balanced`, `quality`, `local`, `hosted`, `premium_escalation`, `manual`; default `balanced`), capability/context/memory/rate-limit/budget eligibility, weighted ranking, persisted explanations, bounded priority queue, `max_total_workers=2`, `paid_api_usage.enabled=False`, cooldown-aware fallback without blind 429 retries.
- Context & security: targeted context packets with file-hash & repo-summary caching, duplicate detection, and allowlisted tool execution reusing M5 `FileOwnershipManager` and `WorkspaceLockManager` (no arbitrary shell execution).
- CLI: `models` (`discover`, `status`, `inspect`), `inference` (`test`, `run`), `routing` (`status`, `mode`, `simulate`, `explain`), `queue`, `usage` (`providers`), and `providers configure groq|gemini|ollama`.

## Version 3.0 — Universal Free-Model Orchestration & Graph Memory

- **7 Inference Providers:** Ollama (verified live on `gemma3:1b`), Groq, Gemini, SambaNova, OpenRouter, Cloudflare Workers AI, and NVIDIA NIM behind a unified `InferenceProvider` interface with `authenticate_status()`, `get_model_info()`, `get_free_eligibility()`, and `get_quota()`.
- **Free Eligibility & Safety:** `EligibilityEngine` (9 states), `ModelHealthMonitor`, `TaskTier.L4` guard, and strict **`FREE_ONLY`** default (`paid_api_usage.free_only=True`, `enabled=False`).
- **Dual-Database Memory (`backend/app/memory/`):** Embedded **LadybugDB `0.23.1`** (`5.47 ms` 2-hop query, `41.16 MB` RSS delta) + incremental Python AST indexer + atomic `MarkdownMemoryStore` + native rule templates + lock-serialized `MemoryCoordinator` (secret-leak & hash-conflict guards) + SQLite `memory_outbox` + `SessionBootstrapEngine`.
- **MCP / CLI / TUI:** 21 typed MCP tools; `graph`, `memory`, `context`, `routing mode free-only`, `providers configure <sambanova|openrouter|cloudflare|nvidia_nim>`; TUI `/graph` and `/memory` (25 slash commands).
- **Migration & Verification:** Alembic `f6a4b1c3d507` verified on temp SQLite DBs (`backend/agentos.db` preserved at `c9d2a730f114`); `ruff check` passed; `72 passed, 2 skipped`; real Ollama `gemma3:1b` smoke passed (`2.72s`); Part 19 V3 E2E passed. See `docs/implementation/V3_COMPLETION_REPORT.md` and `docs/adr/0007-graph-memory-and-markdown-sync.md`.

## Milestones 7–10 & Final E2E Acceptance

- **M7 (`backend/app/delegation/`, `backend/app/mcp/`):** Parent-child task delegation with depth/child/duplicate/loop/identity guards and parent completion blocking; standards-compliant MCP JSON-RPC 2.0 `stdio` server exposing 14 typed tools (`python -m app mcp serve`, `mcp config <provider>`).
- **M8 (`backend/app/routing/`):** Dedicated `CodingAgentRouter` strictly separated from `InferenceRouter`, plus `ModelMetricsCollector` feeding historical reliability/latency into deterministic routing scores.
- **M9 (`backend/app/verification/`):** Pydantic-validated independent AI review, bounded correction loops (2 primary + 1 alt worker -> senior escalation), reusing M5 ownership/verification/proposal services. Fixed Python cache artifact (`__pycache__/`, `*.pyc`) filtering in `integration.py`.
- **M10 (`backend/app/tui/`):** Original Rich/Typer interactive terminal (`python -m app`) with status banner, 23 slash commands, multiline input, graceful `Ctrl+C`, and context compaction; all non-interactive commands preserved.
- **Verification:** `ruff check app` passed; `pytest -q` passed (`65 passed, 2 skipped`); real local Ollama `gemma3:1b` smoke passed (`4.92s`); Part J E2E acceptance test passed (`1.51s`). Machine-readable checkpoint persisted in `.agentos/implementation_state.json`.
- **Outstanding external/carry-forward items:** Groq/Gemini live API smoke tests (optional SDKs & API keys not configured), live cross-provider coding-agent message exchange, real cross-provider concurrency (8 GB RAM pressure), Codex sandbox `pytest` timeout (`> 60s`) and historical unexplained exit `137`, Copilot remaining quota (`UNKNOWN`) and shell (`BLOCKED_BY_POLICY`), and ACP cold-restart native resume (`UNSUPPORTED`, honestly handled via `context_reconstructed`).

## Phase 1 Final — Unified Senior Coding-Agent Foundation (2026-12-20)

- Unified contract (`SeniorAgentInterface` / `CodingAgentBackend` in `backend/app/providers/base.py`), 14 canonical `NormalizedAgentEventType` mappings (`backend/app/providers/events.py`), and explicit 16-capability `CodingAgentCapabilityMatrix` separated from provider health.
- Capability-aware `CodingAgentRouter` (`CodingTaskRequirement`) and provider-neutral `SessionService.continue_session()` (`native_resume` vs honest `context_reconstructed` via `SessionBootstrapEngine`).
- Verified individually on disposable repos (Codex `0.179.0` ChatGPT `go` PASS, Copilot `1.0.129` ACP PASS, Antigravity `1.6.1` MCP + ACP regression PASS) and sequentially cross-agent (`Codex → Antigravity → Copilot → VerificationRunner → M5 Proposal`, `unapproved_apply_blocked=true`).
- Test suite: `ruff check` passed; `pytest -q` → `89 passed, 2 skipped, 9 warnings in 16.03s`. See `SENIOR_AGENT_FOUNDATION_ACCEPTANCE.md`.
