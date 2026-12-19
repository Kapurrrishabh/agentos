# AgentOS Implementation Roadmap

Last updated: 2026-12-19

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
- **Final Part J / Part 19 E2E Acceptance:** Passed (`test_final_e2e_acceptance.py` and `test_v3_final_e2e.py`) on disposable Git repositories. Machine-readable checkpoint maintained at `.agentos/implementation_state.json`.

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
- Default test suite: 72 passed, 2 opt-in real tests skipped (M4 Copilot DAG and M6 Ollama `gemma3:1b`).
- Opt-in M6 real local Ollama `gemma3:1b` smoke test: 1 passed in 2.72s (zero downloads, non-zero observed tokens, `keep_alive=0` unload).
- LadybugDB `0.23.1` ARM64 Python 3.13.9 probe: 100-node 2-hop query `5.47 ms`, RSS delta `41.16 MB`, reopen verified.
- Latest migration revision: `f6a4b1c3d507` (verified upgrade/downgrade/re-upgrade on a temporary SQLite DB). Local `backend/agentos.db` remains preserved at `c9d2a730f114` until upgraded explicitly.
- CLI `--help` checks: `graph`, `memory`, `context`, `mcp`, `models`, `inference`, `routing`, `usage`, `workspaces`, `integration`, `sessions`, `tasks` all passed.
- Prior opt-in Copilot DAG acceptance: 1 passed in 41.51 seconds; two dependent tasks, persisted sessions/turns/events/approvals, generated tests passed, child RSS high-water 203,243,520 bytes.
- The real-provider acceptance test was not rerun during the latest message-bus changes. Live cross-session message delivery remains unverified.

## Provider and Resource Constraints

- Antigravity 1.6.1 denied `run_command` internally without surfacing an ACP permission request. No global provider settings were changed.
- Codex exit 137 confirms SIGKILL only. There is no run-specific OOM evidence or peak-RSS measurement; Codex was not retried.
- Real cross-provider concurrency remains deferred. Approximately 6.2 GB swap use was observed during prior diagnostics; the accepted DAG gate used one provider and one worker.
- ACP and Codex event buffering are bounded. Keep provider execution opt-in and low-concurrency until resource behavior is understood.

## Workspace and Git State

- Observed during M5: `main` is initialized at commit `81024a3 [origin/main] Initialize AgentOS project baseline` (`origin`: `https://github.com/Kapurrrishabh/agentos.git`). An untracked `Desktop/` directory was left untouched. (Historical note: prior M4 reports observed an untracked workspace without commits on `main`.)
- Do not reset, clean, checkout, or delete worktrees to manufacture a clean status. Preserve the current workspace.
- The local `backend/agentos.db` remains preserved at `c9d2a730f114`; migration `d4e2f8a1b305` is ready and verified on temporary databases.
- The installed `.venv/bin/agentos` launcher failed to import `agentos_console` in this environment. The supported source entry point `python -m app` works; verify/reinstall the package entry point before relying on the installed launcher.

## Next Work

1. Optionally run `cd backend && .venv/bin/alembic upgrade head` when ready to migrate the local `backend/agentos.db` from `c9d2a730f114` to `e5f3a9b2c406`.
2. Optionally install hosted inference SDKs (`pip install -e '.[inference]'`) and configure `GROQ_API_KEY` / `GEMINI_API_KEY` locally for hosted smoke tests.
3. Proceed to **M7 — Hierarchical delegation & AgentOS MCP server** (or dashboard/TUI roadmap sequencing per updated spec).
4. Revisit the live message-exchange smoke test only in a single-provider, low-resource run; do not combine it with a concurrency test.