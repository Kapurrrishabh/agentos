# ADR-004: Provider-Aware Dispatch and Task Worktrees

## Status

Accepted. The single-provider real DAG acceptance gate passed with Copilot; cross-provider concurrency remains deferred under local memory pressure.

## Context

Milestone 3 established deterministic DAG scheduling. Milestone 4 must connect that scheduler to real provider adapters without leaking provider-specific behavior into planning or scheduling.

## Decision

- A dedicated `TaskDispatchService` owns eligibility, session creation/resume, turn tracking and provider event persistence.
- The DAG scheduler only owns graph readiness and task state transitions.
- Provider adapters remain provider-specific and are accessed through `ProviderManager`.
- Eligibility is deterministic: enabled, authenticated, healthy, capacity available and workspace-compatible.
- Unknown quota is informational only.
- Every writing task receives a task-ID worktree and task-ID branch.
- Failed changes are checkpointed in the task worktree before retry or reassignment.
- Provider event memory is bounded to 128 buffered/captured events per transport/turn and 8 KiB per event; overflow may drop older progress notifications or truncate oversized payloads.
- ACP tool permissions remain denied by default; an interactive approval callback can grant only one-time file writes whose resolved path stays inside the assigned worktree.
- The global default remains two concurrent executions.

## Completion consequence

Mock tests validate integration boundaries; the opt-in Copilot disposable DAG provides real execution evidence. Antigravity and Codex limitations are tracked separately and do not imply their providers passed this DAG test.
