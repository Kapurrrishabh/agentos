# Milestones 0 and 1 Implementation Report

## Status

Milestones 0 and 1 are complete for the CLI-first architecture. Real provider integrations remain intentionally deferred to Milestone 2.

## Architecture amendment

Implemented a Typer/Rich CLI instead of a FastAPI web application. The repository has no React, Vite, Tailwind, browser, WebSocket, Redis, PostgreSQL, Docker, or vector-database runtime component in V1.

Business logic is separated into core services, provider contracts, persistence repositories/services, and the CLI presentation layer.

## Implemented

- Python 3.12+ package with Typer and Rich.
- SQLite WAL persistence with foreign keys and busy timeout.
- SQLAlchemy 2 models for projects, providers, usage, agents, tasks, dependencies, sessions, messages, provider events, workspaces, approvals, artifacts, and audit logs.
- Alembic initial migration.
- Pydantic provider contracts.
- Mock provider adapter.
- Stable internal session IDs separate from provider session IDs.
- Central task transition validation.
- Persistent message service.
- Bounded async process manager.
- CLI commands for run, status, providers, agents, sessions, tasks, logs, approve, and doctor.
- Interactive CLI loop for persistent prompts.
- Architecture ADR and implementation documentation.

## Provider evidence

Official Copilot ACP documentation confirms public-preview `copilot --acp --stdio` operation. Official Antigravity documentation confirms `agy acp` with stdin/stdout JSON-RPC. The Antigravity `--process-per-session` flag and usage `--json` support were not verified locally. The Codex `openai-codex` package exists on PyPI, but no SDK implementation or smoke test was performed because it is not installed and official API details could not be extracted reliably.

No provider executable was present on `PATH`, and no authentication or quota state was fabricated.

## Validation

- Migration applied successfully and is at revision `3b9182ebb27b`.
- Ruff: all checks passed.
- Tests: 5 passed.
- Installed `agentos --help` entrypoint loaded successfully.
- CLI smoke test created and persisted one task and two mock provider session records.
- Two mock providers executed concurrently through the bounded async process manager.

## Deferred to later milestones

- Real Codex SDK adapter.
- Copilot ACP client implementation.
- Antigravity ACP client implementation.
- Real authentication and quota discovery.
- Full DAG scheduler and readiness evaluation.
- Capability/quota-aware provider router.
- Live provider event streaming and cancellation.
- Worktree and integration manager.
- Optional Textual interface.
