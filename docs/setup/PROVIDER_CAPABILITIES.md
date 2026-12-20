# Provider Capabilities & Connection States

AgentOS keeps **authentication**, **provider health**, **individual capabilities**, and **billing eligibility** strictly separate.

## Explicit Connection States

`ConnectionState` (`backend/app/credentials/registry.py`) tracks:

- `Connected`
- `Authenticated`
- `Session ready`
- `Healthy`
- `Quota unknown`
- `Free verified`
- `Free with conditions`
- `Paid`
- `Not configured`
- `Temporarily exhausted`
- `Access denied`
- `Credential expired`

## Provider Matrix

| Category | Provider ID | Auth Method | Billing Bucket | Execution Status |
| --- | --- | --- | --- | --- |
| Coding Agent | `antigravity` | Native CLI (`agy login`) | `antigravity_subscription` | Operational (Phase 1 verified) |
| Coding Agent | `codex` | Native SDK/CLI (`codex login`) | `chatgpt_subscription` | Operational (Phase 1 verified) |
| Coding Agent | `copilot` | Native CLI (`copilot login`) | `copilot_subscription` | Operational (shell `BLOCKED_BY_POLICY`) |
| Inference | `ollama` | Local daemon | `local_free` | Operational |
| Inference | `groq` | Keychain API key (`GROQ_API_KEY`) | `groq_api` | Adapter ready; requires credential |
| Inference | `gemini` | Keychain API key (`GEMINI_API_KEY` / `GOOGLE_API_KEY`) | `gemini_api` | Adapter ready; requires credential |
| Inference | `openrouter` | Keychain API key (`OPENROUTER_API_KEY`) | `openrouter_api` | Adapter ready; requires credential |
| Inference | `sambanova` | Keychain API key (`SAMBANOVA_API_KEY`) | `sambanova_api` | Adapter ready; requires credential |
| Inference | `cloudflare` | Keychain token + account ID | `cloudflare_api` | Adapter ready; requires credential |
| Inference | `nvidia_nim` | Keychain API key (`NVIDIA_API_KEY`) | `nvidia_nim_api` | Adapter ready; requires credential |
| Research | `tavily` | Keychain API key (`TAVILY_API_KEY`) | `research_api` | Credential onboarding only (Phase 3 execution) |
| Research | `brave_search` | Keychain API key (`BRAVE_API_KEY`) | `research_api` | Credential onboarding only (Phase 3 execution) |
| Research | `exa` | Keychain API key (`EXA_API_KEY`) | `research_api` | Credential onboarding only (Phase 3 execution) |

## Non-Blocking Missing Provider Behavior

When an optional provider (such as web research) is not configured, AgentOS surfaces a clear suggestion (for example: *"Multi-source web research requires a configured search provider. Connect one now or continue using the available local project knowledge."*) without failing local workflows.

For research providers, saving an API key **never** marks live search execution as operational — `execution_implemented` remains `False` until Phase 3 implements shared research-tool execution.
