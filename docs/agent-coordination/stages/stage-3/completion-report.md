# Stage 3 completion report (2026-12-22)

> **Reopened on 2026-12-22 after this report.** Later reviews found more, and the owner corrected the architecture. Current: `PLAN_OF_ACTIONS.md`, `FIXES_TO_PERFORM.md`. The numbers below belong to run `g6f`. `backend/agentos.db` has changed since; see `PROJECT_STATE.md`.

**State:** implemented; findings of all rounds so far fixed; accepted by reviewer B (round 5) and reviewer A (round 9). Author: Claude Code (AgentOS - Coder). HEAD `39acf93`, all work uncommitted in the working tree.

Scope: CON-12, 13, 17, 21, 23 (Gate 4, G1-12, G1-13), plus the Stage 0-2 defects proven in `reviews/all-stage-audit-2026-12-22.md`.

## What changed

| Area | Change | Main files |
|---|---|---|
| Permissions | Decided by protocol tool kind and every path in the request, never by title | `workforce/permissions.py` |
| Approvals | The approval row is re-read before a merge; the reviewed commit is merged; unverified changes need an explicit flag | `services/approval_service.py`, `workspaces/proposals.py` |
| Git | One wrapper: no repository hooks, clean environment, both sides of renames | `security/git.py` |
| Child processes | Each agent gets only its own variables; timeouts kill the process group | `providers/process.py`, `providers/discovery.py`, `providers/codex/adapter.py` |
| Agent transport | Full answers, dead-process detection, explicit turn status, live events | `providers/acp_client.py` |
| Usage | Structured token counts; UNKNOWN when none are reported | `models/provider.py` |
| Coding runs | Declared scope, run, checkpoint, proposal; Ctrl+C and outside cancels stop the agent | `services/coding_run_service.py` |
| Free model layer | Free models finish reading steps. Models of 7B or more also draft code, tests and docs. Security work stays with seniors. One senior turn covers a change with its tests and docs, and does a reading step itself if no free model can. | `services/delegated_step_service.py`, `services/companion_steps.py` |
| Delegation | Whole-prompt budget within the 8,192-token request limit, answers compared with the project's files, escalation reaches the parent | `delegation/` |
| Routing | Approved memory and context ceilings, ranking by parameter count and measured quality, opt-in 24 h capability probes | `inference/` |
| Research | Element-stack HTML extraction, quarantine of titles, authors and snippets, DNS off the event loop, two fetches at once | `research/` |
| Scheduler | One database session per task; cancelling one task leaves the others running | `core/dag_scheduler.py` |
| State | Worktrees, artifacts and saved workflows live in app data; cleanup keeps unmerged work | `services/workspace_service.py`, `workforce/` |
| MCP | `mcp issue` and `mcp revoke`; launch-time Keychain resolution; short-lived token per run | `mcp/auth.py`, `mcp/run_access.py` |
| Graph | Batched indexing (over 40 s to 0.9 s on this repository), deleted files pruned, 128 MiB memory cap | `memory/` |

## Decisions for the reviewer to judge

1. MCP launch authentication follows locked Decision 4: the server reads the secret from the Keychain. Stage 0R2 had required the client to present it, which no real client can do.
2. The delegation input budget default rose from 1500 to 6000 because the estimator now counts conservatively (bytes x 1.1) and covers the whole prompt.
3. A security remediation workflow was added; the existing security workflow only reviewed.
4. A coding turn may take 900 s instead of 120 s.

## Evidence

- Full suite, seven parallel shards, isolated homes, null keyring, no real agents: **1,612 passed, 2 skipped, 0 failed** (run `g6f`, against the installed wheel). The two skipped tests are the opt-in live ones.
- `ruff check app`: clean. `backend/agentos.db` sha256 `459a1cf7...c4458`, unchanged.
- Reviews: `reviews/stage-3-review-01.md`, `reviews/stage-3-review-02.md`.

## Not verified here

- Two Copilot turns have been run live (see `stages/stage-5/gate-6-evidence.md`). No hosted or local model has answered yet (Gate 7).
- The real Keychain has not been written to.
