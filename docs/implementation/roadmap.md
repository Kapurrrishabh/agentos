# AgentOS Implementation Roadmap

> **Since 24 December 2026** the roadmap of the owner for AgentOS 2.0 counts: [ROADMAP_2_0.md](../ROADMAP_2_0.md). The text below ends on 20 December and stays as history.

Last updated: 2026-12-20

This document is the carry-forward status source. The architecture and acceptance definitions remain in [AGENTOS_BUILD_SPEC.md](../AGENTOS_BUILD_SPEC.md); this file records implementation evidence, provider limitations and the next safe work item.

## Milestone Status

- **M0 - Environment discovery:** Partially complete. Environment and provider tooling were inspected. Live provider smoke tests, authentication and quota verification remain limited by provider availability and documented provider support.
- **M1 - Backend foundation:** Complete for the CLI-first backend, SQLite persistence, migrations, core records and provider contract.
- **M2 - Unified provider adapters:** Implemented. Real provider behavior remains uneven: Copilot passed the M4 disposable DAG run; Antigravity command execution is blocked by provider-internal denial; Codex exit 137 remains unexplained. Do not claim all real-provider smoke gates passed.
- **M3 - Task planner and scheduler:** Complete for deterministic planning and mock-provider DAG validation. The default global concurrency remains two; do not increase it without resource evidence.
- **M4 - Message bus and session communication:** Complete for the local implementation and the single-provider DAG gate. Durable queueing, recipient routing, bounded retries, acknowledgements, linked responses, context packets, project checks and blocked-delivery audit records are implemented. A live provider-to-provider message exchange has not been separately smoke-tested.
- **M5 - Workspace and Git management:** Complete for local enforcement and disposable-repository acceptance. File ownership (`ownership.py`), atomic SQLite workspace locks with safe stale recovery (`locks.py`), Git baseline/diff/conflict inspection (`integration.py`), real command verification gates (`verification.py`), durable integration proposals with all 10 states and diff-hash approval invalidation (`proposals.py`), protected-branch enforcement, Alembic migration `d4e2f8a1b305`, and CLI commands (`workspaces`, `tasks ownership`, `integration`) are implemented and tested. See [MILESTONE_5_REPORT.md](MILESTONE_5_REPORT.md) and [ADR-005](../adr/0005-workspace-ownership-locking-integration.md).
- **M6 - Intelligent quota-aware routing & inference worker pool:** Complete for local architecture and Ollama real smoke verification. Two-category provider separation preserved; independent `backend/app/inference/` package adds Ollama (HTTP API), Groq (`AsyncGroq`), and Gemini (`google-genai`) adapters, dynamic model/capability registry, rate-limit/cooldown tracking, budget enforcement (`paid_api_usage.enabled=False`), targeted context caching, permission-controlled tool execution reusing M5 ownership/locks, deterministic 7-mode router with persisted explanations, bounded worker pool & queue, Alembic migration `e5f3a9b2c406`, and CLI commands (`models`, `inference`, `routing`, `queue`, `usage`, `providers configure`). Real local Ollama `gemma3:1b` smoke passed in 4.92s. Groq and Gemini live smoke tests await optional SDK install and local API keys. See [MILESTONE_6_REPORT.md](MILESTONE_6_REPORT.md) and [ADR-006](../adr/0006-inference-pool-and-routing.md).
- **M7 - Hierarchical delegation & MCP server:** Complete. `backend/app/delegation/service.py` enforces depth/child/duplicate/loop/identity guards and parent completion blocking. `backend/app/mcp/server.py` exposes 14 typed MCP JSON-RPC 2.0 stdio tools (`python -m app mcp serve` / `mcp config <provider>`). Live senior-agent-to-worker MCP call remains opt-in. See [MILESTONES_7_10_REPORT.md](MILESTONES_7_10_REPORT.md).
- **M8 - Separate coding-agent router & adaptive metrics:** Complete. `backend/app/routing/coding_agent_router.py` separates coding-agent selection from inference routing, and `metrics.py` feeds deterministic historical reliability/latency into `InferenceRouter`. See [MILESTONES_7_10_REPORT.md](MILESTONES_7_10_REPORT.md).
- **M9 - Verification & bounded self-correction:** Complete. `backend/app/verification/` adds Pydantic-validated independent review, bounded correction loops (2 primary + 1 alt worker -> senior escalation), and Python cache artifact filtering in `integration.py`. See [MILESTONES_7_10_REPORT.md](MILESTONES_7_10_REPORT.md).
- **M10 - Original interactive terminal:** Complete. Bare `python -m app` launches `backend/app/tui/shell.py` (`AgentOSTerminal`) with status banner, multiline input, graceful `Ctrl+C`, context compaction, and 23 slash commands while preserving all non-interactive Typer commands. See [MILESTONES_7_10_REPORT.md](MILESTONES_7_10_REPORT.md).
- **V3 - Universal Free-Model Orchestration & Graph Memory:** Complete. Added 4 new inference providers (SambaNova, OpenRouter, Cloudflare Workers AI, NVIDIA NIM -> 7 total), evidence-based `EligibilityEngine` (9 states) with strict `FREE_ONLY` default, `ModelHealthMonitor`, `TaskTier.L4` guard, validated embedded **LadybugDB 0.23.1** (`5.47 ms` 2-hop query, `41.16 MB` RSS delta), incremental Python AST indexer, atomic `MarkdownMemoryStore` + native rule templates (`AGENTS.md`, `GEMINI.md`, `.github/copilot-instructions.md`), serialized `MemoryCoordinator` with secret-leak/conflict guards & SQLite `memory_outbox`, `SessionBootstrapEngine`, 21 typed MCP tools, Alembic migration `f6a4b1c3d507`, CLI (`graph`, `memory`, `context`, `routing mode free-only`), and TUI (`/graph`, `/memory`). See [V3_COMPLETION_REPORT.md](V3_COMPLETION_REPORT.md) and [ADR-007](../adr/0007-graph-memory-and-markdown-sync.md).
- **Phase 1 Final — Unified Senior Coding-Agent Foundation (2026-12-20):** Complete (see [SENIOR_AGENT_FOUNDATION_ACCEPTANCE.md](../../SENIOR_AGENT_FOUNDATION_ACCEPTANCE.md)). Refined unified `AgentProvider` (`SeniorAgentInterface` / `CodingAgentBackend`), added all 14 `NormalizedAgentEventType` mappings (`events.py`), explicit 16-capability `CodingAgentCapabilityMatrix` separated from health, capability-aware `CodingAgentRouter` (`CodingTaskRequirement`), and `SessionService.continue_session()` (`native_resume` vs honest `context_reconstructed`). Verified **Codex 1C PASS** (`ChatGPT go`, zero API key, 3 files modified, `pytest` exit `0`, `140.56 MB` RSS, no exit `137`), **Copilot 1D PASS** (`1.0.129`, 3 files modified, `pytest` exit `0`, shell `BLOCKED_BY_POLICY`, quota `UNKNOWN`), **Antigravity 1E regression PASS** (live MCP + ACP), and **sequential cross-agent 1H PASS** (`Codex → Antigravity → Copilot → VerificationRunner → M5 Proposal 60a6fe6e-...`, unapproved apply blocked, `219.22 MB` RSS).

## M4 Implementation Notes

- `MessageService.send` validates that both sessions and an optional task belong to the requested project.
- Delivery resumes the provider session belonging to the addressed session and sends a structured context packet.
- Pending messages survive SQLite reopen and can be drained with `sessions deliver-pending`.
- Provider failures persist an error and retry count; work returns to the pending queue until the attempt limit is reached.
- Only the addressed session may acknowledge a delivered request. A response row links to the original request and does not create recursive replies when delivered.
- A blocked recipient is not contacted. The message becomes blocked and a system audit record is written.
- Migration `c9d2a730f114` adds `reply_to_message_id` and `last_delivery_error`. It uses SQLite batch operations and is applied at the local database head.

## Verification Snapshot

- `ruff check app`: passed (including migrations `d4e2f8a1b305`, `e5f3a9b2c406`, `f6a4b1c3d507`).
- Default test suite: 89 passed, 2 opt-in real tests skipped (M4 Copilot DAG and M6 Ollama `gemma3:1b`).
- Reproducible wheel build & fresh-venv install: `agentos-0.1.0-py3-none-any.whl` (`112` files, zero `app/tests/`/`.db`/`.lbdb`), verified `agentos --help` and `python -m app --help` from `backend/`, repo root, and `/tmp`.
- Opt-in M6 real local Ollama `gemma3:1b` smoke test: passed (live `READY` `20` `OBSERVED` tokens; E2E MCP stdio delegation `372` `OBSERVED` tokens; `keep_alive=0` verified `/api/ps` empty).
- LadybugDB `0.23.1` ARM64 Python 3.13.9 real-project index: 161 files, `1162` nodes / `1665` edges (`1163` / `1666` after outbox `Decision` sync), reopen persistence and incremental skip (159/161) verified.
- Local `backend/agentos.db` revision: **`f6a4b1c3d507 (head)`** (30 tables, `integrity_check=ok`; WAL-consistent backup at `backend/agentos.db.bak.20261219T172136Z`).
- CLI `--help` checks: `graph`, `memory`, `context`, `mcp`, `models`, `inference`, `routing`, `usage`, `workspaces`, `integration`, `sessions`, `tasks` all passed.
- Phase C single-provider disposable-repo probes (2026-12-20):
  - **Antigravity ACP (`1.6.1`):** Auth OK, file write PASS, surfaced `run_command` ACP permission callback (cancelled by deny-by-default resolver), attached resume PASS / cold-restart resume FAIL, exit `0`, `217.59 MB` max RSS.
  - **Codex SDK (`0.179.0`, not ACP):** Auth OK, file write PASS, `thread_resume` PASS, completed in `11s` / `137.42 MB` max RSS (previous exit `137` did not reproduce), **bug found**: `CodexSDKProvider.send_message()` returns `output=""` and `usage_value=null` because it misses `item/agentMessage/delta` and `thread/tokenUsage/updated`.
  - **Copilot ACP (`1.0.129`):** Auth OK, file write PASS (M4 DAG + Phase C probe), shell intentionally denied (`--deny-tool=shell`), attached resume PASS / cold-restart resume FAIL, exit `0`, `203.92 MB` max RSS.

## Provider and Resource Constraints

- Antigravity 1.6.1 denied `run_command` internally without surfacing an ACP permission request. No global provider settings were changed.
- Codex exit 137 confirms SIGKILL only. There is no run-specific OOM evidence or peak-RSS measurement; Codex was not retried.
- Real cross-provider concurrency remains deferred. Approximately 6.2 GB swap use was observed during prior diagnostics; the accepted DAG gate used one provider and one worker.
- ACP and Codex event buffering are bounded. Keep provider execution opt-in and low-concurrency until resource behavior is understood.

## Workspace and Git State

- `main` is at commit `391973a [origin/main] Complete AgentOS V3 operational acceptance checkpoint` (`origin`: `https://github.com/Kapurrrishabh/agentos.git`). Phase A–D hardening changes remain uncommitted locally (no push performed). An untracked `Desktop/` directory remains untouched.
- Do not reset, clean, checkout, or delete worktrees to manufacture a clean status. Preserve the current workspace.
- Local `backend/agentos.db` is migrated to `f6a4b1c3d507 (head)`; recoverable backup is preserved at `backend/agentos.db.bak.20261219T172136Z`.
- Installed `backend/.venv/bin/agentos` is now a clean, unmodified wheel console script (reproducible in a fresh venv; no `.pth` or `sitecustomize.py` required). Both `agentos` and `python -m app` work from any directory.

## Phase 2: Universal Provider Onboarding & Secure Credential Management (2026-12-20)

- **Status:** COMPLETE (`PROVIDER_ONBOARDING_ACCEPTANCE.md`)
- Added `keyring>=25,<26` (`keyring-25.7.0`), verified active backend is `keyring.backends.macOS.Keyring` (priority `5`); insecure/plaintext backends are rejected with `SecureBackendError`.
- Added metadata-only `ProviderCredential` table and Alembic migration **`a7b5c2d4e608 (head)`** (31 tables, `integrity_check=ok`; backups at `backend/agentos.db.bak.20261219T172136Z` and `backend/agentos.db.bak.20261220T130751Z`).
- Implemented `backend/app/credentials/` (`security.py`, `manager.py`, `registry.py`, `onboarding.py`), wired optional `CredentialManager` into `backend/app/inference/discovery.py`, and added CLI commands: `setup`, `connect`, `disconnect`, `providers list|test|inspect`, `credentials status`, and upgraded `doctor`.
- Created docs under `docs/setup/` (`PROVIDER_ONBOARDING.md`, `CREDENTIAL_SECURITY.md`, `FREE_ONLY_POLICY.md`, `PROVIDER_CAPABILITIES.md`).
- Verification: `ruff check` → `All checks passed!`, `pytest -q` → `100 passed, 2 skipped, 12 warnings in 15.26s`, wheel `agentos-0.1.0-py3-none-any.whl` (`220,735` bytes) verified in fresh venv from `backend/`, repo root, and `/tmp`, reinstalled into `backend/.venv`.
- Live read-only checks: Antigravity/Codex/Copilot native auth `Authenticated`, Ollama `Healthy` (`FREE_VERIFIED`), hosted inference and research providers honestly `Not configured` (research execution deferred to Phase 3).

## Phase 3: Universal Tool Fabric, Research, Reasoning & Delegation (2026-12-20)

- **Status:** COMPLETE (`UNIVERSAL_TOOLING_ACCEPTANCE.md`)
- Implemented `backend/app/tools/` (`ToolRegistry`, `ToolPolicyEngine`, `ToolExecutionService`, `ToolBroker` Paths A/B/C, `CodeIntelligenceService` over LadybugDB, `SharedDevToolService` with M5 path guards, `mcp_bridge.py` preserving all 21 Antigravity MCP tools).
- Implemented `backend/app/research/` (`TavilySearchProvider`, `BraveSearchProvider`, `ExaSearchProvider`, `WebSearchService`, SSRF/prompt-injection-hardened `PageRetriever`, `ResearchEngine`, `register_research_tools`).
- Implemented `backend/app/orchestration/` (`QUICK`/`BALANCED`/`DEEP`/`MAXIMUM` reasoning profiles, 9-role `IntelligentTaskAllocator`, `SeniorContextPackager`, `ResourceOptimizer`, `Phase3ServiceFacade`).
- Docs created under `docs/tools/` (5 files) and `docs/orchestration/` (3 files).
- Verification: `ruff check` → `All checks passed!`, `pytest -q` → `112 passed, 2 skipped in 18.25s` (0 warnings), wheel `agentos-0.1.0-py3-none-any.whl` (`257,037` bytes) reinstalled in `backend/.venv`, live DB untouched read-only at `a7b5c2d4e608` (31 tables, `ok`).

## Phase 4: Native Multi-Agent Coding Workspace (2026-12-20)

- **Status:** COMPLETE (`AGENTOS_NATIVE_WORKSPACE_ACCEPTANCE.md`)
- Implemented `backend/app/workforce/` (`PermissionGuard` with `READ_ONLY`/`PLAN`/`ASK`/`AUTO_EDIT`, `AdaptiveResourceManager`, 12-role `WorkforceManager`, `ParallelWorkforceRunner`, 8-template `WorkflowEngine` + approval-gated custom workflows, `ChiefOrchestrator`).
- Upgraded `backend/app/tui/shell.py` (36 slash commands, multiline input, workforce/reasoning/permission/workflow commands) and `backend/app/cli.py` (`--project`, `agentos tools list|inspect`).
- Created 10 docs under `docs/cli/` and `docs/workforce/`, updated root `README.md`.
- Verification: `ruff check` → `All checks passed!`, `pytest -q` → `120 passed, 2 skipped in 20.03s` (0 warnings), wheel `agentos-0.1.0-py3-none-any.whl` (`278,554` bytes) reinstalled in `backend/.venv`, real local Ollama `gemma3:1b` disposable-repo E2E + `pytest` + approval gate verified.

## Next Work

1. Optionally connect hosted inference and search providers via `agentos connect <provider>` under `FREE_ONLY`.
2. Optionally evaluate real concurrent multi-provider execution if running on > 8 GB RAM hardware.
3. Optionally create a Git commit checkpoint when ready.