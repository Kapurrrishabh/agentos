# ADR-007: Universal Free-Model Eligibility, LadybugDB Graph Memory, and Outbox-Synchronized Markdown Memory

## Status

Accepted

## Context

AgentOS V3 requires: (1) discovering models across 7 inference providers (Ollama, Groq, Gemini, SambaNova, OpenRouter, Cloudflare Workers AI, NVIDIA NIM) while strictly enforcing zero-paid-API execution by default (`FREE_ONLY`), and (2) replacing conversation-only memory with a local embedded graph database plus durable human-readable Markdown memory that multiple agents cannot overwrite concurrently.

## LadybugDB Compatibility Validation (macOS ARM64, Python 3.13.9)

- Package installed: `ladybug==0.23.1` (`ladybug-0.23.1-cp313-cp313-macosx_15_0_arm64.whl`, 5.9 MB).
- Verified: `CREATE NODE TABLE IF NOT EXISTS`, `CREATE REL TABLE IF NOT EXISTS`, `BEGIN TRANSACTION`/`COMMIT`, parameterized `MERGE` & `MATCH`, concurrent read connections, and clean close/reopen disk persistence.
- Measured performance: 100-node / 99-edge 2-hop Cypher query latency `5.47 ms`; process RSS delta `41.16 MB` (well within 8 GB Apple Silicon unified memory).

## Decision

- **Dual-Database Architecture:** SQLite remains the authoritative transactional system of record (tasks, sessions, approvals, worker runs, routing decisions, eligibility records, memory proposals, outbox events, audit logs). Embedded LadybugDB (`<project_root>/.agentos/graph/project.lbdb`) stores the queryable project/symbol/task relationship graph (19 node types, 18 relation types).
- **Outbox Pattern:** Because SQLite, LadybugDB, and Markdown files cannot share one ACID transaction, every merged memory update writes a `memory_outbox` record in SQLite and projects idempotently into LadybugDB via `MemoryCoordinator.process_outbox()`.
- **Serialized Markdown Writes:** Agents never write shared Markdown directly. They submit `MemoryUpdateProposalInput` records (validated against secret-leak regexes and path traversal) stored in `.agentos/memory/proposals/<task>/<run>.md`. Merging acquires an M5 `WorkspaceLockManager` write lock, checks SHA-256 `expected_hash` (flagging mismatches as `conflict` without overwriting), archives the previous revision in `history/`, and writes atomically via temp-file + `os.replace`.
- **Evidence-Based Free Eligibility:** `EligibilityEngine` classifies endpoints into 9 explicit states (`FREE_VERIFIED`, `FREE_WITH_CONDITIONS`, `TRIAL_CREDITS`, `PAID`, `UNKNOWN`, `NOT_CONFIGURED`, `TEMPORARILY_EXHAUSTED`, `ACCESS_DENIED`, `DISABLED`). Default routing mode is `FREE_ONLY` with `paid_api_usage.enabled=False` and `free_only=True`. Unknown pricing and trial credits are never treated as recurring free capacity.
- **Task Tier Guard:** `TaskTier.L4` excludes small local models (`< 4 GB`) from automatically accepting architecture/security/concurrency tasks and signals escalation to a senior coding agent.

## Consequences

- Zero hosted vector databases, Redis, PostgreSQL, or Docker are required.
- Context retrieval via local LadybugDB 1–2 hop queries and cached Markdown consumes zero hosted inference tokens.
- Existing M0–M10 contracts remain backward-compatible; `backend/agentos.db` remains preserved untouched until the user runs `alembic upgrade head`.
