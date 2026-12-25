"""Shared HTTP wire helpers for OpenAI-compatible inference endpoints (no assumed semantics)."""

from __future__ import annotations

import json
from collections.abc import Mapping

from app.inference.schemas.request import ChatMessage, InferenceRequest, ToolCallProposal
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


def parse_rate_limit_headers(headers: Mapping[str, str] | None) -> RateLimitSnapshot | None:
    if not headers:
        return None
    lowered = {str(k).lower(): str(v) for k, v in headers.items()}
    relevant = {
        k: v for k, v in lowered.items() if "ratelimit" in k or k in {"retry-after", "cf-ray"}
    }
    if not relevant:
        return None
    return RateLimitSnapshot(
        rpm_limit=_parse_int(lowered.get("x-ratelimit-limit-requests")),
        rpm_remaining=_parse_int(lowered.get("x-ratelimit-remaining-requests")),
        tpm_limit=_parse_int(lowered.get("x-ratelimit-limit-tokens")),
        tpm_remaining=_parse_int(lowered.get("x-ratelimit-remaining-tokens")),
        reset_requests=lowered.get("x-ratelimit-reset-requests"),
        reset_tokens=lowered.get("x-ratelimit-reset-tokens"),
        retry_after_seconds=_parse_float(lowered.get("retry-after")),
        raw_headers=relevant,
    )


def content_of(message: ChatMessage) -> str | list[dict[str, object]]:
    """A message as these endpoints take it: a text, or a text and the pictures it is about."""
    if not message.pictures:
        return message.content
    shown = [{"type": "image_url", "image_url": {"url": p.as_url()}} for p in message.pictures]
    return [{"type": "text", "text": message.content}, *shown]


def build_chat_payload(request: InferenceRequest, *, stream: bool) -> dict[str, object]:
    payload: dict[str, object] = {
        "model": request.model_id,
        "messages": [{"role": m.role, "content": content_of(m)} for m in request.messages],
        "max_tokens": request.max_output_tokens,
        "temperature": request.temperature,
        "stream": stream,
    }
    if request.think_little and "gpt-oss" in request.model_id:
        payload["reasoning_effort"] = "low"
    if request.response_format is not None:
        if request.response_format == "json":
            payload["response_format"] = {"type": "json_object"}
        else:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "response", "schema": request.response_format},
            }
    if request.tools:
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters_schema,
                },
            }
            for t in request.tools
        ]
    return payload


def extract_tool_calls(message: dict[str, object]) -> list[ToolCallProposal]:
    raw_calls = message.get("tool_calls")
    if not isinstance(raw_calls, list):
        return []
    proposals: list[ToolCallProposal] = []
    for item in raw_calls:
        if not isinstance(item, dict):
            continue
        fn = item.get("function")
        if not isinstance(fn, dict):
            continue
        name = str(fn.get("name") or "")
        if not name:
            continue
        raw_args = fn.get("arguments", "{}")
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args)
            except ValueError:
                args = {"raw": raw_args}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {"value": raw_args}
        proposals.append(
            ToolCallProposal(
                call_id=str(item.get("id") or "tc"),
                name=name,
                arguments=args if isinstance(args, dict) else {"value": args},
            )
        )
    return proposals


def extract_usage(
    *,
    provider_type: str,
    model_id: str,
    request_id: str,
    usage_source: str,
    usage_dict: dict[str, object] | None,
    duration_seconds: float,
    rate_limit: RateLimitSnapshot | None,
    actual_cost_usd: float | None = None,
) -> ModelUsage:
    p_tok = usage_dict.get("prompt_tokens") if isinstance(usage_dict, dict) else None
    c_tok = usage_dict.get("completion_tokens") if isinstance(usage_dict, dict) else None
    t_tok = usage_dict.get("total_tokens") if isinstance(usage_dict, dict) else None
    p_int = int(p_tok) if isinstance(p_tok, int) else None
    c_int = int(c_tok) if isinstance(c_tok, int) else None
    t_int = int(t_tok) if isinstance(t_tok, int) else None
    return ModelUsage(
        provider_type=provider_type,
        model_id=model_id,
        request_id=request_id,
        prompt_tokens=p_int,
        completion_tokens=c_int,
        total_tokens=t_int,
        estimated_cost_usd=None,
        actual_cost_usd=actual_cost_usd,
        duration_seconds=round(duration_seconds, 4),
        confidence=QuotaConfidence.OBSERVED if t_int is not None else QuotaConfidence.UNKNOWN,
        usage_source=usage_source,
        rate_limit=rate_limit,
    )
