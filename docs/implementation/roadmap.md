# AgentOS Implementation Roadmap

Last updated: 2026-12-19

This document is the carry-forward status source. The architecture and acceptance definitions remain in [AGENTOS_BUILD_SPEC.md](../AGENTOS_BUILD_SPEC.md); this file records implementation evidence, provider limitations and the next safe work item.

## Milestone Status

- **M0 - Environment discovery:** Partially complete. Environment and provider tooling were inspected. Live provider smoke tests, authentication and quota verification remain limited by provider availability and documented provider support.
- **M1 - Backend foundation:** Complete for the CLI-first backend, SQLite persistence, migrations, core records and provider contract.
- **M2 - Unified provider adapters:** Implemented. Real provider behavior remains uneven: Copilot passed the M4 disposable DAG run; Antigravity command execution is blocked by provider-internal denial; Codex exit 137 remains unexplained. Do not claim all real-provider smoke gates passed.
- **M3 - Task planner and scheduler:** Complete for deterministic planning and mock-provider DAG validation. The default global concurrency remains two; do not increase it without resource evidence.
- **M4 - Message bus and session communication:** Complete for the local implementation and the single-provider DAG gate. Durable queueing, recipient routing, bounded retries, acknowledgements, linked responses, context packets, project checks and blocked-delivery audit records are implemented. A live provider-to-provider message exchange has not been separately smoke-tested.
- **M5 - Workspace and Git management:** Partially implemented, not closed. Task worktrees, task branches, failed-change preservation, diff status inspection and dependency branch handoff exist. File ownership enforcement, workspace locks, test/diff review gates, integration proposals and explicit merge approvals still need implementation and acceptance tests.
- **M6 - Intelligent quota-aware routing:** Not started as a milestone. Existing provider health/capacity selection and truthful UNKNOWN quota reporting are foundations, not M6 completion.
- **M7 - Dashboard:** Not started. The project is currently CLI-first; README explicitly says there is no mandatory web dashboard.
- **M8 - Recovery, security and production readiness:** Not started as a complete milestone. Existing permission scoping, persistence and audit features are partial foundations; backup/restore, orphan recovery, idempotency and end-to-end closure remain to be verified.

## M4 Implementation Notes

- `MessageService.send` validates that both sessions and an optional task belong to the requested project.
- Delivery resumes the provider session belonging to the addressed session and sends a structured context packet.
- Pending messages survive SQLite reopen and can be drained with `sessions deliver-pending`.
- Provider failures persist an error and retry count; work returns to the pending queue until the attempt limit is reached.
- Only the addressed session may acknowledge a delivered request. A response row links to the original request and does not create recursive replies when delivered.
- A blocked recipient is not contacted. The message becomes blocked and a system audit record is written.
- Migration `c9d2a730f114` adds `reply_to_message_id` and `last_delivery_error`. It uses SQLite batch operations and is applied at the local database head.

## Verification Snapshot

- `ruff check app`: passed.
- Ruff on all files changed for M4, including its migration: passed.
- Default test suite: 33 passed, 1 opt-in real-provider test skipped.
- Focused message-bus tests: 3 passed.
- Alembic head: `c9d2a730f114`.
- `python -m app sessions --help`: passed; `deliver-pending` is registered.
- Prior opt-in Copilot DAG acceptance: 1 passed in 41.51 seconds; two dependent tasks, persisted sessions/turns/events/approvals, generated tests passed, child RSS high-water 203,243,520 bytes.
- The real-provider acceptance test was not rerun during the latest message-bus changes. Live cross-session message delivery remains unverified.

## Provider and Resource Constraints

- Antigravity 1.6.1 denied `run_command` internally without surfacing an ACP permission request. No global provider settings were changed.
- Codex exit 137 confirms SIGKILL only. There is no run-specific OOM evidence or peak-RSS measurement; Codex was not retried.
- Real cross-provider concurrency remains deferred. Approximately 6.2 GB swap use was observed during prior diagnostics; the accepted DAG gate used one provider and one worker.
- ACP and Codex event buffering are bounded. Keep provider execution opt-in and low-concurrency until resource behavior is understood.

## Workspace and Git State

- The current repository reports no commits on `main`, `origin/main` is gone, and project files appear untracked. This is not a verified clean committed baseline.
- Do not reset, clean, checkout, or delete worktrees to manufacture a clean status. Preserve the current workspace and establish the intended Git baseline with the owner before operations that require history or cleanup.
- The local Alembic database is at `c9d2a730f114`.
- The installed `.venv/bin/agentos` launcher failed to import `agentos_console` in this environment. The supported source entry point `python -m app` works; verify/reinstall the package entry point before relying on the installed launcher.

## Next Work

1. Establish the intended Git baseline without discarding the currently untracked workspace.
2. Continue with M5 only: enforce declared file ownership and workspace locks, then add an auditable integration proposal and explicit approval gate. Keep main protected; do not auto-merge.
3. Add focused M5 tests for overlapping ownership, lock recovery, preserved failures, diff/test evidence and rejected/approved integration proposals.
4. Revisit the live message-exchange smoke test only in a single-provider, low-resource run; do not combine it with a concurrency test.
5. Proceed to M6, M7 and M8 in order after M5 acceptance; do not mark a milestone complete from scaffolding alone.