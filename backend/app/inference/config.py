"""Validated inference pool, provider, budget, and retry configuration."""

from __future__ import annotations

import os
import re

from pydantic import BaseModel, ConfigDict, Field

from app.inference.schemas.capability import RoutingMode


def default_ollama_host() -> str:
    """Use ``OLLAMA_HOST`` as Ollama itself does: a scheme and port are optional there."""
    host = os.environ.get("OLLAMA_HOST", "").strip().rstrip("/") or "127.0.0.1"
    if "://" not in host:
        host = f"http://{host}"
    scheme, _, rest = host.partition("://")
    if rest.startswith("0.0.0.0"):
        # The address a server listens on, not one to connect to.
        rest = "127.0.0.1" + rest.removeprefix("0.0.0.0")
    if scheme == "http" and not re.search(r":\d+$", rest):
        rest += ":11434"
    return f"{scheme}://{rest}"


class OllamaConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str = Field(default_factory=default_ollama_host)
    # Owner-approved ceilings for an 8 GB Mac (Stage 3 threshold 5). Raising any of them needs
    # owner approval and measured evidence.
    max_loaded_models: int = Field(default=1, ge=1, le=1)
    max_concurrency: int = Field(default=1, ge=1, le=1)
    keep_alive: str | int = "2m"
    unload_after_request_under_pressure: bool = True
    # Weights plus estimated KV cache: 1.5 GiB by default, never above 2 GiB.
    max_model_bytes: int = Field(default=1_610_612_736, ge=100_000_000, le=2_147_483_648)
    # Memory that must be free or reclaimable before a model that is not loaded yet may load.
    min_available_memory_mb: int = Field(default=3072, ge=3072)
    # Ollama silently drops the start of a prompt longer than its context, so AgentOS always
    # sets the context size itself and refuses a prompt that would not fit.
    # No request may be larger than PaidApiUsageConfig.per_request_max_tokens, so more would only
    # cost memory.
    max_context_tokens: int = Field(default=8_192, ge=2048, le=16_384)
    max_prompt_chars: int = Field(default=48_000, ge=500)
    max_output_tokens: int = Field(default=1024, ge=16, le=8192)


class HostedProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_concurrency: int = Field(default=1, ge=1, le=8)
    timeout_seconds: float = Field(default=60.0, gt=0.0, le=300.0)


# How the requests of models at senior level begin. Their use is counted apart from small jobs.
SENIOR_REQUESTS = "senior-"


class PaidApiUsageConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    free_only: bool = True
    enabled: bool = False
    require_payment_confirmation: bool = True
    daily_request_limit: int | None = Field(default=200, ge=1)
    daily_token_limit: int | None = Field(default=200_000, ge=100)
    monthly_spend_ceiling_usd: float = Field(default=0.0, ge=0.0)
    per_task_budget_usd: float | None = Field(default=None, ge=0.0)
    per_request_max_tokens: int = Field(default=8192, ge=64)
    # Counts and limits the work at senior level, for each model by itself.
    senior: bool = False


class RetryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=3, ge=1, le=3)
    exponential_backoff: bool = True
    base_delay_seconds: float = Field(default=0.25, ge=0.0, le=0.25)


class InferenceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_mode: RoutingMode = RoutingMode.FREE_ONLY
    max_total_workers: int = Field(default=2, ge=1, le=8)
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    groq: HostedProviderConfig = Field(default_factory=HostedProviderConfig)
    gemini: HostedProviderConfig = Field(default_factory=HostedProviderConfig)
    sambanova: HostedProviderConfig = Field(default_factory=HostedProviderConfig)
    openrouter: HostedProviderConfig = Field(default_factory=HostedProviderConfig)
    cloudflare: HostedProviderConfig = Field(default_factory=HostedProviderConfig)
    nvidia_nim: HostedProviderConfig = Field(default_factory=HostedProviderConfig)
    paid_api_usage: PaidApiUsageConfig = Field(default_factory=PaidApiUsageConfig)
    retries: RetryConfig = Field(default_factory=RetryConfig)
