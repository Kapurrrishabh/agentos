# Providers and models

`agentos setup` shows what is installed. Run it again at any time.

## Coding agents

| Agent | Program | Sign in | Can change files |
|---|---|---|---|
| Google Antigravity | `agy` | `agy login` | Yes |
| GitHub Copilot CLI | `copilot` | `copilot login` | Yes |
| OpenAI Codex | `codex` | `codex login` | No: AgentOS cannot limit it to a task's files, so it only plans and reviews |

AgentOS uses each program's own sign-in and never copies its tokens. `agentos providers doctor` also checks the Copilot sign-in, which sends one request on your account.

## Free models

**On your Mac.** Install Ollama, then:

```bash
ollama pull gemma3:1b
agentos models discover
```

AgentOS never downloads models. On an 8 GB Mac it loads one model of up to 1.5 GB, and only while about 3 GB of memory is free. Otherwise the step goes to a senior agent.

**Hosted.** Groq, Gemini, OpenRouter, Cloudflare, SambaNova and NVIDIA NIM can be connected with your own key:

```bash
agentos connect groq
agentos models discover
agentos models allow groq
```

The key is typed without being shown and kept in your macOS Keychain. AgentOS cannot see what a provider would charge, so every hosted model is blocked until you allow it. `models allow` lists the models that could be used; look up which of them your free plan includes and type their numbers. Allow models only if the account has no payment method.

An approval covers one model for 30 days. It ends earlier when the key changes or the model reports a cost. `agentos models allow groq --withdraw` ends it by hand.

- Models with a price stay blocked. On OpenRouter only models listed at a price of zero are used, such as those ending in `:free`.
- AgentOS then sends questions and parts of your project's files to the provider. Free plans may keep them or use them for training, so leave this off for confidential projects.
- A model is used only if the provider says how much text it accepts. NVIDIA's model list does not, so AgentOS cannot use its models yet.

`agentos models probe <model> --confirm` checks once whether a model supports tool calls. The answer is kept for 24 hours.

## Using AgentOS from another MCP client

```bash
cd ~/code/my-project
agentos mcp issue antigravity
agentos mcp config antigravity
```

Add the printed settings to the client. They contain a reference to a Keychain item, not a secret, and give access to this project only. End it with `agentos mcp revoke antigravity`.
