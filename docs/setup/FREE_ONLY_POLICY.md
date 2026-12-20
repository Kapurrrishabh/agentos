# FREE_ONLY Policy & Cost Control

Strict `FREE_ONLY` routing is enabled by default in AgentOS.

## Eligibility States

`EligibilityEngine` (`backend/app/inference/eligibility.py`) classifies every model endpoint into one of nine states:

- `FREE_VERIFIED` — confirmed zero-cost execution (e.g. local Ollama or verified free endpoint).
- `FREE_WITH_CONDITIONS` — free tier subject to rate limits, account conditions, or subscription quota.
- `TRIAL_CREDITS` — temporary promotional credits (NOT treated as recurring free capacity).
- `PAID` — metered paid endpoint.
- `UNKNOWN` — pricing or account eligibility could not be verified.
- `NOT_CONFIGURED` — provider has no valid credential configured.
- `TEMPORARILY_EXHAUSTED` — rate-limited or quota-exhausted (HTTP 429).
- `ACCESS_DENIED` — credential rejected (HTTP 401/403).
- `DISABLED` — explicitly disabled by policy or user.

## Core Rules

1. **Connected != Free:** Configuring an API key does not grant free-tier eligibility.
2. **Unknown pricing is excluded:** Any endpoint classified as `UNKNOWN` is blocked under `FREE_ONLY`.
3. **No silent paid fallbacks:** `BudgetPolicy(allow_paid_fallback=False, paid_usage_authorized=False)` prevents automatic fallback to paid models.
4. **No billable onboarding probes:** `ProviderOnboardingService.connect_provider()` uses non-billable health and model-list endpoints only and refuses `allow_billable_probe=True` while `FREE_ONLY` is active.
5. **Distinct billing buckets:**
   - `antigravity_subscription`
   - `chatgpt_subscription` (Codex via ChatGPT account; separate from metered `openai_api`)
   - `copilot_subscription`
   - `local_free` (Ollama)
   - `groq_api`, `gemini_api`, `openrouter_api`, `sambanova_api`, `cloudflare_api`, `nvidia_nim_api`
   - `research_api` (Tavily, Brave Search, Exa)
6. **Hardware protection (8 GB Apple Silicon Mac):** Defaults remain 1 senior coding agent and 1 inference worker; large local models are excluded by memory guardrails and never auto-downloaded.
