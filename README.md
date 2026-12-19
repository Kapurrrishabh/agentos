# AgentOS

AgentOS is a CLI-first local multi-provider AI engineering orchestrator for macOS.

## Setup

```bash
cd /Users/rishabhkapur/Desktop/agentos
python3 -m venv .venv
.venv/bin/python -m pip install './backend[dev,codex]'
cd backend
../.venv/bin/alembic upgrade head
../.venv/bin/agentos --help
```

## Run

```bash
../.venv/bin/agentos doctor
../.venv/bin/agentos status
../.venv/bin/agentos run "Implement an engineering objective"
../.venv/bin/agentos run --interactive
```

## Commands

- `agentos providers [discover|status|doctor|usage|test]`
- `agentos agents`
- `agentos sessions [inspect|attach|message]`
- `agentos tasks [graph|reassign]`
- `agentos logs --follow`
- `agentos approve`
- `agentos doctor`

Version 1.0 has no mandatory web server or browser dashboard.
