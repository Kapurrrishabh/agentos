# ADR-003: Deterministic DAG Scheduler for Milestone 3

## Status

Accepted

## Context

AgentOS needs to decompose engineering objectives and execute independent work without introducing provider-specific routing or agent-to-agent communication. The existing local-first architecture uses SQLite, Typer, SQLAlchemy, and a bounded process manager.

## Decision

Milestone 3 uses a Pydantic-validated, rule-based planner and a deterministic DAG scheduler.

- Planning schemas validate IDs, dependencies and cycles.
- The planner never assigns a concrete provider.
- Scheduling readiness depends only on completed dependencies and task priority/ID ordering.
- `ProviderProcessManager` remains the execution boundary and defaults to two workers.
- Task state and checkpoints are persisted in SQLite.
- Failure retry is bounded by `AGENTOS_MAX_RETRIES`, defaulting to 3.
- Mock providers are the default automated test implementation.

## Consequences

- The DAG is predictable and inspectable from the CLI.
- Independent tasks can execute concurrently up to the configured bound.
- Provider adapters remain isolated behind provider-independent task execution.
- Agent-to-agent messaging and quota-aware routing remain deferred to later milestones.
