# AgentOS Architecture - CLI First

## Runtime shape

AgentOS V1 is a local CLI application. It has no mandatory web server, browser dashboard, Redis, PostgreSQL, or container runtime.

```text
agentos command
  -> Typer CLI
  -> orchestration services
  -> async provider process manager
  -> provider adapters
  -> SQLite registry and event log
```

The CLI is a presentation adapter. Business logic lives in `app/core`, `app/services`, and provider contracts under `app/providers`.

## Persistence

SQLite runs in WAL mode with foreign keys and bounded busy timeouts. SQLAlchemy models are authoritative and Alembic migrations are required for every schema change.

Logical AgentOS IDs remain stable and are separate from provider session IDs.

## Execution

Provider sessions run through a bounded async process manager. The initial global limit is three concurrent executions. Mock providers prove concurrent scheduling and persistent session behavior. Milestone 2 adds ACP and native SDK adapters; real sessions require explicit provider discovery and smoke testing.

## Deferred interface

Textual may provide an optional interactive interface in a later milestone. It must invoke the same orchestration services and must not own state.
