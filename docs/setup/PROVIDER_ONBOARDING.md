# Provider Onboarding Guide

AgentOS discovers and connects providers across three categories without requiring manual edits to `.env`, YAML, TOML, or Python files:

1. **Senior coding agents:** Google Antigravity (`antigravity`), OpenAI Codex (`codex`), GitHub Copilot (`copilot`).
2. **Inference providers:** Local Ollama (`ollama`), Groq (`groq`), Google Gemini API (`gemini`), OpenRouter (`openrouter`), SambaNova Cloud (`sambanova`), Cloudflare Workers AI (`cloudflare`), NVIDIA NIM (`nvidia_nim`).
3. **Research & search providers (credential onboarding only; execution deferred to Phase 3):** Tavily (`tavily`), Brave Search (`brave_search`), Exa (`exa`).

## Quick Start

```bash
# Discover OS Keychain, coding agents, Ollama, hosted inference, research, and FREE_ONLY policy
agentos setup

# Non-interactive discovery report (useful in scripts/CI)
agentos setup --non-interactive

# Connect a hosted provider with hidden input saved in macOS Keychain
agentos connect groq
agentos connect gemini
agentos connect tavily

# Disconnect and revoke stored credentials from macOS Keychain
agentos disconnect groq
```

## Minimal Local-Only Setup

All hosted providers are optional. AgentOS remains fully functional with **only local Ollama** running (`http://127.0.0.1:11434`) plus your native coding-agent logins.

## Native Coding Agents

Senior coding agents keep their official native authentication flows — AgentOS never extracts or copies OAuth tokens:

- **Antigravity ACP:** `agy login`
- **OpenAI Codex SDK:** `codex login` (uses ChatGPT account auth; `OPENAI_API_KEY` is NOT required)
- **GitHub Copilot ACP:** `copilot login`

Subscription entitlements are tracked in separate billing buckets (`antigravity_subscription`, `chatgpt_subscription`, `copilot_subscription`) and never conflated with metered API calls.

## Inspection & Diagnostics

```bash
agentos providers list
agentos providers status
agentos providers test
agentos providers test ollama
agentos providers inspect groq
agentos credentials status
agentos models discover
agentos models status
agentos models inspect gemma3:1b
agentos doctor
```
