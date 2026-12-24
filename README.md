# AgentOS

AgentOS runs coding agents on your Mac and keeps them under control. You describe what you want. It splits the work into steps, gives the simple ones to free or local models, and saves your limited coding-agent credit for planning, reviewing and applying changes. Nothing reaches your branch until you approve it.

It runs locally and needs no server, no Docker and no paid API.

## What you need

- A Mac with Apple silicon and Python 3.13
- Git
- At least one coding agent, signed in: Google Antigravity (`agy`) or GitHub Copilot CLI (`copilot`). OpenAI Codex works too: it only reads, and AgentOS applies the edits that it dictates.
- Optional: [Ollama](https://ollama.com) with a small model such as `gemma3:1b`, for the free layer

## Install

Install outside Desktop and Documents. If iCloud syncs those folders, it can remove files from the installation.

```bash
python3.13 -m venv ~/.agentos-venv
~/.agentos-venv/bin/pip install --require-hashes -r backend/requirements-extras.lock
~/.agentos-venv/bin/pip install --no-deps ./backend
ln -s ~/.agentos-venv/bin/agentos /opt/homebrew/bin/agentos
agentos setup
agentos doctor
```

This includes the packages for Groq, Gemini and Codex. Without them, install from `backend/requirements.lock` instead.

## Use

```bash
cd ~/code/my-project
agentos
```

Type what you want, for example `Add a subtraction function with tests`. AgentOS starts working, shows who does what, and asks you before anything is merged. Type `?` for the keys. The [user guide](docs/cli/USER_GUIDE.md) follows one change from start to merge.

To see the steps without running anything:

```bash
agentos run "Add a subtraction function with tests" --mock
```

## Documentation

- [User guide](docs/cli/USER_GUIDE.md)
- [Commands](docs/cli/COMMANDS.md)
- [Permissions and safety](docs/cli/PERMISSIONS.md)
- [Providers and models](docs/cli/PROVIDER_SETUP.md)
- [Troubleshooting](docs/cli/TROUBLESHOOTING.md)
- [How it is built](docs/cli/ARCHITECTURE.md)

## Development

```bash
cd backend
python3.13 -m venv .venv
.venv/bin/pip install -e '.[dev,codex]'
cd ..
make test
```

Tests use temporary folders and databases, and never start a real coding agent.
