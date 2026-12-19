# Milestones 0 and 1 Checklist

## Milestone 0 - Environment discovery

- [x] Inspect macOS and architecture
- [x] Detect Git and core runtimes
- [x] Detect provider CLIs on PATH
- [x] Record Codex SDK package availability
- [x] Verify official Copilot ACP documentation
- [x] Verify official Antigravity ACP documentation
- [ ] Run real provider smoke tests (blocked: CLIs/SDK absent)
- [ ] Verify real authentication (blocked: no provider executable)
- [ ] Verify real quota data (blocked: no documented executable support in environment)

## Milestone 1 - Backend foundation

- [x] Initialize CLI-first Python package
- [x] Configure Pydantic settings
- [x] Configure SQLAlchemy and SQLite WAL
- [x] Create Alembic migration
- [x] Implement core database models
- [x] Implement provider abstraction contract
- [x] Implement mock provider
- [x] Implement stable session registry service
- [x] Implement task state transition service
- [x] Implement bounded async process manager
- [x] Implement persistent message service
- [x] Add Typer/Rich command surface
- [x] Add migration tests and focused unit tests
- [ ] Real provider integrations (deferred to Milestone 2)
- [ ] DAG scheduler (foundation follows Milestone 1)
- [ ] Routing engine (foundation follows Milestone 1)

## Milestone 2 - Unified provider adapters

- [x] Shared ACP stdio transport
- [x] ACP event and permission response handling
- [x] Antigravity ACP adapter
- [x] GitHub Copilot ACP adapter
- [x] Native OpenAI Codex SDK adapter
- [x] Provider discovery CLI
- [x] Truthful quota UNKNOWN handling
- [x] Provider turn persistence model
- [ ] Real Antigravity smoke test (blocked: `agy` unavailable)
- [ ] Real Copilot ACP smoke test (blocked: usable `copilot` executable unavailable)
- [ ] Real Codex SDK auth/session smoke test (not run until opt-in)
- [ ] Real concurrent provider execution (blocked by unavailable provider CLIs/auth)

## Known limitations

- Mock provider execution is smoke-tested; it is not evidence of real provider operation.
- `sessions attach` and live provider streaming require real adapters.
- The task graph and reassignment commands are persistence scaffolds until the DAG scheduler is implemented.
