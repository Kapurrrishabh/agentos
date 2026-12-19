# Milestone 4 Report

## Status

Complete for the documented single-provider real DAG acceptance gate and the M4 message-bus implementation. Copilot executed and verified the real dependent-task workflow described below. Message routing, retries, acknowledgements and reply linkage pass focused mock-provider tests. A real provider-to-provider message exchange has not been separately smoke-tested. Real cross-provider concurrency remains deferred because of observed local memory pressure.

## Implemented

- Added `TaskDispatchService` with deterministic eligibility and provider-independent task dispatch.
- Added provider session, provider turn, event and checkpoint persistence.
- Added `WorkspaceService` for task-ID Git worktrees and branch isolation.
- Added failed-change checkpoint commits and existing-workspace reuse.
- Added timeout and cancellation handling to provider dispatch.
- Added deny-by-default ACP approval callbacks with one-time, path-contained write approval and persisted approval audit records.
- ACP adapters now use streamed assistant text when the prompt result omits a final response field.
- Capped ACP event buffering and Codex per-turn event capture at 128 entries and 8 KiB per event to limit memory growth; ACP drops the oldest buffered event on overflow and oversized payloads are reduced to previews.
- Connected `DAGScheduler` to dispatch for default execution while retaining injectable executors for mock tests.
- Rejects implementer completions with no worktree diff as a non-retryable task failure, preserving provider result records without false task completion or duplicate provider spend.
- Added `tasks execute --real`, task workspace/provider inspection and provider-session/turn inspection.
- Added an opt-in disposable-repository real-provider test.
- Added per-session Copilot write scoping: exact task worktree writes allowed only after an audited explicit scope approval; shell commands denied and temp-directory access disabled.
- Added successful-change commits on task branches and dependency branch propagation into dependent worktrees.
- Added provider-check timeouts, per-run retry control, and scheduler termination when failed tasks leave descendants blocked.

## Mock validation

- 30 tests pass in the default suite.
- One real-provider test is skipped until `AGENTOS_REAL_M4_TEST=1`.
- Mock dispatch verifies session, turn, event and worktree persistence.
- Worktree tests verify task branches and failed-change checkpoint commits.

## Completion gate

Copilot CLI 1.0.129 passed the opt-in two-task disposable DAG test with one active provider, zero retries and a 20-second per-task timeout. Task A created `calculator.py`; Task B waited for A and created `test_calculator.py` in a separate dependent branch. The generated pytest suite passed. Both tasks, sessions, AgentOS turns, final outputs, execution events, approvals and completed workspaces were persisted and verified after closing/reopening SQLite. The main branch remained clean. Runtime was 40.2 seconds with a child-process RSS high-water of 203,243,520 bytes; no AgentOS Copilot process remained after completion.

Copilot ACP does not expose a provider-native turn ID in this run; AgentOS's own turn ID and status are persisted.

## Message Bus Closure

- Messages are restricted to sender, recipient and task records in the same project.
- Pending requests are persisted and can be drained after restart with `sessions deliver-pending`.
- Delivery resumes the provider session mapped to the recipient and passes a structured message context packet.
- Delivery errors and retry counts persist. Failed attempts return to the pending queue until the configured limit is reached.
- Only the addressed session can acknowledge a delivered message. The response is stored as a separate message linked by `reply_to_message_id`.
- Response messages are delivered without creating another response, preventing recursive queue growth.
- Blocked recipients leave a blocked message state and a system audit record.
- Migration `c9d2a730f114` adds the reply link and delivery error field with SQLite batch operations. It was applied successfully to the local database.
- Focused message tests and the complete default suite pass. The live Copilot DAG gate above validates provider-backed task execution, but live cross-session message delivery remains unverified.

Antigravity diagnosis: `agy` is 1.6.1. The requested `~/.gemini/antigravity-cli/settings.json` is absent; the active `~/.gemini/config/config.json` reports `AGENT_PERMISSION_PRESET_AUTO`, `CASCADE_COMMANDS_AUTO_EXECUTION_AUTO`, terminal sandbox enabled, and non-workspace file access set to Ask. No explicit allow/deny/ask rules were found and no global settings were changed. ACP `cwd` was the exact task worktree. The provider trace shows the internal `run_command` operation was denied by host policy and did not generate an ACP permission request for AgentOS. Official docs state CLI Deny > Ask > Allow and that ACP follows CLI permission rules. Antigravity remains blocked for this execution class.

Codex diagnosis: exit 137 confirms SIGKILL, but does not identify its cause. Codex's local log database had no OOM/SIGKILL indicators; no run-specific peak RSS was available, and macOS unified-log inspection did not finish within the diagnostic limit. Codex was not retried. The process termination cause remains unknown, not classified as OOM.

Two-real-provider concurrency was deferred with approximately 6.2 GB swap in use and about 29% memory free. No concurrency increase was made. Copilot's successful run remained single-provider; the idle VS Code Copilot runtime is not counted as an AgentOS task process.
