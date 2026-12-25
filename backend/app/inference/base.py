"""Abstract inference provider interface independent from coding-agent sessions."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from app.inference.eligibility import EligibilityEngine, EligibilityRecord, FreeEligibilityStatus
from app.inference.free_models import may_see
from app.inference.schemas.capability import ModelCapabilities
from app.inference.schemas.model import InferenceHealth, ModelProfileInfo
from app.inference.schemas.request import InferenceRequest
from app.inference.schemas.response import (
    InferenceErrorInfo,
    InferenceResponse,
    InferenceStreamChunk,
)
from app.inference.schemas.usage import ModelUsage, ProviderQuota
from app.models.provider import QuotaConfidence


class InferenceError(RuntimeError):
    """Normalized exception raised by inference provider adapters."""

    def __init__(self, info: InferenceErrorInfo) -> None:
        super().__init__(f"[{info.provider_type}:{info.code}] {info.message}")
        self.info = info


class InferenceProvider(ABC):
    provider_type: str

    @abstractmethod
    async def health_check(self) -> InferenceHealth:
        """Check whether the inference provider is reachable, installed, and configured."""

    async def authenticate_status(self) -> bool:
        """Return True only when authentication has been verified."""
        health = await self.health_check()
        return health.authenticated

    @abstractmethod
    async def discover_models(self) -> list[ModelProfileInfo]:
        """Discover available models without downloading or inventing quotas."""

    async def get_model_info(self, model_id: str) -> ModelProfileInfo | None:
        """Inspect metadata for a specific model ID."""
        for model in await self.discover_models():
            if model.model_id == model_id:
                return model
        return None

    @abstractmethod
    async def get_capabilities(self, model: str) -> ModelCapabilities:
        """Inspect capabilities for a specific model (never assume provider-wide support)."""

    async def _checked(self, request: InferenceRequest) -> InferenceRequest:
        """Refuse pictures, unless they may go there, and drop tools that a model cannot call.

        A picture is never left out without a word: a model that has not seen it says "looks good".
        """
        shown = any(message.pictures for message in request.messages)
        if shown and not may_see(self.provider_type, request.model_id):
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="no_pictures",
                    message=f"{self.provider_type}:{request.model_id} may not get pictures.",
                )
            )
        if not request.tools or request.tool_calling_verified:
            return request
        capabilities = await self.get_capabilities(request.model_id)
        if capabilities.tool_calling is True:
            return request
        return request.model_copy(update={"tools": []})

    async def get_free_eligibility(self, model_id: str) -> EligibilityRecord:
        """Evaluate free-tier eligibility truthfully without fabricating zero-cost claims."""
        info = await self.get_model_info(model_id)
        if info is None:
            return EligibilityRecord(
                provider_type=self.provider_type,
                model_id=model_id,
                status=FreeEligibilityStatus.UNKNOWN,
                confidence=QuotaConfidence.UNKNOWN,
                notes="Model metadata unavailable.",
            )
        return EligibilityEngine().evaluate(info)

    async def get_quota(self, model_id: str | None = None) -> ProviderQuota:
        """Return observed/verified quota snapshot, defaulting to truthful UNKNOWN."""
        return ProviderQuota(
            provider_type=self.provider_type,
            model_id=model_id,
            confidence=QuotaConfidence.UNKNOWN,
            status="UNKNOWN",
        )

    @abstractmethod
    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        """Execute a single bounded inference request."""

    @abstractmethod
    def stream(self, request: InferenceRequest) -> AsyncIterator[InferenceStreamChunk]:
        """Stream chunks for an inference request."""

    @abstractmethod
    async def get_usage(self, request_id: str) -> ModelUsage | None:
        """Retrieve captured usage for a completed request ID, if recorded."""

    @abstractmethod
    async def close(self) -> None:
        """Release underlying HTTP/SDK client resources safely."""
