"""Cloudflare Workers AI REST inference adapter."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import AsyncIterator

import httpx

from app.inference.base import InferenceError, InferenceProvider
from app.inference.eligibility import EligibilityRecord
from app.inference.providers._compat import (
    build_chat_payload,
    extract_tool_calls,
    extract_usage,
    parse_rate_limit_headers,
)
from app.inference.providers.cloudflare.mapper import map_cloudflare_model
from app.inference.schemas.capability import BillingStatus, ModelCapabilities
from app.inference.schemas.model import InferenceHealth, ModelProfileInfo
from app.inference.schemas.request import InferenceRequest
from app.inference.schemas.response import (
    InferenceErrorInfo,
    InferenceResponse,
    InferenceStreamChunk,
)
from app.inference.schemas.usage import ModelUsage


class CloudflareWorkersAIProvider(InferenceProvider):
    provider_type = "cloudflare"

    def __init__(
        self,
        *,
        api_token: str | None = None,
        account_id: str | None = None,
        client: httpx.AsyncClient | None = None,
        paid_usage_authorized: bool = False,
    ) -> None:
        self._api_token = (
            api_token if api_token is not None else os.environ.get("CLOUDFLARE_API_TOKEN")
        )
        self._account_id = (
            account_id if account_id is not None else os.environ.get("CLOUDFLARE_ACCOUNT_ID")
        )
        if self._account_id is not None and not re.fullmatch(
            r"[A-Za-z0-9_-]{1,128}", self._account_id
        ):
            raise ValueError("Cloudflare account_id must be a safe URL path segment.")
        self._client = client
        self._owns_client = client is None
        self._paid_usage_authorized = paid_usage_authorized
        self._usage_cache: dict[str, ModelUsage] = {}
        self._discovered: dict[str, ModelProfileInfo] = {}
        self._eligibility_cache: dict[str, EligibilityRecord] = {}

    @property
    def base_url(self) -> str:
        return f"https://api.cloudflare.com/client/v4/accounts/{self._account_id or 'unknown'}"

    def _get_client(self, timeout: float = 60.0) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.base_url, timeout=timeout)
            self._owns_client = True
        return self._client

    def _headers(self) -> dict[str, str]:
        if not self._api_token or not self._account_id:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="missing_credentials",
                    message="CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID are required.",
                    retryable=False,
                )
            )
        return {"Authorization": f"Bearer {self._api_token}"}

    async def health_check(self) -> InferenceHealth:
        if (not self._api_token or not self._account_id) and self._client is None:
            return InferenceHealth(
                provider_type=self.provider_type,
                status="UNCONFIGURED",
                authenticated=False,
                sdk_installed=True,
                message="CLOUDFLARE_API_TOKEN or CLOUDFLARE_ACCOUNT_ID is not set.",
                billing=BillingStatus(paid_usage_authorized=self._paid_usage_authorized),
            )
        try:
            models = await self.discover_models()
            return InferenceHealth(
                provider_type=self.provider_type,
                status="HEALTHY",
                authenticated=True,
                sdk_installed=True,
                message=(
                    f"Cloudflare Workers AI reachable ({len(models)} models). "
                    "10,000 neurons/day documented; verify model-specific eligibility."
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
                message=f"Cloudflare health check failed: {exc}",
            )

    async def discover_models(self) -> list[ModelProfileInfo]:
        headers = self._headers()
        resp = await self._get_client(timeout=15.0).get("/ai/models/search", headers=headers)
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
        result = resp.json().get("result", [])
        models: list[ModelProfileInfo] = []
        for entry in result:
            if not isinstance(entry, dict):
                continue
            kind = entry.get("task")
            if isinstance(kind, dict) and kind.get("name", "Text Generation") != "Text Generation":
                continue  # Speech, pictures, translation and so on.
            profile, elig = map_cloudflare_model(
                entry,
                configured=bool(self._api_token and self._account_id),
                paid_authorized=self._paid_usage_authorized,
            )
            if not profile.model_id:
                continue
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

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        request = await self._gate_tool_definitions(request)
        headers = self._headers()
        payload = build_chat_payload(request, stream=False)
        started = time.monotonic()
        resp = await self._get_client(timeout=request.timeout_seconds).post(
            "/ai/v1/chat/completions",
            headers=headers,
            json=payload,
            timeout=request.timeout_seconds,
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
        usage = extract_usage(
            provider_type=self.provider_type,
            model_id=request.model_id,
            request_id=request.request_id,
            usage_source="cloudflare_workers_ai",
            usage_dict=body.get("usage") if isinstance(body.get("usage"), dict) else None,
            duration_seconds=duration,
            rate_limit=rl,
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
            "/ai/v1/chat/completions",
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
