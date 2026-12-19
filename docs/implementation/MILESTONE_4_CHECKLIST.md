# Milestone 4 Checklist

Status: complete for the message-bus implementation and the single-provider real DAG acceptance gate. See the report for the live cross-session messaging limitation.

- [x] Dedicated provider-independent task dispatch service added.
- [x] Deterministic provider eligibility checks enabled state, health and authentication.
- [x] Active sessions and provider concurrency limits are respected.
- [x] AgentOS sessions, provider sessions, turns and events are persisted.
- [x] Task workspaces use Git worktrees on task-specific branches.
- [x] Failed workspace changes can be checkpointed.
- [x] Retried work resumes the existing task workspace.
- [x] Scheduler dispatches READY tasks through the execution service.
- [x] Implementer no-op output is rejected without automatic retries.
- [x] ACP writes require one-time approval and are restricted to the assigned worktree.
- [x] ACP text chunks are retained as provider output when no final response field is supplied.
- [x] `tasks execute --real` CLI path added.
- [x] Mock provider dispatch and worktree tests pass.
- [x] Existing mock and scheduler tests pass.
- [x] Copilot assigned and executed a disposable-repository two-task DAG.
- [x] Real provider session ID and AgentOS turn identity persisted; Copilot ACP does not expose a provider-native turn ID.
- [x] Real provider events and final output persisted and verified after reopening SQLite.
- [x] Real code changes and tests preserved in isolated, dependent task worktrees; disposable main branch remained clean.
- [x] One-time Copilot write scope approvals were audited and limited to each exact task worktree; shell was denied.
- [x] No-op guard and failed-dependency scheduler termination are covered by mock tests.
- [ ] Two-real-provider concurrent DAG execution deferred due macOS memory pressure (approximately 6.2 GB swap in use during validation).
- [ ] Antigravity command permissions remain blocked by provider-internal run_command denial; global settings were not changed.
- [ ] Codex remains blocked after exit 137; cause is undetermined and it was not retried.
- [x] Message send validates sender, recipient and optional task belong to the requested project.
- [x] Provider-session delivery resumes the addressed session and sends a structured context packet.
- [x] Pending messages can be drained after restart with `sessions deliver-pending`.
- [x] Provider delivery failures persist their retry count and error; retries stop after the configured attempt limit.
- [x] Only the addressed session can acknowledge a delivered request.
- [x] Responses persist with a foreign-key link to the original request and are delivered without recursive replies.
- [x] Blocked recipients produce a persistent system audit notification and visible blocked message state.
- [x] Mock tests cover restart persistence, retry, recipient routing, acknowledgement and response delivery.
- [x] SQLite migration `c9d2a730f114` applied successfully using batch mode.
- [ ] A real provider-to-provider session message exchange has not been separately smoke-tested.
