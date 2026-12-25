"""Inference provider discovery across Ollama, Groq, and Gemini without auto-downloading."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.core.switched_off import is_off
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

if TYPE_CHECKING:
    from app.credentials.manager import CredentialManager


def _resolve_secret(
    credential_manager: CredentialManager | None,
    provider_type: str,
    *,
    credential_name: str = "api_key",
    env_var: str | None = None,
    fallback_env_vars: tuple[str, ...] = (),
) -> str | None:
    if credential_manager is None:
        return None
    secret, _source = credential_manager.retrieve_credential(
        provider_type,
        authorized_provider=provider_type,
        credential_name=credential_name,
        env_var=env_var,
        fallback_env_vars=fallback_env_vars,
    )
    return secret


def build_default_inference_providers(
    config: InferenceConfig | None = None,
    *,
    credential_manager: CredentialManager | None = None,
) -> dict[str, InferenceProvider]:
    cfg = config or InferenceConfig()
    paid_ok = cfg.paid_api_usage.enabled
    return {
        "ollama": OllamaInferenceProvider(config=cfg.ollama),
        "groq": GroqInferenceProvider(
            api_key=_resolve_secret(
                credential_manager, "groq", env_var="GROQ_API_KEY"
            ),
            paid_usage_authorized=paid_ok,
        ),
        "gemini": GeminiInferenceProvider(
            api_key=_resolve_secret(
                credential_manager,
                "gemini",
                env_var="GEMINI_API_KEY",
                fallback_env_vars=("GOOGLE_API_KEY",),
            ),
            paid_usage_authorized=paid_ok,
        ),
        "sambanova": SambaNovaInferenceProvider(
            api_key=_resolve_secret(
                credential_manager, "sambanova", env_var="SAMBANOVA_API_KEY"
            ),
            paid_usage_authorized=paid_ok,
        ),
        "openrouter": OpenRouterInferenceProvider(
            api_key=_resolve_secret(
                credential_manager, "openrouter", env_var="OPENROUTER_API_KEY"
            ),
            paid_usage_authorized=paid_ok,
        ),
        "cloudflare": CloudflareWorkersAIProvider(
            api_token=_resolve_secret(
                credential_manager,
                "cloudflare",
                credential_name="api_token",
                env_var="CLOUDFLARE_API_TOKEN",
            ),
            account_id=_resolve_secret(
                credential_manager,
                "cloudflare",
                credential_name="account_id",
                env_var="CLOUDFLARE_ACCOUNT_ID",
            ),
            paid_usage_authorized=paid_ok,
        ),
        "nvidia_nim": NvidiaNIMInferenceProvider(
            api_key=_resolve_secret(
                credential_manager, "nvidia_nim", env_var="NVIDIA_API_KEY"
            ),
            paid_usage_authorized=paid_ok,
        ),
    }


async def discover_inference_ecosystem(
    *,
    registry: InferenceModelRegistry | None = None,
    providers: dict[str, InferenceProvider] | None = None,
    config: InferenceConfig | None = None,
    credential_manager: CredentialManager | None = None,
    close_after: bool = True,
) -> dict[str, object]:
    """Probe inference providers and register discovered models without fabricating availability."""
    adapters = (
        providers
        if providers is not None
        else build_default_inference_providers(config, credential_manager=credential_manager)
    )
    health_results: list[InferenceHealth] = []
    discovered_models: list[ModelProfileInfo] = []
    errors: dict[str, str] = {}

    for ptype, adapter in adapters.items():
        try:
            if registry is not None and is_off(registry.db, ptype):
                errors[ptype] = "switched off by you"
                continue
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
