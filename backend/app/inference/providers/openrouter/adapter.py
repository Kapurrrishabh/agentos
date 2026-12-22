"""OpenRouter inference adapter with dynamic pricing/eligibility discovery and `/auth/key` check."""

from __future__ import annotations

import json
import os
import time
from collections.abc import AsyncIterator

import httpx

from app.inference.base import InferenceError, InferenceProvider
from app.inference.eligibility import EligibilityRecord, FreeEligibilityStatus
from app.inference.providers._compat import (
    build_chat_payload,
    extract_tool_calls,
    extract_usage,
    parse_rate_limit_headers,
)
from app.inference.providers.openrouter.mapper import map_openrouter_model
from app.inference.schemas.capability import BillingStatus, ModelCapabilities
from app.inference.schemas.model import InferenceHealth, ModelProfileInfo
from app.inference.schemas.request import InferenceRequest
from app.inference.schemas.response import (
    InferenceErrorInfo,
    InferenceResponse,
    InferenceStreamChunk,
)
from app.inference.schemas.usage import ModelUsage, ProviderQuota
from app.models.provider import QuotaConfidence
from app.security.plain_error import plain_error


class OpenRouterInferenceProvider(InferenceProvider):
    provider_type = "openrouter"
    base_url = "https://openrouter.ai/api/v1"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        client: httpx.AsyncClient | None = None,
        paid_usage_authorized: bool = False,
    ) -> None:
        self._api_key = api_key if api_key is not None else os.environ.get("OPENROUTER_API_KEY")
        self._client = client
        self._owns_client = client is None
        self._paid_usage_authorized = paid_usage_authorized
        self._usage_cache: dict[str, ModelUsage] = {}
        self._discovered: dict[str, ModelProfileInfo] = {}
        self._eligibility_cache: dict[str, EligibilityRecord] = {}

    def _get_client(self, timeout: float = 60.0) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.base_url, timeout=timeout)
            self._owns_client = True
        return self._client

    def _headers(self) -> dict[str, str]:
        if not self._api_key:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="missing_api_key",
                    message="OPENROUTER_API_KEY is not configured.",
                    retryable=False,
                )
            )
        return {"Authorization": f"Bearer {self._api_key}"}

    async def health_check(self) -> InferenceHealth:
        if not self._api_key and self._client is None:
            return InferenceHealth(
                provider_type=self.provider_type,
                status="UNCONFIGURED",
                authenticated=False,
                sdk_installed=True,
                message="OPENROUTER_API_KEY is not set.",
                billing=BillingStatus(paid_usage_authorized=self._paid_usage_authorized),
            )
        try:
            # The model list is public, so only this shows whether the key is valid.
            key = await self._get_client(timeout=15.0).get("/key", headers=self._headers())
            if key.status_code != 200:
                refused = key.status_code in {401, 403}
                return InferenceHealth(
                    provider_type=self.provider_type,
                    status="DEGRADED",
                    authenticated=False,
                    sdk_installed=True,
                    message="OpenRouter does not accept this key."
                    if refused
                    else f"OpenRouter could not check the key (HTTP {key.status_code}).",
                    billing=BillingStatus(paid_usage_authorized=self._paid_usage_authorized),
                )
            models = await self.discover_models()
            free_count = sum(
                1
                for e in self._eligibility_cache.values()
                if e.status
                in {FreeEligibilityStatus.FREE_VERIFIED, FreeEligibilityStatus.FREE_WITH_CONDITIONS}
            )
            return InferenceHealth(
                provider_type=self.provider_type,
                status="HEALTHY",
                authenticated=True,
                sdk_installed=True,
                message=(
                    f"OpenRouter reachable ({len(models)} models, "
                    f"{free_count} zero-priced/conditional)."
                ),
                billing=BillingStatus(
                    api_access_configured=True,
                    model_available=bool(models),
                    free_tier_eligibility_known=False,
                    paid_usage_authorized=self._paid_usage_authorized,
                    remaining_quota_known=False,
                ),
            )
        except Exception as exc:
            return InferenceHealth(
                provider_type=self.provider_type,
                status="DEGRADED",
                authenticated=False,
                sdk_installed=True,
                message=f"OpenRouter health check failed: {plain_error(str(exc))}",
            )

    async def discover_models(self) -> list[ModelProfileInfo]:
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        resp = await self._get_client(timeout=15.0).get("/models", headers=headers)
        if resp.status_code >= 400:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="discovery_failed",
                    status_code=resp.status_code,
                    message=resp.text[:300],
                    retryable=resp.status_code >= 500,
                )
            )
        models: list[ModelProfileInfo] = []
        for entry in resp.json().get("data", []):
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            profile, elig = map_openrouter_model(
                entry,
                configured=bool(self._api_key),
                paid_authorized=self._paid_usage_authorized,
            )
            self._discovered[profile.model_id] = profile
            self._eligibility_cache[profile.model_id] = elig
            models.append(profile)
        return models

    async def get_capabilities(self, model: str) -> ModelCapabilities:
        if model in self._discovered:
            return self._discovered[model].capabilities
        return ModelCapabilities(streaming=True)

    async def get_free_eligibility(self, model_id: str) -> EligibilityRecord:
        if model_id in self._eligibility_cache:
            return self._eligibility_cache[model_id]
        return await super().get_free_eligibility(model_id)

    async def get_quota(self, model_id: str | None = None) -> ProviderQuota:
        if not self._api_key:
            return ProviderQuota(
                provider_type=self.provider_type,
                model_id=model_id,
                confidence=QuotaConfidence.UNKNOWN,
                status="NOT_CONFIGURED",
            )
        try:
            resp = await self._get_client(timeout=10.0).get("/auth/key", headers=self._headers())
            if resp.status_code == 200:
                data = resp.json().get("data", {})
                limit_rem = data.get("limit_remaining")
                return ProviderQuota(
                    provider_type=self.provider_type,
                    model_id=model_id,
                    remaining_balance_usd=float(limit_rem)
                    if isinstance(limit_rem, (int, float))
                    else None,
                    confidence=QuotaConfidence.OBSERVED
                    if isinstance(limit_rem, (int, float))
                    else QuotaConfidence.UNKNOWN,
                    status="OBSERVED" if isinstance(limit_rem, (int, float)) else "UNKNOWN",
                )
        except Exception:
            pass
        return ProviderQuota(
            provider_type=self.provider_type,
            model_id=model_id,
            confidence=QuotaConfidence.UNKNOWN,
            status="UNKNOWN",
        )

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        request = await self._gate_tool_definitions(request)
        headers = self._headers()
        payload = build_chat_payload(request, stream=False)
        started = time.monotonic()
        resp = await self._get_client(timeout=request.timeout_seconds).post(
            "/chat/completions", headers=headers, json=payload, timeout=request.timeout_seconds
        )
        rl = parse_rate_limit_headers(resp.headers)
        if resp.status_code == 429:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="rate_limited",
                    status_code=429,
                    message=resp.text[:300],
                    retryable=True,
                    rate_limited=True,
                    retry_after_seconds=rl.retry_after_seconds if rl else None,
                    rate_limit=rl,
                )
            )
        if resp.status_code >= 400:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="api_error",
                    status_code=resp.status_code,
                    message=resp.text[:300],
                    retryable=resp.status_code >= 500,
                    rate_limit=rl,
                )
            )
        duration = time.monotonic() - started
        body = resp.json()
        choice = (body.get("choices") or [{}])[0]
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        content = str(message.get("content") or "")
        structured = None
        if request.response_format is not None and content:
            try:
                parsed = json.loads(content)
                if isinstance(parsed, (dict, list)):
                    structured = parsed
            except ValueError:
                structured = None
        usage_dict = body.get("usage") if isinstance(body.get("usage"), dict) else None
        raw_cost = usage_dict.get("cost") if isinstance(usage_dict, dict) else None
        actual_cost = float(raw_cost) if isinstance(raw_cost, (int, float)) else None
        usage = extract_usage(
            provider_type=self.provider_type,
            model_id=request.model_id,
            request_id=request.request_id,
            usage_source="openrouter_rest",
            usage_dict=usage_dict,
            duration_seconds=duration,
            rate_limit=rl,
            actual_cost_usd=actual_cost,
        )
        self._usage_cache[request.request_id] = usage
        return InferenceResponse(
            request_id=request.request_id,
            provider_type=self.provider_type,
            model_id=request.model_id,
            content=content,
            finish_reason=str(choice.get("finish_reason") or "stop"),
            structured_output=structured,
            tool_calls=extract_tool_calls(message),
            usage=usage,
            rate_limit=rl,
            duration_seconds=round(duration, 4),
        )

    async def stream(self, request: InferenceRequest) -> AsyncIterator[InferenceStreamChunk]:
        request = await self._gate_tool_definitions(request)
        headers = self._headers()
        payload = build_chat_payload(request, stream=True)
        async with self._get_client(timeout=request.timeout_seconds).stream(
            "POST",
            "/chat/completions",
            headers=headers,
            json=payload,
            timeout=request.timeout_seconds,
        ) as resp:
            if resp.status_code >= 400:
                body = await resp.aread()
                raise InferenceError(
                    InferenceErrorInfo(
                        provider_type=self.provider_type,
                        code="rate_limited" if resp.status_code == 429 else "stream_error",
                        status_code=resp.status_code,
                        message=body.decode("utf-8", "replace")[:300],
                        rate_limited=resp.status_code == 429,
                        retryable=resp.status_code == 429 or resp.status_code >= 500,
                    )
                )
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    yield InferenceStreamChunk(
                        request_id=request.request_id,
                        provider_type=self.provider_type,
                        model_id=request.model_id,
                        done=True,
                        finish_reason="stop",
                    )
                    break
                chunk = json.loads(data)
                choices = chunk.get("choices") or []
                delta = choices[0].get("delta", {}) if choices else {}
                yield InferenceStreamChunk(
                    request_id=request.request_id,
                    provider_type=self.provider_type,
                    model_id=request.model_id,
                    delta=str(delta.get("content") or ""),
                    done=False,
                )

    async def get_usage(self, request_id: str) -> ModelUsage | None:
        return self._usage_cache.get(request_id)

    async def close(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None
