"""Pluggable provider connection registry across coding agents, inference, and research."""

from __future__ import annotations

from enum import StrEnum

import httpx
from pydantic import BaseModel, ConfigDict, Field


class ProviderCategory(StrEnum):
    CODING_AGENT = "coding_agent"
    INFERENCE = "inference"
    RESEARCH = "research"


class ConnectionState(StrEnum):
    CONNECTED = "Connected"
    AUTHENTICATED = "Authenticated"
    SESSION_READY = "Session ready"
    HEALTHY = "Healthy"
    QUOTA_UNKNOWN = "Quota unknown"
    FREE_VERIFIED = "Free verified"
    FREE_WITH_CONDITIONS = "Free with conditions"
    PAID = "Paid"
    NOT_CONFIGURED = "Not configured"
    INSTALLED = "Installed, sign-in not checked"
    SIGNED_OUT = "Installed, not signed in"
    NOT_RUNNING = "Not running"
    TEMPORARILY_EXHAUSTED = "Temporarily exhausted"
    ACCESS_DENIED = "Access denied"
    CREDENTIAL_EXPIRED = "Credential expired"


class CredentialFieldSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    credential_name: str = "api_key"
    prompt_label: str = "API key"
    env_var: str
    fallback_env_vars: tuple[str, ...] = ()
    is_secret: bool = True


class ProviderDescriptor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_type: str
    display_name: str
    category: ProviderCategory
    auth_method: str
    credential_fields: tuple[CredentialFieldSpec, ...] = ()
    billing_bucket: str
    native_login_command: str | None = None
    docs_url: str = ""
    key_url: str = ""  # Where a person creates a key.
    execution_implemented: bool = True
    notes: str = ""
    missing_suggestion: str = ""


class ResearchVerificationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_type: str
    verified: bool
    status: str
    detail: str
    execution_status: str = "deferred_phase_3"
    extra: dict[str, object] = Field(default_factory=dict)


class ProviderConnectionRegistry:
    """Central catalog of coding agents, inference providers, and research providers."""

    def __init__(self, *, load_defaults: bool = True) -> None:
        self._providers: dict[str, ProviderDescriptor] = {}
        if load_defaults:
            self._register_defaults()

    def register_provider(self, descriptor: ProviderDescriptor) -> None:
        self._providers[descriptor.provider_type.lower()] = descriptor

    def get(self, provider_type: str) -> ProviderDescriptor | None:
        return self._providers.get(provider_type.lower())

    def require(self, provider_type: str) -> ProviderDescriptor:
        desc = self.get(provider_type)
        if desc is None:
            known = ", ".join(sorted(self._providers))
            raise ValueError(f"Unknown provider '{provider_type}'. Known providers: {known}")
        return desc

    def list_all(self, category: ProviderCategory | None = None) -> list[ProviderDescriptor]:
        items = list(self._providers.values())
        if category is not None:
            items = [item for item in items if item.category == category]
        return items

    def list_by_category(self) -> dict[ProviderCategory, list[ProviderDescriptor]]:
        return {
            ProviderCategory.CODING_AGENT: self.list_all(ProviderCategory.CODING_AGENT),
            ProviderCategory.INFERENCE: self.list_all(ProviderCategory.INFERENCE),
            ProviderCategory.RESEARCH: self.list_all(ProviderCategory.RESEARCH),
        }

    def env_var_map(self) -> dict[tuple[str, str], str]:
        mapping: dict[tuple[str, str], str] = {}
        for desc in self._providers.values():
            for spec in desc.credential_fields:
                mapping[(desc.provider_type, spec.credential_name)] = spec.env_var
        return mapping

    def _register_defaults(self) -> None:
        defaults = (
            # --- Senior Coding Agents (native login preserved; distinct billing buckets) ---
            ProviderDescriptor(
                provider_type="antigravity",
                display_name="Google Antigravity",
                category=ProviderCategory.CODING_AGENT,
                auth_method="native_cli",
                billing_bucket="antigravity_subscription",
                native_login_command="agy login",
                docs_url="https://antigravity.google/",
                execution_implemented=True,
                notes="Uses native Antigravity ACP login; tokens are never copied into AgentOS.",
                missing_suggestion=(
                    "Antigravity ACP is not authenticated. Run `agy login` to enable it "
                    "or continue with another configured coding agent."
                ),
            ),
            ProviderDescriptor(
                provider_type="codex",
                display_name="OpenAI Codex",
                category=ProviderCategory.CODING_AGENT,
                auth_method="native_cli",
                billing_bucket="chatgpt_subscription",
                native_login_command="codex login",
                docs_url="https://learn.chatgpt.com/docs/codex-sdk",
                execution_implemented=True,
                notes=(
                    "Preserves native ChatGPT account authentication via Codex SDK; "
                    "does not require OPENAI_API_KEY and is billed separately from metered APIs."
                ),
                missing_suggestion=(
                    "OpenAI Codex is not authenticated. Sign in with `codex login` "
                    "(ChatGPT account flow; no API key required)."
                ),
            ),
            ProviderDescriptor(
                provider_type="copilot",
                display_name="GitHub Copilot",
                category=ProviderCategory.CODING_AGENT,
                auth_method="native_cli",
                billing_bucket="copilot_subscription",
                native_login_command="copilot login",
                docs_url="https://docs.github.com/en/copilot/reference/copilot-cli-reference/acp-server",
                execution_implemented=True,
                notes=(
                    "Uses native GitHub Copilot ACP login; shell remains policy-controlled "
                    "and subscription quota is tracked separately from metered APIs."
                ),
                missing_suggestion=(
                    "GitHub Copilot ACP is not authenticated. Sign in via `copilot login` "
                    "or continue with another coding agent."
                ),
            ),
            # --- Inference Providers ---
            ProviderDescriptor(
                provider_type="ollama",
                display_name="Ollama (Local)",
                category=ProviderCategory.INFERENCE,
                auth_method="local_daemon",
                billing_bucket="local_free",
                docs_url="https://docs.ollama.com/",
                execution_implemented=True,
                notes="Local hardware inference; zero API cost. No auto-downloads.",
                missing_suggestion=(
                    "Ollama daemon is not running locally. Start Ollama to enable "
                    "zero-cost local inference."
                ),
            ),
            ProviderDescriptor(
                provider_type="groq",
                display_name="Groq",
                category=ProviderCategory.INFERENCE,
                auth_method="keychain_api_key",
                credential_fields=(
                    CredentialFieldSpec(
                        credential_name="api_key",
                        prompt_label="Groq API key",
                        env_var="GROQ_API_KEY",
                    ),
                ),
                billing_bucket="groq_api",
                docs_url="https://console.groq.com/docs",
                key_url="https://console.groq.com/keys",
                execution_implemented=True,
                notes="Hosted inference; FREE_ONLY gates eligibility on verified limits/pricing.",
                missing_suggestion=(
                    "Connect Groq (`agentos connect groq`) for fast hosted inference "
                    "or continue using local Ollama."
                ),
            ),
            ProviderDescriptor(
                provider_type="gemini",
                display_name="Google Gemini API",
                category=ProviderCategory.INFERENCE,
                auth_method="keychain_api_key",
                credential_fields=(
                    CredentialFieldSpec(
                        credential_name="api_key",
                        prompt_label="Gemini API key",
                        env_var="GEMINI_API_KEY",
                        fallback_env_vars=("GOOGLE_API_KEY",),
                    ),
                ),
                billing_bucket="gemini_api",
                docs_url="https://ai.google.dev/gemini-api/docs",
                key_url="https://aistudio.google.com/apikey",
                execution_implemented=True,
                notes=(
                    "Gemini API billing is separate from consumer Gemini subscriptions; "
                    "paid API usage remains disabled by default."
                ),
                missing_suggestion=(
                    "Connect Gemini API (`agentos connect gemini`) or continue using local Ollama."
                ),
            ),
            ProviderDescriptor(
                provider_type="openrouter",
                display_name="OpenRouter",
                category=ProviderCategory.INFERENCE,
                auth_method="keychain_api_key",
                credential_fields=(
                    CredentialFieldSpec(
                        credential_name="api_key",
                        prompt_label="OpenRouter API key",
                        env_var="OPENROUTER_API_KEY",
                    ),
                ),
                billing_bucket="openrouter_api",
                docs_url="https://openrouter.ai/docs",
                key_url="https://openrouter.ai/settings/keys",
                execution_implemented=True,
                notes="FREE_ONLY permits only verified zero-cost eligible endpoints.",
                missing_suggestion=(
                    "Connect OpenRouter (`agentos connect openrouter`) or skip to stay local-only."
                ),
            ),
            ProviderDescriptor(
                provider_type="sambanova",
                display_name="SambaNova Cloud",
                category=ProviderCategory.INFERENCE,
                auth_method="keychain_api_key",
                credential_fields=(
                    CredentialFieldSpec(
                        credential_name="api_key",
                        prompt_label="SambaNova API key",
                        env_var="SAMBANOVA_API_KEY",
                    ),
                ),
                billing_bucket="sambanova_api",
                docs_url="https://docs.sambanova.ai/",
                key_url="https://cloud.sambanova.ai/apis",
                execution_implemented=True,
                notes="Hosted inference; account-level free tier is not assumed.",
                missing_suggestion=(
                    "Connect SambaNova (`agentos connect sambanova`) or skip to stay local-only."
                ),
            ),
            ProviderDescriptor(
                provider_type="cloudflare",
                display_name="Cloudflare Workers AI",
                category=ProviderCategory.INFERENCE,
                auth_method="keychain_api_key",
                credential_fields=(
                    CredentialFieldSpec(
                        credential_name="api_token",
                        prompt_label="Cloudflare API token",
                        env_var="CLOUDFLARE_API_TOKEN",
                    ),
                    CredentialFieldSpec(
                        credential_name="account_id",
                        prompt_label="Cloudflare Account ID",
                        env_var="CLOUDFLARE_ACCOUNT_ID",
                        is_secret=False,
                    ),
                ),
                billing_bucket="cloudflare_api",
                docs_url="https://developers.cloudflare.com/workers-ai/",
                key_url="https://dash.cloudflare.com/?to=/:account/ai/workers-ai",
                execution_implemented=True,
                notes="Requires both API token and Account ID stored securely.",
                missing_suggestion=(
                    "Connect Cloudflare Workers AI (`agentos connect cloudflare`) or skip."
                ),
            ),
            ProviderDescriptor(
                provider_type="nvidia_nim",
                display_name="NVIDIA NIM",
                category=ProviderCategory.INFERENCE,
                auth_method="keychain_api_key",
                credential_fields=(
                    CredentialFieldSpec(
                        credential_name="api_key",
                        prompt_label="NVIDIA NIM API key",
                        env_var="NVIDIA_API_KEY",
                    ),
                ),
                billing_bucket="nvidia_nim_api",
                docs_url="https://build.nvidia.com/",
                key_url="https://build.nvidia.com/",
                execution_implemented=True,
                notes="Hosted inference; unknown pricing is excluded from FREE_ONLY.",
                missing_suggestion=(
                    "Connect NVIDIA NIM (`agentos connect nvidia_nim`) or skip to stay local-only."
                ),
            ),
            # --- Research & Search Providers (used once a person has allowed the search) ---
            ProviderDescriptor(
                provider_type="tavily",
                display_name="Tavily Search",
                category=ProviderCategory.RESEARCH,
                auth_method="keychain_api_key",
                credential_fields=(
                    CredentialFieldSpec(
                        credential_name="api_key",
                        prompt_label="Tavily API key",
                        env_var="TAVILY_API_KEY",
                    ),
                ),
                billing_bucket="research_api",
                docs_url="https://docs.tavily.com/",
                key_url="https://app.tavily.com",
                execution_implemented=False,
                notes=(
                    "Saving a key does not turn search on. `agentos models allow-search` does."
                ),
                missing_suggestion=(
                    "Multi-source web research requires a configured search provider. "
                    "Connect one now (`agentos connect tavily`) or continue using local "
                    "project knowledge."
                ),
            ),
            ProviderDescriptor(
                provider_type="brave_search",
                display_name="Brave Search",
                category=ProviderCategory.RESEARCH,
                auth_method="keychain_api_key",
                credential_fields=(
                    CredentialFieldSpec(
                        credential_name="api_key",
                        prompt_label="Brave Search API key",
                        env_var="BRAVE_API_KEY",
                    ),
                ),
                billing_bucket="research_api",
                docs_url="https://brave.com/search/api/",
                key_url="https://api-dashboard.search.brave.com/register",
                execution_implemented=False,
                notes=(
                    "Saving a key does not turn search on. `agentos models allow-search` does."
                ),
                missing_suggestion=(
                    "Multi-source web research requires a configured search provider. "
                    "Connect one now (`agentos connect brave_search`) or continue using local "
                    "project knowledge."
                ),
            ),
            ProviderDescriptor(
                provider_type="exa",
                display_name="Exa Search",
                category=ProviderCategory.RESEARCH,
                auth_method="keychain_api_key",
                credential_fields=(
                    CredentialFieldSpec(
                        credential_name="api_key",
                        prompt_label="Exa API key",
                        env_var="EXA_API_KEY",
                    ),
                ),
                billing_bucket="research_api",
                docs_url="https://docs.exa.ai/",
                key_url="https://dashboard.exa.ai/api-keys",
                execution_implemented=False,
                notes=(
                    "Saving a key does not turn search on. `agentos models allow-search` does."
                ),
                missing_suggestion=(
                    "Multi-source web research requires a configured search provider. "
                    "Connect one now (`agentos connect exa`) or continue using local "
                    "project knowledge."
                ),
            ),
        )
        for descriptor in defaults:
            self.register_provider(descriptor)


class ResearchCredentialVerifier:
    """Performs non-destructive credential checks for research providers.

    Does NOT run research workflows or claim search tools are operational.
    """

    def __init__(self, *, http_client: httpx.AsyncClient | None = None) -> None:
        self._http_client = http_client

    async def verify(
        self,
        provider_type: str,
        api_key: str,
    ) -> ResearchVerificationResult:
        ptype = provider_type.lower()
        if not api_key or len(api_key.strip()) < 8:
            return ResearchVerificationResult(
                provider_type=ptype,
                verified=False,
                status="ACCESS_DENIED",
                detail="Missing or malformed research API key.",
            )

        # Avoid network requests for unknown/custom research providers; store-only status.
        if ptype not in {"tavily", "brave_search", "exa"}:
            return ResearchVerificationResult(
                provider_type=ptype,
                verified=False,
                status="CONNECTED",
                detail=(
                    "Credential stored securely; no built-in probe exists for this "
                    "custom research provider."
                ),
            )

        if self._http_client is None:
            return ResearchVerificationResult(
                provider_type=ptype,
                verified=False,
                status="CONNECTED",
                detail=(
                    "Key saved in your Keychain. The first search checks it."
                ),
            )

        # Optional lightweight check when an HTTP client is injected (e.g. mocked tests).
        urls = {
            "tavily": ("https://api.tavily.com/usage", {"Authorization": f"Bearer {api_key}"}),
            "brave_search": (
                "https://api.search.brave.com/res/v1/web/search?q=ping&count=1",
                {"X-Subscription-Token": api_key},
            ),
            "exa": ("https://api.exa.ai/usage", {"x-api-key": api_key}),
        }
        url, headers = urls[ptype]
        try:
            resp = await self._http_client.get(url, headers=headers, timeout=10.0)
            if resp.status_code in {200, 204}:
                return ResearchVerificationResult(
                    provider_type=ptype,
                    verified=True,
                    status="AUTHENTICATED",
                    detail=(
                        "Key accepted."
                    ),
                )
            if resp.status_code in {401, 403}:
                return ResearchVerificationResult(
                    provider_type=ptype,
                    verified=False,
                    status="ACCESS_DENIED",
                    detail=f"Provider rejected credential (HTTP {resp.status_code}).",
                )
            if resp.status_code == 429:
                return ResearchVerificationResult(
                    provider_type=ptype,
                    verified=False,
                    status="TEMPORARILY_EXHAUSTED",
                    detail="Rate limit / quota temporarily exhausted (HTTP 429).",
                )
            return ResearchVerificationResult(
                provider_type=ptype,
                verified=False,
                status="UNAVAILABLE",
                detail=f"Provider probe returned HTTP {resp.status_code}.",
            )
        except Exception as exc:
            return ResearchVerificationResult(
                provider_type=ptype,
                verified=False,
                status="UNAVAILABLE",
                detail=f"Research probe unreachable: {type(exc).__name__}",
            )
