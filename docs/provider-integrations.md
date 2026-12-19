# Provider Integration Evidence

Last checked: 2026-12-19

## Machine

- macOS 26.7.3
- Apple Silicon arm64
- Python 3.13.1
- Node.js 22.12.0
- Git 2.50.1

## Executable and SDK discovery

Initial discovery showed no `agy` executable and no public Copilot executable. The public Copilot and Codex CLIs were subsequently installed with official Homebrew casks.

Real Codex, Copilot and Antigravity smoke tests have now been executed.

As of this Milestone 2A closure:
- Antigravity: `/Users/rishabhkapur/.local/bin/agy`, version `1.6.1`, authenticated via Google OAuth.
- The public Copilot executable is `/opt/homebrew/bin/copilot`, version `1.0.129`.
- Copilot CLI 1.0.129 is installed through Homebrew and authenticated successfully.
- Codex CLI 0.179.0 is installed through Homebrew and authenticated with ChatGPT plan `go`.
- `openai-codex` 0.179.0 is installed in the AgentOS venv with an app-server runtime.
- SDK authentication is verified for ChatGPT plan `go`.

## GitHub Copilot CLI ACP

Official source: https://docs.github.com/en/copilot/reference/copilot-cli-reference/acp-server

Verified official behavior:
- ACP support is public preview and subject to change.
- stdio mode: `copilot --acp --stdio`.
- TCP mode: `copilot --acp --port 3000`.
- ACP sessions use NDJSON and standard ACP methods.
- Server launch options apply to every created session.
- Permission requests are handled by the ACP client.

This repository verifies Copilot CLI 1.0.129, successful login, ACP initialization and real session execution locally.

## Antigravity CLI ACP

Official source: https://antigravity.google/docs/cli/acp/

Verified official behavior:
- `agy acp` starts an ACP server over stdin/stdout JSON-RPC.
- Interactive sign-in or `agy acp --login` is documented.
- `agy acp --help` verifies installed support and flags.
- `agy usage --json` is advertised, but text usage is confirmed operational in this environment.
- `agy acp --process-per-session` is supported and verified in help.

## OpenAI Codex

Official package source checked through PyPI metadata: `openai-codex`, currently 0.179.0.

The SDK is implemented against the installed `openai-codex==0.179.0` package. Verified evidence includes account discovery, thread creation, completed turn execution and final response capture. Quota remaining is still UNKNOWN.

## Milestone 2 implementation

- Shared ACP stdio transport: `app/providers/acp_client.py`
- Antigravity adapter: `app/providers/antigravity/adapter.py`
- Copilot adapter: `app/providers/copilot/adapter.py`
- Codex native SDK adapter: `app/providers/codex/adapter.py`
- Provider turn identity: `provider_turns` table
- ACP permission requests are cancelled by default; AgentOS does not pass unrestricted approval flags.

## Quota policy

AgentOS will only report quota data from a documented provider API/CLI or provider-reported rate-limit events. Unknown quota values remain unavailable.
