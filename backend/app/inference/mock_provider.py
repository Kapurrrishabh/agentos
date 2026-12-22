"""Deterministic mock inference provider for offline M6 unit and integration tests."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from app.inference.base import InferenceError, InferenceProvider
from app.inference.schemas.capability import (
    BillingStatus,
    CostClassification,
    ModelCapabilities,
    TaskProfile,
)
from app.inference.schemas.model import InferenceHealth, ModelProfileInfo
from app.inference.schemas.request import InferenceRequest, ToolCallProposal
from app.inference.schemas.response import (
    InferenceErrorInfo,
    InferenceResponse,
    InferenceStreamChunk,
)
from app.inference.schemas.usage import ModelUsage, RateLimitSnapshot
from app.models.provider import QuotaConfidence


class MockInferenceProvider(InferenceProvider):
    def __init__(
        self,
        provider_type: str = "mock-inference",
        models: list[ModelProfileInfo] | None = None,
        *,
        fail_with: InferenceErrorInfo | None = None,
        response_text: str = "mock inference output",
        tool_calls: list[ToolCallProposal] | None = None,
        rate_limit: RateLimitSnapshot | None = None,
    ) -> None:
        self.provider_type = provider_type
        self._fail_with = fail_with
        self._response_text = response_text
        self._tool_calls = list(tool_calls or [])
        self._rate_limit = rate_limit
        self._usage_cache: dict[str, ModelUsage] = {}
        self.calls: list[InferenceRequest] = []
        self._models = models or [
            ModelProfileInfo(
                provider_type=provider_type,
                model_id=f"{provider_type}-small",
                display_name=f"{provider_type} Small",
                context_limit=8192,
                size_bytes=500_000_000,
                max_output=2048,
                capabilities=ModelCapabilities(
                    tool_calling=False,
                    structured_output=True,
                    streaming=True,
                    code_generation=True,
                    supported_profiles=(
                        TaskProfile.SMALL_WORKER,
                        TaskProfile.TEST_GENERATION,
                        TaskProfile.DOCUMENTATION,
                    ),
                ),
                execution_location="local",
                cost_classification=CostClassification.FREE_LOCAL,
                privacy_tier="local",
                usage_tracking_available=True,
                billing=BillingStatus(
                    api_access_configured=True,
                    model_available=True,
                    free_tier_eligibility_known=True,
                    paid_usage_authorized=False,
                ),
                verified_at=datetime.now(UTC),
            )
        ]

    async def health_check(self) -> InferenceHealth:
        return InferenceHealth(
            provider_type=self.provider_type,
            status="HEALTHY",
            authenticated=True,
            sdk_installed=True,
            message="mock healthy",
        )

    async def discover_models(self) -> list[ModelProfileInfo]:
        return list(self._models)

    async def get_capabilities(self, model: str) -> ModelCapabilities:
        for profile in self._models:
            if profile.model_id == model:
                return profile.capabilities
        return ModelCapabilities()

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        self.calls.append(request)
        if self._fail_with is not None:
            raise InferenceError(self._fail_with)
        started = time.monotonic()
        prompt_tokens = max(1, sum(len(m.content) for m in request.messages) // 4)
        completion_tokens = max(1, len(self._response_text) // 4)
        structured: dict[str, object] | list[object] | None = None
        content = self._response_text
        if request.response_format is not None:
            try:
                parsed = json.loads(content)
                if isinstance(parsed, (dict, list)):
                    structured = parsed
            except ValueError:
                content = json.dumps({"result": self._response_text})
                structured = {"result": self._response_text}

        duration = round(time.monotonic() - started, 4)
        usage = ModelUsage(
            provider_type=self.provider_type,
            model_id=request.model_id,
            request_id=request.request_id,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            estimated_cost_usd=0.0,
            actual_cost_usd=0.0,
            duration_seconds=duration,
            confidence=QuotaConfidence.OBSERVED,
            usage_source="mock",
            rate_limit=self._rate_limit,
        )
        self._usage_cache[request.request_id] = usage
        return InferenceResponse(
            request_id=request.request_id,
            provider_type=self.provider_type,
            model_id=request.model_id,
            content=content,
            finish_reason="stop",
            structured_output=structured,
            tool_calls=list(self._tool_calls),
            usage=usage,
            rate_limit=self._rate_limit,
            duration_seconds=duration,
        )

    async def stream(self, request: InferenceRequest) -> AsyncIterator[InferenceStreamChunk]:
        if self._fail_with is not None:
            raise InferenceError(self._fail_with)
        resp = await self.generate(request)
        midpoint = max(1, len(resp.content) // 2)
        yield InferenceStreamChunk(
            request_id=request.request_id,
            provider_type=self.provider_type,
            model_id=request.model_id,
            delta=resp.content[:midpoint],
            done=False,
        )
        yield InferenceStreamChunk(
            request_id=request.request_id,
            provider_type=self.provider_type,
            model_id=request.model_id,
            delta=resp.content[midpoint:],
            done=True,
            finish_reason="stop",
            usage=resp.usage,
        )

    async def get_usage(self, request_id: str) -> ModelUsage | None:
        return self._usage_cache.get(request_id)

    async def close(self) -> None:
        return None
