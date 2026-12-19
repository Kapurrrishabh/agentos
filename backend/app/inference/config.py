"""Validated inference pool, provider, budget, and retry configuration."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.inference.schemas.capability import RoutingMode


class OllamaConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str = "http://127.0.0.1:11434"
    max_loaded_models: int = Field(default=1, ge=1, le=2)
    max_concurrency: int = Field(default=1, ge=1, le=2)
    keep_alive: str | int = "2m"
    unload_after_request_under_pressure: bool = True
    # Default safe limit for 8 GB Apple Silicon Macs (~2.5 GiB model weights max unless overridden)
    max_model_bytes: int = Field(default=2_684_354_560, ge=100_000_000)
    max_prompt_chars: int = Field(default=12_000, ge=500)
    max_output_tokens: int = Field(default=1024, ge=16, le=8192)


class HostedProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_concurrency: int = Field(default=1, ge=1, le=8)
    timeout_seconds: float = Field(default=60.0, gt=0.0, le=300.0)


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


class RetryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=2, ge=1, le=5)
    exponential_backoff: bool = True
    base_delay_seconds: float = Field(default=1.0, ge=0.0)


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
