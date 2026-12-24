"""Gemini API inference adapter using the official Google Gen AI SDK (`google-genai`)."""

from __future__ import annotations

import importlib.util
import inspect
import json
import os
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from app.inference.base import InferenceError, InferenceProvider
from app.inference.providers.gemini.mapper import (
    map_gemini_finish,
    map_gemini_usage,
    read_gemini_limit,
)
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


def _genai_sdk_installed() -> bool:
    try:
        return importlib.util.find_spec("google.genai") is not None
    except ModuleNotFoundError:
        return False


class GeminiInferenceProvider(InferenceProvider):
    provider_type = "gemini"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        client: object | None = None,
        paid_usage_authorized: bool = False,
    ) -> None:
        self._api_key = (
            api_key
            if api_key is not None
            else (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
        )
        self._client = client
        self._paid_usage_authorized = paid_usage_authorized
        self._usage_cache: dict[str, ModelUsage] = {}
        self._discovered: dict[str, ModelProfileInfo] = {}

    def _ensure_client(self) -> object:
        if self._client is not None:
            return self._client
        if not _genai_sdk_installed():
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="sdk_missing",
                    message=(
                        "The `google-genai` package is missing. Install AgentOS with "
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
                    message="GEMINI_API_KEY (or GOOGLE_API_KEY) is not configured.",
                    retryable=False,
                )
            )
        from google import genai  # type: ignore[import-not-found]

        self._client = genai.Client(api_key=self._api_key)
        return self._client

    def _billing_status(self, model_available: bool | None = None) -> BillingStatus:
        configured = bool(self._api_key) or self._client is not None
        return BillingStatus(
            api_access_configured=configured,
            model_available=model_available,
            # API billing is separate from consumer Gemini subscriptions
            free_tier_eligibility_known=False,
            paid_usage_authorized=self._paid_usage_authorized,
            remaining_quota_known=False,
        )

    async def health_check(self) -> InferenceHealth:
        sdk_ok = _genai_sdk_installed() or self._client is not None
        if not sdk_ok:
            return InferenceHealth(
                provider_type=self.provider_type,
                status="UNCONFIGURED",
                authenticated=False,
                sdk_installed=False,
                message="Official `google-genai` Python SDK not installed.",
                billing=self._billing_status(),
            )
        if not self._api_key and self._client is None:
            return InferenceHealth(
                provider_type=self.provider_type,
                status="UNCONFIGURED",
                authenticated=False,
                sdk_installed=True,
                message="GEMINI_API_KEY / GOOGLE_API_KEY is not set.",
                billing=self._billing_status(),
            )
        try:
            models = await self.discover_models()
            return InferenceHealth(
                provider_type=self.provider_type,
                status="HEALTHY",
                authenticated=True,
                sdk_installed=True,
                message=(
                    f"Gemini API reachable ({len(models)} models). "
                    "Billing status unverified; consumer subscriptions do not imply API quota."
                ),
                billing=self._billing_status(model_available=bool(models)),
            )
        except Exception as exc:
            return InferenceHealth(
                provider_type=self.provider_type,
                status="DEGRADED",
                authenticated=False,
                sdk_installed=True,
                message=f"Gemini health check failed: {plain_error(str(exc))}",
                billing=self._billing_status(model_available=False),
            )

    async def discover_models(self) -> list[ModelProfileInfo]:
        client = self._ensure_client()
        pager = await client.aio.models.list()  # type: ignore[attr-defined]
        models: list[ModelProfileInfo] = []
        async for entry in pager:
            raw_name = str(getattr(entry, "name", "") or "")
            if not raw_name:
                continue
            model_id = raw_name.removeprefix("models/")
            input_limit = getattr(entry, "input_token_limit", None)
            output_limit = getattr(entry, "output_token_limit", None)
            supported_actions = tuple(
                str(a) for a in (getattr(entry, "supported_actions", None) or ())
            )
            caps = ModelCapabilities(
                tool_calling=None,
                structured_output=None,
                streaming=True
                if "generateContent" in supported_actions or not supported_actions
                else None,
                reasoning=None,
                code_generation=True,
                raw_capabilities=supported_actions,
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
                display_name=str(getattr(entry, "display_name", None) or model_id),
                context_limit=int(input_limit) if isinstance(input_limit, int) else None,
                max_output=int(output_limit) if isinstance(output_limit, int) else None,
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

    def _build_contents_and_config(
        self, request: InferenceRequest
    ) -> tuple[object, dict[str, object]]:
        system_parts = [m.content for m in request.messages if m.role == "system"]
        contents = [
            {"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
            for m in request.messages
            if m.role != "system"
        ]
        config: dict[str, object] = {
            "max_output_tokens": request.max_output_tokens,
            "temperature": request.temperature,
        }
        if system_parts:
            config["system_instruction"] = "\n\n".join(system_parts)
        if request.response_format is not None:
            config["response_mime_type"] = "application/json"
            if isinstance(request.response_format, dict):
                config["response_schema"] = request.response_format
        if request.tools:
            config["tools"] = [
                {
                    "function_declarations": [
                        {
                            "name": t.name,
                            "description": t.description,
                            "parameters": t.parameters_schema,
                        }
                        for t in request.tools
                    ]
                }
            ]
        return contents, config

    def _convert_error(self, exc: Exception) -> InferenceError:
        message = str(exc)
        code_attr = getattr(exc, "code", None)
        is_rate_limit = code_attr == 429 or "429" in message or "RESOURCE_EXHAUSTED" in message
        wait, daily = read_gemini_limit(f"{message} {getattr(exc, 'details', '')}")
        named = "QUOTA" in message.upper() or "RESOURCE_EXHAUSTED" in message.upper()
        return InferenceError(
            InferenceErrorInfo(
                provider_type=self.provider_type,
                code="rate_limited" if is_rate_limit else "api_error",
                message=message,
                status_code=code_attr
                if isinstance(code_attr, int)
                else (429 if is_rate_limit else None),
                retryable=is_rate_limit or (isinstance(code_attr, int) and code_attr >= 500),
                rate_limited=is_rate_limit,
                # A limit per minute passes soon, and says when. A daily one does not.
                quota_exhausted=daily or (named and wait is None),
                retry_after_seconds=max(wait or 0.0, 3600.0) if daily else wait,
            )
        )

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        request = await self._gate_tool_definitions(request)
        client = self._ensure_client()
        contents, config = self._build_contents_and_config(request)
        started = time.monotonic()
        try:
            response = await client.aio.models.generate_content(  # type: ignore[attr-defined]
                model=request.model_id,
                contents=contents,
                config=config,
            )
        except Exception as exc:
            raise self._convert_error(exc) from exc

        duration = time.monotonic() - started
        content = str(getattr(response, "text", None) or "")
        tool_calls: list[ToolCallProposal] = []
        for fn_call in getattr(response, "function_calls", None) or []:
            name = str(getattr(fn_call, "name", "") or "")
            args = getattr(fn_call, "args", {})
            if name:
                tool_calls.append(
                    ToolCallProposal(
                        name=name,
                        arguments=dict(args) if isinstance(args, dict) else {"value": args},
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

        usage = map_gemini_usage(
            model_id=request.model_id,
            request_id=request.request_id,
            usage_meta=getattr(response, "usage_metadata", None),
            duration_seconds=duration,
        )
        self._usage_cache[request.request_id] = usage
        return InferenceResponse(
            request_id=request.request_id,
            provider_type=self.provider_type,
            model_id=request.model_id,
            content=content,
            finish_reason=map_gemini_finish(response),
            structured_output=structured,
            tool_calls=tool_calls,
            usage=usage,
            duration_seconds=round(duration, 4),
        )

    async def stream(self, request: InferenceRequest) -> AsyncIterator[InferenceStreamChunk]:
        request = await self._gate_tool_definitions(request)
        client = self._ensure_client()
        contents, config = self._build_contents_and_config(request)
        try:
            stream_resp = await client.aio.models.generate_content_stream(  # type: ignore[attr-defined]
                model=request.model_id,
                contents=contents,
                config=config,
            )
            async for chunk in stream_resp:
                text = str(getattr(chunk, "text", None) or "")
                yield InferenceStreamChunk(
                    request_id=request.request_id,
                    provider_type=self.provider_type,
                    model_id=request.model_id,
                    delta=text,
                    done=False,
                )
            yield InferenceStreamChunk(
                request_id=request.request_id,
                provider_type=self.provider_type,
                model_id=request.model_id,
                delta="",
                done=True,
                finish_reason="stop",
            )
        except Exception as exc:
            raise self._convert_error(exc) from exc

    async def get_usage(self, request_id: str) -> ModelUsage | None:
        return self._usage_cache.get(request_id)

    async def close(self) -> None:
        """Close the connections now. Left to Python, they are closed when their loop is gone."""
        client, self._client = self._client, None
        for part, name in ((getattr(client, "aio", None), "aclose"), (client, "close")):
            closed = getattr(part, name)() if hasattr(part, name) else None
            if inspect.isawaitable(closed):
                await closed
