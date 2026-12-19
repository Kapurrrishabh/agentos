"""Mapping helpers for Google Gen AI SDK (`google-genai`) responses and usage metadata."""

from __future__ import annotations

from app.inference.schemas.usage import ModelUsage
from app.models.provider import QuotaConfidence


def map_gemini_usage(
    *,
    model_id: str,
    request_id: str,
    usage_meta: object | None,
    duration_seconds: float,
) -> ModelUsage:
    prompt_tokens = getattr(usage_meta, "prompt_token_count", None) if usage_meta else None
    completion_tokens = getattr(usage_meta, "candidates_token_count", None) if usage_meta else None
    total_tokens = getattr(usage_meta, "total_token_count", None) if usage_meta else None
    return ModelUsage(
        provider_type="gemini",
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
        usage_source="google_genai_sdk",
    )
