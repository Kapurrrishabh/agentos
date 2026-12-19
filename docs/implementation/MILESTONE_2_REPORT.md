# Milestone 2 / 2A Implementation Report

## Status

Milestone 2 adapters and Milestone 2A real-provider validation are complete. Milestone 3 has not started.

## Implemented

- Shared ACP stdio subprocess transport.
- Antigravity, Copilot and Codex adapters.
- Persistent provider turn and approval identity.
- Provider discovery and opt-in real smoke commands.
- ACP safe-denial and CLI-mediated approval workflow.
- Truthful UNKNOWN quota handling.
- Two-worker default CPU/concurrency limit.

## Provider evidence

- Antigravity: 1.6.1, authenticated Google OAuth, ACP and usage verified.
- Copilot: 1.0.129, authenticated, ACP session and prompt verified.
- Codex: 0.179.0 CLI/SDK, authenticated ChatGPT plan `go`, thread and turn verified.

## Concurrent evidence

Three providers ran concurrently in separate disposable Git worktrees. Copilot, Antigravity and Codex produced independent session/thread IDs, completed turns and clean diffs. Provider processes were terminated.

## Validation

- Tests: 14 passed.
- Ruff: all checks passed.
- Migration head: `63bc7714170a`.
- Clean wheel environment: `agentos --help`, provider discovery and provider doctor passed.

## Remaining limits

- Copilot and Codex remaining subscription quota are UNKNOWN.
- Antigravity text usage is observed but exact remaining account quota may change.
