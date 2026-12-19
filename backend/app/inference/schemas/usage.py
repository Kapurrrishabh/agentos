"""Truthful usage, quota, and rate-limit schemas."""

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.provider import QuotaConfidence


def _utc_now() -> datetime:
    return datetime.now(UTC)


class RateLimitSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rpm_limit: int | None = None
    rpm_remaining: int | None = None
    rpd_limit: int | None = None
    rpd_remaining: int | None = None
    tpm_limit: int | None = None
    tpm_remaining: int | None = None
    tpd_limit: int | None = None
    tpd_remaining: int | None = None
    itpm_limit: int | None = None
    itpm_remaining: int | None = None
    otpm_limit: int | None = None
    otpm_remaining: int | None = None
    reset_requests: str | None = None
    reset_tokens: str | None = None
    retry_after_seconds: float | None = None
    raw_headers: dict[str, str] = Field(default_factory=dict)


class RateLimitEventData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_type: str
    model_id: str | None = None
    limit_type: str = "unknown"
    response_code: int | None = None
    retry_after_seconds: float | None = None
    snapshot: RateLimitSnapshot = Field(default_factory=RateLimitSnapshot)
    observed_at: datetime = Field(default_factory=_utc_now)


class ModelUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_type: str
    model_id: str
    request_id: str | None = None
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    estimated_cost_usd: float | None = Field(default=None, ge=0.0)
    actual_cost_usd: float | None = Field(default=None, ge=0.0)
    duration_seconds: float | None = Field(default=None, ge=0.0)
    confidence: QuotaConfidence = QuotaConfidence.UNKNOWN
    usage_source: str = "unknown"
    rate_limit: RateLimitSnapshot | None = None
    observed_at: datetime = Field(default_factory=_utc_now)


class ProviderQuota(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_type: str
    model_id: str | None = None
    remaining_requests: int | None = Field(default=None, ge=0)
    remaining_tokens: int | None = Field(default=None, ge=0)
    remaining_balance_usd: float | None = Field(default=None, ge=0.0)
    confidence: QuotaConfidence = QuotaConfidence.UNKNOWN
    status: str = "UNKNOWN"
    rate_limit: RateLimitSnapshot | None = None
    observed_at: datetime = Field(default_factory=_utc_now)
