"""Ollama local inference provider adapter using the official Ollama HTTP API."""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import AsyncIterator, Awaitable, Callable

import httpx

from app.inference.base import InferenceError, InferenceProvider
from app.inference.config import OllamaConfig
from app.inference.context_manager import USUAL_TOKENS_PER_BYTE, ContextManager
from app.inference.providers.ollama.mapper import (
    map_ollama_capabilities,
    map_ollama_model,
    map_ollama_tool_calls,
    map_ollama_usage,
)
from app.inference.schemas.capability import BillingStatus, ModelCapabilities
from app.inference.schemas.model import InferenceHealth, ModelProfileInfo
from app.inference.schemas.request import InferenceRequest
from app.inference.schemas.response import (
    InferenceErrorInfo,
    InferenceResponse,
    InferenceStreamChunk,
)
from app.inference.schemas.usage import ModelUsage


class OllamaInferenceProvider(InferenceProvider):
    provider_type = "ollama"

    def __init__(
        self,
        config: OllamaConfig | None = None,
        client: httpx.AsyncClient | None = None,
        memory_probe: Callable[[], Awaitable[float | None]] | None = None,
    ) -> None:
        self.config = config or OllamaConfig()
        self.base_url = self.config.host.rstrip("/")
        self._client = client
        self._owns_client = client is None
        self._memory_probe = memory_probe
        self._loaded_here: set[str] = set()
        self._usage_cache: dict[str, ModelUsage] = {}
        self._capabilities_cache: dict[str, ModelCapabilities] = {}

    def _get_client(self) -> httpx.AsyncClient:
        """Return the shared client. Callers pass a timeout per request.

        A timeout fixed on the client by the first caller, usually the 5 s health check, would
        cut off every later model call.
        """
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.base_url, timeout=60.0)
            self._owns_client = True
        return self._client

    async def health_check(self) -> InferenceHealth:
        exe = shutil.which("ollama")
        client = self._get_client()
        try:
            resp = await client.get("/api/version", timeout=5.0)
            resp.raise_for_status()
            data = (
                resp.json()
                if resp.headers.get("content-type", "").startswith("application/json")
                else {}
            )
            version = (
                str(data.get("version")) if isinstance(data, dict) and data.get("version") else None
            )
            return InferenceHealth(
                provider_type=self.provider_type,
                status="HEALTHY",
                authenticated=True,
                sdk_installed=True,
                version=version,
                message=f"Ollama server reachable at {self.base_url}"
                + (f" ({exe})" if exe else ""),
                billing=BillingStatus(
                    api_access_configured=True,
                    model_available=None,
                    free_tier_eligibility_known=True,
                    paid_usage_authorized=False,
                    remaining_quota_known=False,
                ),
            )
        except Exception as exc:
            return InferenceHealth(
                provider_type=self.provider_type,
                status="OFFLINE",
                authenticated=False,
                sdk_installed=bool(exe),
                message=f"Ollama unavailable at {self.base_url}: {exc}",
            )

    async def loaded_models(self) -> list[str]:
        """Query currently loaded models via `/api/ps` for memory-aware scheduling."""
        client = self._get_client()
        try:
            resp = await client.get("/api/ps", timeout=5.0)
            resp.raise_for_status()
            data = resp.json()
            models = data.get("models", []) if isinstance(data, dict) else []
            return [str(m.get("name") or m.get("model")) for m in models if isinstance(m, dict)]
        except Exception:
            return []

    async def unload_model(self, model_id: str) -> bool:
        """Unload a loaded model immediately (`keep_alive: 0`) to free local RAM."""
        client = self._get_client()
        try:
            resp = await client.post(
                "/api/chat",
                json={"model": model_id, "messages": [], "keep_alive": 0, "stream": False},
                timeout=15.0,
            )
            return resp.status_code == 200
        except Exception:
            return False

    async def _ensure_memory_for(self, model_id: str) -> None:
        """Refuse to load a model when the Mac does not have enough memory to spare."""
        loaded = await self.loaded_models()
        if model_id in loaded:
            return
        for other in sorted(self._loaded_here.intersection(loaded)):
            # Only models AgentOS loaded itself; another app may be using the rest.
            if await self.unload_model(other):
                self._loaded_here.discard(other)
        if self._memory_probe is not None:
            available = await self._memory_probe()
        else:
            from app.core.resources import async_free_memory_mb

            available = await async_free_memory_mb()
        needed = self.config.min_available_memory_mb
        if available is None or available < needed:
            shown = "unknown" if available is None else f"{available:.0f} MB"
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="insufficient_memory",
                    message=(
                        f"Not loading {model_id}: {shown} of memory available, {needed} MB "
                        "needed. Close other apps or models and try again."
                    ),
                    retryable=False,
                )
            )

    async def discover_models(self) -> list[ModelProfileInfo]:
        """List already-installed local models without downloading anything."""
        client = self._get_client()
        try:
            resp = await client.get("/api/tags", timeout=10.0)
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="discovery_failed",
                    message=f"Failed to list local Ollama models: {exc}",
                    retryable=True,
                )
            ) from exc

        models: list[ModelProfileInfo] = []
        raw_models = payload.get("models", []) if isinstance(payload, dict) else []
        for entry in raw_models:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or entry.get("model") or "")
            show_data: dict[str, object] | None = None
            if name:
                try:
                    show_resp = await client.post(
                        "/api/show", json={"model": name}, timeout=10.0
                    )
                    if show_resp.status_code == 200:
                        candidate = show_resp.json()
                        if isinstance(candidate, dict):
                            show_data = candidate
                except Exception:
                    show_data = None
            profile = map_ollama_model(entry, show_data)
            self._capabilities_cache[profile.model_id] = profile.capabilities
            models.append(profile)
        return models

    async def get_capabilities(self, model: str) -> ModelCapabilities:
        if model in self._capabilities_cache:
            return self._capabilities_cache[model]
        client = self._get_client()
        try:
            resp = await client.post("/api/show", json={"model": model}, timeout=10.0)
            resp.raise_for_status()
            data = resp.json()
            raw_caps = data.get("capabilities") if isinstance(data, dict) else None
            caps = map_ollama_capabilities(raw_caps if isinstance(raw_caps, list) else None)
            self._capabilities_cache[model] = caps
            return caps
        except Exception:
            return map_ollama_capabilities(None)

    def _build_payload(self, request: InferenceRequest, *, stream: bool) -> dict[str, object]:
        total_chars = sum(len(m.content) for m in request.messages)
        if total_chars > self.config.max_prompt_chars:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="prompt_too_large",
                    message=(
                        f"Prompt length ({total_chars} chars) exceeds local safety limit "
                        f"({self.config.max_prompt_chars} chars)"
                    ),
                    retryable=False,
                )
            )
        max_tokens = min(request.max_output_tokens, self.config.max_output_tokens)
        needed = (
            ContextManager(tokens_per_byte=USUAL_TOKENS_PER_BYTE).estimate_request_tokens(
                request.messages, tools=request.tools, response_format=request.response_format
            )
            + max_tokens
        )
        if needed > self.config.max_context_tokens:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="prompt_too_large",
                    message=(
                        f"Prompt and reply need about {needed} tokens; the local limit is "
                        f"{self.config.max_context_tokens}."
                    ),
                    retryable=False,
                )
            )
        payload: dict[str, object] = {
            "model": request.model_id,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "stream": stream,
            "keep_alive": (
                request.keep_alive if request.keep_alive is not None else self.config.keep_alive
            ),
            "options": {
                "temperature": request.temperature,
                "num_predict": max_tokens,
                # One fixed size: changing it between calls makes Ollama reload the model.
                "num_ctx": self.config.max_context_tokens,
            },
        }
        if request.response_format is not None:
            # Ollama takes the word "json" or a schema object here.
            payload["format"] = request.response_format
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters_schema,
                    },
                }
                for tool in request.tools
            ]
        return payload

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        request = await self._gate_tool_definitions(request)

        payload = self._build_payload(request, stream=False)
        await self._ensure_memory_for(request.model_id)
        client = self._get_client()
        started = time.monotonic()
        try:
            resp = await client.post("/api/chat", json=payload, timeout=request.timeout_seconds)
        except httpx.TimeoutException as exc:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="timeout",
                    message=f"Ollama request timed out: {exc}",
                    retryable=True,
                )
            ) from exc
        except httpx.HTTPError as exc:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="connection_error",
                    message=f"Ollama HTTP error: {exc}",
                    retryable=True,
                )
            ) from exc

        if resp.status_code == 503:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="overloaded",
                    status_code=503,
                    message=f"Ollama server overloaded (503): {resp.text[:300]}",
                    retryable=True,
                    rate_limited=True,
                    retry_after_seconds=5.0,
                )
            )
        if resp.status_code >= 400:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="http_error",
                    status_code=resp.status_code,
                    message=resp.text[:500],
                    retryable=resp.status_code >= 500,
                )
            )

        self._loaded_here.add(request.model_id)
        duration = time.monotonic() - started
        data = resp.json()
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        content = str(message.get("content") or "")
        tool_calls = map_ollama_tool_calls(message)
        structured: dict[str, object] | list[object] | None = None
        if request.response_format is not None and content:
            try:
                parsed = json.loads(content)
                if isinstance(parsed, (dict, list)):
                    structured = parsed
            except ValueError:
                structured = None

        usage = map_ollama_usage(
            model_id=request.model_id,
            request_id=request.request_id,
            payload=data if isinstance(data, dict) else {},
            duration_seconds=duration,
        )
        self._usage_cache[request.request_id] = usage
        return InferenceResponse(
            request_id=request.request_id,
            provider_type=self.provider_type,
            model_id=request.model_id,
            content=content,
            finish_reason=str(data.get("done_reason") or "stop")
            if isinstance(data, dict)
            else None,
            structured_output=structured,
            tool_calls=tool_calls,
            usage=usage,
            duration_seconds=round(duration, 4),
        )

    async def stream(self, request: InferenceRequest) -> AsyncIterator[InferenceStreamChunk]:
        request = await self._gate_tool_definitions(request)
        payload = self._build_payload(request, stream=True)
        await self._ensure_memory_for(request.model_id)
        client = self._get_client()
        started = time.monotonic()
        try:
            async with client.stream(
                "POST", "/api/chat", json=payload, timeout=request.timeout_seconds
            ) as resp:
                if resp.status_code >= 400:
                    body = await resp.aread()
                    raise InferenceError(
                        InferenceErrorInfo(
                            provider_type=self.provider_type,
                            code="http_error",
                            status_code=resp.status_code,
                            message=body.decode("utf-8", "replace")[:500],
                            retryable=resp.status_code >= 500,
                        )
                    )
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    chunk_data = json.loads(line)
                    message = (
                        chunk_data.get("message")
                        if isinstance(chunk_data.get("message"), dict)
                        else {}
                    )
                    done = bool(chunk_data.get("done"))
                    usage = None
                    if done:
                        usage = map_ollama_usage(
                            model_id=request.model_id,
                            request_id=request.request_id,
                            payload=chunk_data,
                            duration_seconds=time.monotonic() - started,
                        )
                        self._usage_cache[request.request_id] = usage
                    yield InferenceStreamChunk(
                        request_id=request.request_id,
                        provider_type=self.provider_type,
                        model_id=request.model_id,
                        delta=str(message.get("content") or ""),
                        done=done,
                        finish_reason=str(chunk_data.get("done_reason") or "") or None,
                        tool_calls=map_ollama_tool_calls(message),
                        usage=usage,
                    )
        except httpx.HTTPError as exc:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="stream_error",
                    message=f"Ollama streaming error: {exc}",
                    retryable=True,
                )
            ) from exc

    async def get_usage(self, request_id: str) -> ModelUsage | None:
        return self._usage_cache.get(request_id)

    async def close(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None
