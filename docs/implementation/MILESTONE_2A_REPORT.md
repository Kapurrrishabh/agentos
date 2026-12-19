# Milestone 2A Closure Report

## Real provider evidence

### Google Antigravity

- CLI installed: `/Users/rishabhkapur/.local/bin/agy`
- Version: `1.6.1`
- Authentication: signed in as `kapur.rishabh13102003@gmail.com` via Google OAuth
- ACP: `agy acp --stdio` and `--process-per-session` verified
- Usage: `agy usage` returned Gemini Models weekly limit remaining `100%`; reset `2026-12-26T10:50:08Z`
- ACP session: `2b305887-c747-4210-b1f6-f9298c5f0e14`
- Stop reason: `end_turn`
- Turn usage: 11,441 input, 44 output, 36 thought, 11,485 total tokens

### GitHub Copilot

- CLI: `/opt/homebrew/bin/copilot`
- Version: `1.0.129`
- Authentication: login completed as `Kapurrrishabh`
- ACP initialization and real session execution verified
- Individual session: `14bee7fe-99de-41f1-b454-f320d9e20d1a`
- Stop reason: `end_turn`
- Individual event count: 18
- Remaining subscription quota: UNKNOWN

### OpenAI Codex

- CLI: `/opt/homebrew/bin/codex`, version `0.179.0`
- SDK: `openai-codex==0.179.0`
- Authentication: ChatGPT account plan `go`
- Email: `kapur.rishabh13102003@gmail.com`
- SDK thread/turn smoke completed
- Individual thread: `01a28de1-ebbe-79c3-82ff-fb758c017186`
- Final response: `AgentOS Codex smoke OK`
- Remaining subscription quota: UNKNOWN

## Three-provider concurrent smoke

- Copilot session: `bdf8a1f8-f9ff-40f6-bfbb-c1875958eed2`
- Copilot stop: `end_turn`, 17 events
- Antigravity session: `6e0d8fd3-31c7-4773-bbd9-be367a11c88b`
- Antigravity stop: `end_turn`, 4 events
- Antigravity usage: 11,436 input, 42 output, 34 thought, 11,478 total tokens
- Codex thread: `01a28def-0631-7ac0-bc0b-11c14d1290fa`
- Codex turn: `01a28def-098e-79f3-8865-ed1ff7314884`
- Codex status: completed
- Codex final: `Codex three-way OK`
- Separate disposable Git worktrees: clean for Copilot, Antigravity and Codex
- Provider processes terminated cleanly

## Validation

- Ruff: passing
- Tests: 14 passing
- Alembic head: `63bc7714170a`
- Normal wheel install: `agentos --help`, provider discovery, doctor and status verified

## Remaining limits

- No remaining Copilot subscription quota endpoint is used.
- Codex per-turn usage is not converted into remaining subscription quota.
- AgentOS does not proceed to Milestone 3 provider routing or scheduling.
