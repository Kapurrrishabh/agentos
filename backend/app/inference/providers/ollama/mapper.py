"""Mapping helpers for Ollama REST API metadata, capabilities, and usage."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from app.inference.schemas.capability import (
    BillingStatus,
    CostClassification,
    ModelCapabilities,
    TaskProfile,
)
from app.inference.schemas.model import ModelProfileInfo
from app.inference.schemas.request import ToolCallProposal
from app.inference.schemas.usage import ModelUsage
from app.models.provider import QuotaConfidence


def map_ollama_capabilities(raw_caps: list[str] | tuple[str, ...] | None) -> ModelCapabilities:
    caps = tuple(str(c).lower() for c in (raw_caps or ()))
    if not caps:
        return ModelCapabilities(
            tool_calling=None,
            structured_output=None,
            streaming=True,
            reasoning=None,
            code_generation=None,
            vision=None,
            raw_capabilities=(),
            supported_profiles=(TaskProfile.SMALL_WORKER,),
        )
    has_completion = "completion" in caps
    has_tools = "tools" in caps
    has_thinking = "thinking" in caps
    has_vision = "vision" in caps
    profiles: list[TaskProfile] = [TaskProfile.SMALL_WORKER]
    if has_completion:
        profiles.extend(
            [
                TaskProfile.CODE_GENERATION,
                TaskProfile.TEST_GENERATION,
                TaskProfile.CODE_REVIEW,
                TaskProfile.DOCUMENTATION,
                TaskProfile.GENERAL_REASONING,
            ]
        )
    return ModelCapabilities(
        tool_calling=has_tools,
        # Ollama itself forces the reply into the requested format, whatever the model.
        structured_output=True if has_completion else None,
        streaming=True,
        reasoning=has_thinking if has_thinking else None,
        # How good a model is at code is not declared, so it is not claimed.
        code_generation=None,
        vision=has_vision if has_vision else False,
        raw_capabilities=caps,
        supported_profiles=tuple(profiles),
    )


def map_ollama_model(
    entry: dict[str, object], show_data: dict[str, object] | None = None
) -> ModelProfileInfo:
    model_id = str(entry.get("name") or entry.get("model") or "")
    details = entry.get("details") if isinstance(entry.get("details"), dict) else {}
    raw_caps = entry.get("capabilities")
    if (not raw_caps) and show_data and isinstance(show_data.get("capabilities"), list):
        raw_caps = show_data["capabilities"]

    context_limit: int | None = None
    if isinstance(details.get("context_length"), int):
        context_limit = int(details["context_length"])
    elif show_data and isinstance(show_data.get("model_info"), dict):
        for key, value in show_data["model_info"].items():
            if key.endswith(".context_length") and isinstance(value, int):
                context_limit = value
                break

    size_bytes = int(entry["size"]) if isinstance(entry.get("size"), int) else None
    param_size = str(details["parameter_size"]) if details.get("parameter_size") else None
    quant = str(details["quantization_level"]) if details.get("quantization_level") else None
    caps = map_ollama_capabilities(raw_caps if isinstance(raw_caps, list) else None)

    return ModelProfileInfo(
        provider_type="ollama",
        model_id=model_id,
        display_name=model_id,
        context_limit=context_limit,
        max_output=None,
        capabilities=caps,
        execution_location="local",
        cost_classification=CostClassification.FREE_LOCAL,
        privacy_tier="local",
        parameter_size=param_size,
        size_bytes=size_bytes,
        quantization=quant,
        usage_tracking_available=True,
        billing=BillingStatus(
            api_access_configured=True,
            model_available=True,
            free_tier_eligibility_known=True,
            paid_usage_authorized=False,
            remaining_quota_known=False,
        ),
        verified_at=datetime.now(UTC),
    )


def map_ollama_tool_calls(message: dict[str, object]) -> list[ToolCallProposal]:
    raw_calls = message.get("tool_calls")
    if not isinstance(raw_calls, list):
        return []
    proposals: list[ToolCallProposal] = []
    for item in raw_calls:
        if not isinstance(item, dict):
            continue
        func = item.get("function")
        if not isinstance(func, dict):
            continue
        name = str(func.get("name") or "")
        args = func.get("arguments", {})
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {"raw": args}
        if name and isinstance(args, dict):
            proposals.append(ToolCallProposal(name=name, arguments=args))
    return proposals


def map_ollama_usage(
    *,
    model_id: str,
    request_id: str,
    payload: dict[str, object],
    duration_seconds: float,
) -> ModelUsage:
    prompt_tokens = payload.get("prompt_eval_count")
    completion_tokens = payload.get("eval_count")
    p_tok = int(prompt_tokens) if isinstance(prompt_tokens, int) else None
    c_tok = int(completion_tokens) if isinstance(completion_tokens, int) else None
    total = (p_tok + c_tok) if (p_tok is not None and c_tok is not None) else None
    return ModelUsage(
        provider_type="ollama",
        model_id=model_id,
        request_id=request_id,
        prompt_tokens=p_tok,
        completion_tokens=c_tok,
        total_tokens=total,
        estimated_cost_usd=0.0,
        actual_cost_usd=0.0,
        duration_seconds=round(duration_seconds, 4),
        confidence=QuotaConfidence.OBSERVED if total is not None else QuotaConfidence.UNKNOWN,
        usage_source="ollama_api_chat",
    )
