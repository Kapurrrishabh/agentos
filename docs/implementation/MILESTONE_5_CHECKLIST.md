# Milestone 5 Checklist

Status: Complete for workspace ownership, persistent locking, Git integration, verification gates, integration proposals, diff-bound approvals, protected-branch enforcement, CLI commands, and automated tests in disposable repositories.

- [x] Repository and Git state audited read-only before editing.
- [x] Existing `WorkspaceService`, `TaskDispatchService`, `DAGScheduler`, and `ApprovalService` preserved and extended.
- [x] Alembic migration `d4e2f8a1b305` added with FKs, indexes, UTC timestamps, and verified upgrade/downgrade on a temporary SQLite database.
- [x] Existing `backend/agentos.db` preserved unmodified.
- [x] File ownership manager implemented (`file`, `directory`, `glob`, `read`/`write`, expiry, release, transfer, inspection, conflict detection).
- [x] Canonical path normalization blocks `..` traversal, absolute escape, NUL bytes, symlink escape, and cross-project reuse/transfer.
- [x] Ownership rules enforce multiple readers, exclusive writers, nested directory conflicts, and default read/write isolation.
- [x] `TaskDispatchService._resolve_permission` enforces active workspace ownership and preserves `file_ownership_json` metadata.
- [x] Persistent SQLite workspace lock manager implemented (no Redis) with atomic `BEGIN IMMEDIATE` acquisition.
- [x] Concurrent exclusive write contention, shared reads, read/write conflicts, renewal, timeout, and idempotent duplicate release tested.
- [x] Safe stale lock recovery inspects task state, PID liveness, workspace status, heartbeat, and checkpoints, recording audit evidence and recovery checkpoints.
- [x] SQLite reopen persistence verified for locks, proposals, checks, and audit records.
- [x] Git integration manager verifies baseline commit history (no blind `main` assumption), inspects branch/worktree/diff status, validates dependency branches, detects sibling overlaps, and runs non-destructive merge conflict checks.
- [x] Verification evidence runner executes real configured commands and records command, cwd, exit code, duration, bounded stdout/stderr, status, and timestamp in `integration_checks`.
- [x] Integration proposal state machine persists all 10 required states and transitions.
- [x] Proposal approval integrates `ApprovalService` and binds to exact `proposal_version` + SHA-256 `diff_hash`.
- [x] Diff-hash drift after approval automatically invalidates approval and requires re-review.
- [x] Protected branch enforcement blocks merging into `main`/`master`/`default_branch` unless explicitly opted in with `--allow-protected` on an approved proposal.
- [x] Failed work remains preserved on task branches; no automatic merges or remote pushes occur.
- [x] CLI commands added: `workspaces` (`inspect`, `locks`, `ownership`), `tasks ownership`, `integration` (`proposals`, `inspect`, `diff`, `approve`, `reject`, `apply`).
- [x] Full test suite passes (`50 passed, 1 skipped`).
- [x] Ruff passes cleanly on `app` and the new migration.
- [x] ADR-005, spec reconciliation, roadmap, and M5 report updated.

## Carry-Forward Limitations (Not Changed in M5)

- [ ] Live provider-to-provider message exchange has not been separately smoke-tested.
- [ ] Real cross-provider concurrent DAG execution remains deferred due to macOS 8 GB RAM pressure.
- [ ] Antigravity 1.6.1 internal `run_command` denial remains documented.
- [ ] Codex exit 137 remains unexplained and un-retried.
- [ ] Installed `.venv/bin/agentos` launcher import issue remains unresolved; use `python -m app`.
