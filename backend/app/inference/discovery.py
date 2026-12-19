"""Inference provider discovery across Ollama, Groq, and Gemini without auto-downloading."""

from __future__ import annotations

from app.inference.base import InferenceProvider
from app.inference.config import InferenceConfig
from app.inference.providers.cloudflare.adapter import CloudflareWorkersAIProvider
from app.inference.providers.gemini.adapter import GeminiInferenceProvider
from app.inference.providers.groq.adapter import GroqInferenceProvider
from app.inference.providers.nvidia_nim.adapter import NvidiaNIMInferenceProvider
from app.inference.providers.ollama.adapter import OllamaInferenceProvider
from app.inference.providers.openrouter.adapter import OpenRouterInferenceProvider
from app.inference.providers.sambanova.adapter import SambaNovaInferenceProvider
from app.inference.registry import InferenceModelRegistry
from app.inference.schemas.model import InferenceHealth, ModelProfileInfo


def build_default_inference_providers(
    config: InferenceConfig | None = None,
) -> dict[str, InferenceProvider]:
    cfg = config or InferenceConfig()
    paid_ok = cfg.paid_api_usage.enabled
    return {
        "ollama": OllamaInferenceProvider(config=cfg.ollama),
        "groq": GroqInferenceProvider(paid_usage_authorized=paid_ok),
        "gemini": GeminiInferenceProvider(paid_usage_authorized=paid_ok),
        "sambanova": SambaNovaInferenceProvider(paid_usage_authorized=paid_ok),
        "openrouter": OpenRouterInferenceProvider(paid_usage_authorized=paid_ok),
        "cloudflare": CloudflareWorkersAIProvider(paid_usage_authorized=paid_ok),
        "nvidia_nim": NvidiaNIMInferenceProvider(paid_usage_authorized=paid_ok),
    }


async def discover_inference_ecosystem(
    *,
    registry: InferenceModelRegistry | None = None,
    providers: dict[str, InferenceProvider] | None = None,
    config: InferenceConfig | None = None,
    close_after: bool = True,
) -> dict[str, object]:
    """Probe inference providers and register discovered models without fabricating availability."""
    adapters = providers if providers is not None else build_default_inference_providers(config)
    health_results: list[InferenceHealth] = []
    discovered_models: list[ModelProfileInfo] = []
    errors: dict[str, str] = {}

    for ptype, adapter in adapters.items():
        try:
            health = await adapter.health_check()
            health_results.append(health)
            if registry is not None:
                registry.upsert_provider_health(health)
            if health.status == "HEALTHY" and health.authenticated:
                try:
                    models = await adapter.discover_models()
                    for model in models:
                        discovered_models.append(model)
                        if registry is not None:
                            registry.upsert_model(model)
                except Exception as exc:
                    errors[ptype] = str(exc)
        except Exception as exc:
            errors[ptype] = str(exc)
        finally:
            if close_after:
                await adapter.close()

    return {
        "health": health_results,
        "models": discovered_models,
        "errors": errors,
    }
