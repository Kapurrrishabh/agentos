# ADR 0001: CLI-First Local Application

## Status

Accepted

## Context

AgentOS targets an 8 GB Apple Silicon Mac and must coordinate provider processes without consuming resources for a mandatory web server or browser dashboard.

## Decision

Version 1.0 will use Typer and Rich as the user interface. The FastAPI web server and browser dashboard are not runtime dependencies.

Business logic remains independent of Typer so a future Textual or other interface can invoke the same services.

## Consequences

- CLI commands directly use SQLAlchemy repositories and core services.
- Provider subprocesses are managed asynchronously with bounded concurrency.
- Rich is used for tables and event output.
- Textual is deferred until core provider execution is proven.
