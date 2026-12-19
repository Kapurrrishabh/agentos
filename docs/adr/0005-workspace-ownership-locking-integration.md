# ADR-005: Workspace Ownership, Locking, and Gated Git Integration

## Status

Accepted

## Context

Milestone 4 delivered task worktrees, task branch isolation, dependency branch inheritance, and failed-change checkpoint commits. However, multiple coding agents working concurrently on the same repository still lacked enforced file ownership boundaries, persistent atomic locking with safe stale recovery, verifiable command-evidence gates, and explicit diff-bound merge approval before modifying protected branches.

## Decision

Milestone 5 extends the existing `WorkspaceService`, `TaskDispatchService`, and `ApprovalService` with a cohesive `backend/app/workspaces/` package:

- **File Ownership (`ownership.py`):** Every path/glob claim is canonically validated against the project root to reject traversal (`..`), absolute-path escape, NUL bytes, symlink escape, and cross-project reuse. Multiple read-only claims are allowed; overlapping writers conflict; read/write overlaps conflict by default unless a coordination policy permits concurrent reads.
- **Persistent SQLite Locks (`locks.py`):** Locks live in SQLite (no Redis) with `BEGIN IMMEDIATE` write reservations for atomic overlap-aware acquisition across workers. Expired locks are never reclaimed solely by timestamp; recovery inspects task status, OS PID liveness, workspace state, heartbeat age, and checkpoints, persisting full audit evidence and a recovery checkpoint record.
- **Git Integration (`integration.py`):** Extends `WorkspaceService` with baseline commit verification (no blind assumption of `main`), branch/worktree status inspection, dependency branch checks, sibling overlap detection, and non-destructive merge conflict detection (`git merge-tree`).
- **Verification Evidence (`verification.py`):** Executes real configured commands (`.agentos.json` or `[tool.agentos.verification]` in `pyproject.toml`, or safe defaults when tests exist) and records command, working dir, exit code, duration, stdout/stderr (bounded at 64 KiB), and UTC timestamp in `integration_checks`. Agent-supplied fabricated pass claims are rejected.
- **Integration Proposals & Approval (`proposals.py`):** Persists the full proposal state machine (`CREATED` -> `VALIDATING` -> `CHECKS_FAILED` / `READY_FOR_REVIEW` -> `APPROVED` / `REJECTED` -> `MERGE_IN_PROGRESS` -> `MERGED` / `MERGE_FAILED` / `CANCELLED`). Approval binds to the exact `proposal_version` and SHA-256 `diff_hash` via `ApprovalService`. Any post-approval branch/diff drift invalidates the approval and requires re-review. Merging into protected branches (`main`, `master`, `default_branch`) requires explicit opt-in (`--allow-protected`) in addition to approval. Remote pushes are never performed automatically.

## Consequences

- Agents cannot concurrently claim overlapping writable scopes or bypass symlink/path-containment checks.
- Failed work remains preserved on task branches and unmerged after conflict or check failure.
- Main branch stays protected by default even after proposal creation and approval.
- The local-first, single-user, 8 GB RAM constraint is preserved (SQLite only, no Redis/Docker/PostgreSQL).
- Existing `TaskDispatchService`, `WorkspaceService`, and `DAGScheduler` APIs remain backward-compatible.
