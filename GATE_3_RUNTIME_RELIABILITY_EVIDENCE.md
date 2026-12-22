# Production Roadmap Stage 2 — Gate 3 Runtime Reliability Evidence

**Status:** **ACCEPTED** by existing Reviewer for G3-01 through G3-09; not production-readiness acceptance.

## Scope

Gate 3 checks G3-01 through G3-09: concurrent DB isolation; DAG ordering/cancellation/recovery; stable worker identity and `/resume`; generated state outside repositories; merge retry/completion; worktree cleanup/root guard; macOS memory probe/backpressure; outbox/locks/message reliability; structured redacted logs and `logs --follow`.

## Implementation areas

- `backend/app/database/session.py`: short-lived session scope, per-session engine lifecycle and restrictive SQLite permissions.
- `backend/app/core/dag_scheduler.py`, `backend/app/workforce/parallel.py`, `backend/app/workforce/manager.py`, `backend/app/core/task_state.py`: concurrency, cancellation/recovery and worker state.
- `backend/app/workspaces/locks.py`, `backend/app/workspaces/integration.py`, `backend/app/workspaces/proposals.py`, `backend/app/services/workspace_service.py`: lock transaction ownership, merge lifecycle and safe worktree cleanup.
- `backend/app/memory/coordinator.py`, `backend/app/services/message_service.py`: durable outbox replay, atomic transaction boundaries, delivery claims.
- `backend/app/workforce/resources.py`: asynchronous `vm_stat` probe, page-size parsing and explicit resource backpressure.
- `backend/app/observability/logger.py`, `backend/app/cli.py`, `backend/app/tui/shell.py`: redacted rotating JSONL logs and follow mode.
- New behavioral coverage: `backend/app/tests/test_stage2_gate3_reliability.py` (32 tests).

## Verification

- Gate 3 focused suite: `PYTHONDONTWRITEBYTECODE=1 AGENTOS_HOME=/tmp/agentos-gate3-recovery backend/.venv/bin/pytest backend/app/tests/test_stage2_gate3_reliability.py -q -p no:cacheprovider --basetemp=/tmp/agentos-gate3-recovery-tmp` → **32 passed in 9.18s**.
- Full suite: `PYTHONDONTWRITEBYTECODE=1 AGENTOS_HOME=/tmp/agentos-gate3-full-r2 backend/.venv/bin/pytest backend/app/tests -q -p no:cacheprovider --basetemp=/tmp/agentos-gate3-full-r2-tmp` → **584 passed, 2 skipped in 106.46s**. Skips: opt-in live M4 provider and M6 Ollama tests.
- After reviewer remediation, focused planner/scheduler + Gate 3 tests → **40 passed in 8.51s**; full suite → **586 passed, 2 skipped in 108.69s**.
- `ruff check backend/app` → all checks passed.
- `git diff --check` → passed.
- Live DB read-only SHA-256: `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` (matches prior baseline); SQLite read-only checks: integrity `ok`, revision `a7b5c2d4e608`, 31 tables.
- Live `vm_stat` probe was reported in the prior Stage 2 run; this cycle did not repeat it.

## Regression found and fixed during full-suite run

`test_heartbeat_renewal_and_safe_stale_recovery` found SQLite-returned naive timestamps compared with UTC-aware timestamps. `WorkspaceLockManager` now normalizes persisted lock timestamps to UTC-aware values after refresh. The test exposed an additional stale call to `_begin_immediate()` in `reclaim_stale`; it now preserves caller-owned transactions with conditional flush/commit/rollback.

## Reviewer boundary

The existing Reviewer authorized Gate 3 work after accepting Gate 1 B18R1, but has not accepted Gate 3. Gate 4/Stage 3 and later work remains blocked until explicit Gate 3 acceptance.

Reviewer findings and remediation are preserved in `docs/agent-coordination/reviews/gate-3-review-01.md`; final acceptance is in `docs/agent-coordination/reviews/gate-3-review-03.md`.

