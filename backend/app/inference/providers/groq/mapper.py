"""Mapping helpers for Groq SDK responses and rate-limit headers."""

from __future__ import annotations

from collections.abc import Mapping

from app.inference.schemas.usage import ModelUsage, RateLimitSnapshot
from app.models.provider import QuotaConfidence


def _parse_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value.strip())
    except ValueError:
        return None


def _parse_float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value.strip())
    except ValueError:
        return None


def parse_groq_rate_limit_headers(headers: Mapping[str, str] | None) -> RateLimitSnapshot | None:
    if not headers:
        return None
    lowered = {str(k).lower(): str(v) for k, v in headers.items()}
    relevant = {
        k: v for k, v in lowered.items() if k.startswith("x-ratelimit-") or k == "retry-after"
    }
    if not relevant:
        return None

    return RateLimitSnapshot(
        rpd_limit=_parse_int(lowered.get("x-ratelimit-limit-requests")),
        rpd_remaining=_parse_int(lowered.get("x-ratelimit-remaining-requests")),
        tpm_limit=_parse_int(lowered.get("x-ratelimit-limit-tokens")),
        tpm_remaining=_parse_int(lowered.get("x-ratelimit-remaining-tokens")),
        rpm_limit=_parse_int(lowered.get("x-ratelimit-limit-requests-per-minute")),
        rpm_remaining=_parse_int(lowered.get("x-ratelimit-remaining-requests-per-minute")),
        tpd_limit=_parse_int(lowered.get("x-ratelimit-limit-tokens-per-day")),
        tpd_remaining=_parse_int(lowered.get("x-ratelimit-remaining-tokens-per-day")),
        itpm_limit=_parse_int(lowered.get("x-ratelimit-limit-input-tokens")),
        itpm_remaining=_parse_int(lowered.get("x-ratelimit-remaining-input-tokens")),
        otpm_limit=_parse_int(lowered.get("x-ratelimit-limit-output-tokens")),
        otpm_remaining=_parse_int(lowered.get("x-ratelimit-remaining-output-tokens")),
        reset_requests=lowered.get("x-ratelimit-reset-requests"),
        reset_tokens=lowered.get("x-ratelimit-reset-tokens"),
        retry_after_seconds=_parse_float(lowered.get("retry-after")),
        raw_headers=relevant,
    )


def map_groq_usage(
    *,
    model_id: str,
    request_id: str,
    usage_obj: object | None,
    duration_seconds: float,
    rate_limit: RateLimitSnapshot | None,
) -> ModelUsage:
    prompt_tokens = getattr(usage_obj, "prompt_tokens", None) if usage_obj else None
    completion_tokens = getattr(usage_obj, "completion_tokens", None) if usage_obj else None
    total_tokens = getattr(usage_obj, "total_tokens", None) if usage_obj else None
    return ModelUsage(
        provider_type="groq",
        model_id=model_id,
        request_id=request_id,
        prompt_tokens=int(prompt_tokens) if isinstance(prompt_tokens, int) else None,
        completion_tokens=int(completion_tokens) if isinstance(completion_tokens, int) else None,
        total_tokens=int(total_tokens) if isinstance(total_tokens, int) else None,
        estimated_cost_usd=None,
        actual_cost_usd=None,
        duration_seconds=round(duration_seconds, 4),
        confidence=(
            QuotaConfidence.OBSERVED if isinstance(total_tokens, int) else QuotaConfidence.UNKNOWN
        ),
        usage_source="groq_chat_completions",
        rate_limit=rate_limit,
    )
