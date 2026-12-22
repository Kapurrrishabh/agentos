"""Mapping helpers for Google Gen AI SDK (`google-genai`) responses and usage metadata."""

from __future__ import annotations

import re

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


_RETRY = re.compile(r"(?:retryDelay\W{1,6}|retry in )((?:\d+(?:\.\d+)?(?:ms|h|m|s)\s*)+)", re.I)
_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)", re.I)
_UNIT = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}


def read_gemini_limit(text: str) -> tuple[float | None, bool]:
    """How long to wait, if the error says so, and whether a limit per day is used up."""
    waits = [
        sum(float(count) * _UNIT[unit.lower()] for count, unit in _PART.findall(found))
        for found in _RETRY.findall(text)
    ]
    return (max(waits) if waits else None), "PerDay" in text


def map_gemini_finish(response: object) -> str:
    """Why the answer ended. ``length`` means that it was cut off, also by long thinking."""
    candidates = getattr(response, "candidates", None) or []
    reason = getattr(candidates[0], "finish_reason", None) if candidates else None
    name = str(getattr(reason, "name", None) or reason or "STOP").upper()
    return "length" if name == "MAX_TOKENS" else name.lower()
