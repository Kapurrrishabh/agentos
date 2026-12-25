"""Groq hosted inference adapter using the official `groq` Python SDK (`AsyncGroq`)."""

from __future__ import annotations

import importlib.util
import inspect
import json
import os
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from app.inference.base import InferenceError, InferenceProvider
from app.inference.providers._compat import content_of
from app.inference.providers.groq.mapper import map_groq_usage, parse_groq_rate_limit_headers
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
from app.inference.schemas.usage import ModelUsage
from app.security.plain_error import plain_error


def _groq_sdk_installed() -> bool:
    return importlib.util.find_spec("groq") is not None


def _unasked_tool_call(exc: Exception) -> ToolCallProposal | None:
    """The call in Groq's error "Tool choice is none, but model called a tool"."""
    body = getattr(exc, "body", None)
    error = body.get("error", body) if isinstance(body, dict) else None
    if not isinstance(error, dict) or error.get("code") != "tool_use_failed":
        return None
    try:
        call = json.loads(str(error.get("failed_generation")))
        return ToolCallProposal(name=call["name"], arguments=call.get("arguments") or {})
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


class GroqInferenceProvider(InferenceProvider):
    provider_type = "groq"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        client: object | None = None,
        paid_usage_authorized: bool = False,
    ) -> None:
        self._api_key = api_key if api_key is not None else os.environ.get("GROQ_API_KEY")
        self._client = client
        self._paid_usage_authorized = paid_usage_authorized
        self._usage_cache: dict[str, ModelUsage] = {}
        self._discovered: dict[str, ModelProfileInfo] = {}

    def _ensure_client(self) -> object:
        if self._client is not None:
            return self._client
        if not _groq_sdk_installed():
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="sdk_missing",
                    message=(
                        "The `groq` package is missing. Install AgentOS with "
                        "backend/requirements-extras.lock, as README.md shows."
                    ),
                    retryable=False,
                )
            )
        if not self._api_key:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="missing_api_key",
                    message="GROQ_API_KEY is not configured in the environment.",
                    retryable=False,
                )
            )
        from groq import AsyncGroq  # type: ignore[import-not-found]

        self._client = AsyncGroq(api_key=self._api_key, max_retries=0)
        return self._client

    def _billing_status(self, model_available: bool | None = None) -> BillingStatus:
        configured = bool(self._api_key) or self._client is not None
        return BillingStatus(
            api_access_configured=configured,
            model_available=model_available,
            free_tier_eligibility_known=False,
            paid_usage_authorized=self._paid_usage_authorized,
            remaining_quota_known=False,
        )

    async def health_check(self) -> InferenceHealth:
        sdk_ok = _groq_sdk_installed() or self._client is not None
        if not sdk_ok:
            return InferenceHealth(
                provider_type=self.provider_type,
                status="UNCONFIGURED",
                authenticated=False,
                sdk_installed=False,
                message="Official `groq` Python SDK not installed.",
                billing=self._billing_status(),
            )
        if not self._api_key and self._client is None:
            return InferenceHealth(
                provider_type=self.provider_type,
                status="UNCONFIGURED",
                authenticated=False,
                sdk_installed=True,
                message="GROQ_API_KEY is not set.",
                billing=self._billing_status(),
            )
        try:
            client = self._ensure_client()
            await client.models.list()  # type: ignore[attr-defined]
            return InferenceHealth(
                provider_type=self.provider_type,
                status="HEALTHY",
                authenticated=True,
                sdk_installed=True,
                message="Groq API reachable; account billing tier not asserted as free.",
                billing=self._billing_status(model_available=True),
            )
        except Exception as exc:
            return InferenceHealth(
                provider_type=self.provider_type,
                status="DEGRADED",
                authenticated=False,
                sdk_installed=True,
                message=f"Groq health check failed: {plain_error(str(exc))}",
                billing=self._billing_status(model_available=False),
            )

    async def discover_models(self) -> list[ModelProfileInfo]:
        client = self._ensure_client()
        response = await client.models.list()  # type: ignore[attr-defined]
        models: list[ModelProfileInfo] = []
        for entry in getattr(response, "data", []):
            model_id = str(getattr(entry, "id", ""))
            if not model_id:
                continue
            context_window = getattr(entry, "context_window", None)
            caps = ModelCapabilities(
                tool_calling=None,  # Not assumed; verified per model metadata/smoke test
                structured_output=None,
                streaming=True,
                reasoning=None,
                code_generation=True,
                supported_profiles=(
                    TaskProfile.SMALL_WORKER,
                    TaskProfile.CODE_GENERATION,
                    TaskProfile.TEST_GENERATION,
                    TaskProfile.CODE_REVIEW,
                    TaskProfile.DOCUMENTATION,
                    TaskProfile.GENERAL_REASONING,
                ),
            )
            profile = ModelProfileInfo(
                provider_type=self.provider_type,
                model_id=model_id,
                display_name=model_id,
                context_limit=int(context_window) if isinstance(context_window, int) else None,
                max_output=None,
                capabilities=caps,
                execution_location="hosted",
                cost_classification=CostClassification.UNKNOWN,
                privacy_tier="hosted",
                usage_tracking_available=True,
                billing=self._billing_status(model_available=True),
                verified_at=datetime.now(UTC),
            )
            self._discovered[model_id] = profile
            models.append(profile)
        return models

    async def get_capabilities(self, model: str) -> ModelCapabilities:
        if model in self._discovered:
            return self._discovered[model].capabilities
        return ModelCapabilities(streaming=True)

    def _convert_error(self, exc: Exception) -> InferenceError:
        status_code = getattr(exc, "status_code", None)
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", None) if response is not None else None
        rate_limit = parse_groq_rate_limit_headers(headers)
        is_rate_limit = status_code == 429 or type(exc).__name__ == "RateLimitError"
        return InferenceError(
            InferenceErrorInfo(
                provider_type=self.provider_type,
                code="rate_limited" if is_rate_limit else "api_error",
                message=str(exc),
                status_code=status_code if isinstance(status_code, int) else None,
                retryable=is_rate_limit or (isinstance(status_code, int) and status_code >= 500),
                rate_limited=is_rate_limit,
                quota_exhausted=is_rate_limit
                and rate_limit is not None
                and rate_limit.rpd_remaining == 0,
                retry_after_seconds=rate_limit.retry_after_seconds if rate_limit else None,
                rate_limit=rate_limit,
            )
        )

    def _request_kwargs(self, request: InferenceRequest, *, stream: bool) -> dict[str, object]:
        kwargs: dict[str, object] = {
            "model": request.model_id,
            "messages": [{"role": m.role, "content": content_of(m)} for m in request.messages],
            "max_tokens": request.max_output_tokens,
            "temperature": request.temperature,
            "stream": stream,
            "timeout": request.timeout_seconds,
        }
        if request.think_little and "gpt-oss" in request.model_id:
            kwargs["reasoning_effort"] = "low"
        if request.response_format is not None:
            if request.response_format == "json":
                kwargs["response_format"] = {"type": "json_object"}
            else:
                kwargs["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": "response", "schema": request.response_format},
                }
        if request.tools:
            kwargs["tools"] = [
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
        return kwargs

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        request = await self._checked(request)
        client = self._ensure_client()
        kwargs = self._request_kwargs(request, stream=False)
        started = time.monotonic()
        try:
            raw_resp = await client.chat.completions.with_raw_response.create(**kwargs)  # type: ignore[attr-defined]
        except Exception as exc:
            if (call := _unasked_tool_call(exc)) is not None:
                return self._only_a_tool_call(request, call, time.monotonic() - started)
            raise self._convert_error(exc) from exc

        duration = time.monotonic() - started
        rate_limit = parse_groq_rate_limit_headers(getattr(raw_resp, "headers", None))
        parsed_resp = raw_resp.parse()
        if inspect.isawaitable(parsed_resp):  # So it is with the client that is really used.
            parsed_resp = await parsed_resp
        choice = parsed_resp.choices[0]
        message = choice.message
        content = str(getattr(message, "content", None) or "")

        tool_calls: list[ToolCallProposal] = []
        for call in getattr(message, "tool_calls", None) or []:
            fn = getattr(call, "function", None)
            if fn is None:
                continue
            raw_args = getattr(fn, "arguments", "{}")
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except ValueError:
                args = {"raw": str(raw_args)}
            tool_calls.append(
                ToolCallProposal(
                    call_id=str(getattr(call, "id", "") or "tc"),
                    name=str(getattr(fn, "name", "")),
                    arguments=args if isinstance(args, dict) else {"value": args},
                )
            )

        structured: dict[str, object] | list[object] | None = None
        if request.response_format is not None and content:
            try:
                decoded = json.loads(content)
                if isinstance(decoded, (dict, list)):
                    structured = decoded
            except ValueError:
                structured = None

        usage = map_groq_usage(
            model_id=request.model_id,
            request_id=request.request_id,
            usage_obj=getattr(parsed_resp, "usage", None),
            duration_seconds=duration,
            rate_limit=rate_limit,
        )
        self._usage_cache[request.request_id] = usage
        return InferenceResponse(
            request_id=request.request_id,
            provider_type=self.provider_type,
            model_id=request.model_id,
            content=content,
            finish_reason=getattr(choice, "finish_reason", None),
            structured_output=structured,
            tool_calls=tool_calls,
            usage=usage,
            rate_limit=rate_limit,
            duration_seconds=round(duration, 4),
        )

    def _only_a_tool_call(
        self, request: InferenceRequest, call: ToolCallProposal, seconds: float
    ) -> InferenceResponse:
        # Groq reports no usage here, so it stays unknown.
        usage = map_groq_usage(
            model_id=request.model_id,
            request_id=request.request_id,
            usage_obj=None,
            duration_seconds=seconds,
            rate_limit=None,
        )
        self._usage_cache[request.request_id] = usage
        return InferenceResponse(
            request_id=request.request_id,
            provider_type=self.provider_type,
            model_id=request.model_id,
            content="",
            finish_reason="tool_calls",
            tool_calls=[call],
            usage=usage,
            duration_seconds=round(seconds, 4),
        )

    async def stream(self, request: InferenceRequest) -> AsyncIterator[InferenceStreamChunk]:
        request = await self._checked(request)
        client = self._ensure_client()
        kwargs = self._request_kwargs(request, stream=True)
        try:
            stream_resp = await client.chat.completions.create(**kwargs)  # type: ignore[attr-defined]
            async for event in stream_resp:
                choices = getattr(event, "choices", [])
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                text = str(getattr(delta, "content", None) or "") if delta else ""
                finish = getattr(choices[0], "finish_reason", None)
                yield InferenceStreamChunk(
                    request_id=request.request_id,
                    provider_type=self.provider_type,
                    model_id=request.model_id,
                    delta=text,
                    done=finish is not None,
                    finish_reason=finish,
                )
        except Exception as exc:
            raise self._convert_error(exc) from exc

    async def get_usage(self, request_id: str) -> ModelUsage | None:
        return self._usage_cache.get(request_id)

    async def close(self) -> None:
        if self._client is not None and hasattr(self._client, "close"):
            maybe_coro = self._client.close()  # type: ignore[attr-defined]
            if hasattr(maybe_coro, "__await__"):
                await maybe_coro
        self._client = None
