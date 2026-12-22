"""Tests for V3 7-provider registry, free-model eligibility engine, and L4 routing guards."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Base
from app.inference.discovery import build_default_inference_providers
from app.inference.eligibility import (
    EligibilityEngine,
    FreeEligibilityStatus,
)
from app.inference.model_health import ModelHealthMonitor
from app.inference.providers.cloudflare.adapter import CloudflareWorkersAIProvider
from app.inference.providers.nvidia_nim.adapter import NvidiaNIMInferenceProvider
from app.inference.providers.openrouter.adapter import OpenRouterInferenceProvider
from app.inference.providers.sambanova.adapter import SambaNovaInferenceProvider
from app.inference.registry import INFERENCE_PROVIDER_TYPES
from app.inference.router import InferenceRouter
from app.inference.schemas.capability import (
    CostClassification,
    ModelCapabilities,
    RoutingMode,
    TaskProfile,
    TaskTier,
)
from app.inference.schemas.model import ModelProfileInfo
from app.inference.schemas.request import ChatMessage, InferenceRequest, RoutingRequirement


def make_db(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


def test_all_seven_providers_registered():
    assert set(INFERENCE_PROVIDER_TYPES) == {
        "ollama",
        "groq",
        "gemini",
        "sambanova",
        "openrouter",
        "cloudflare",
        "nvidia_nim",
    }
    adapters = build_default_inference_providers()
    assert set(adapters.keys()) == set(INFERENCE_PROVIDER_TYPES)


@pytest.mark.asyncio
async def test_sambanova_openrouter_cloudflare_nvidia_adapters():
    # SambaNova
    def sn_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "sn-llama", "context_length": 16384}]})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "sn ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(sn_handler), base_url="https://api.sambanova.ai/v1"
    ) as client:
        sn = SambaNovaInferenceProvider(api_key="test", client=client)
        models = await sn.discover_models()
        assert models[0].model_id == "sn-llama"
        elig = await sn.get_free_eligibility("sn-llama")
        assert elig.status == FreeEligibilityStatus.UNKNOWN
        resp = await sn.generate(
            InferenceRequest(model_id="sn-llama", messages=[ChatMessage(role="user", content="hi")])
        )
        assert resp.content == "sn ok"

    # OpenRouter pricing classification & /auth/key quota
    def or_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "meta/llama-free:free",
                            "pricing": {"prompt": "0", "completion": "0"},
                            "context_length": 32768,
                        },
                        {
                            "id": "openai/paid-model",
                            "pricing": {"prompt": "0.001", "completion": "0.002"},
                            "context_length": 128000,
                        },
                    ]
                },
            )
        if req.url.path.endswith("/auth/key"):
            return httpx.Response(200, json={"data": {"limit_remaining": 0.0}})
        return httpx.Response(404)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(or_handler), base_url="https://openrouter.ai/api/v1"
    ) as client:
        orr = OpenRouterInferenceProvider(api_key="test", client=client)
        models = await orr.discover_models()
        assert len(models) == 2
        e_free = await orr.get_free_eligibility("meta/llama-free:free")
        e_paid = await orr.get_free_eligibility("openai/paid-model")
        assert e_free.status == FreeEligibilityStatus.FREE_WITH_CONDITIONS
        assert e_paid.status == FreeEligibilityStatus.PAID
        quota = await orr.get_quota()
        assert quota.remaining_balance_usd == 0.0

    # Cloudflare Workers AI
    def cf_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/ai/models/search"):
            return httpx.Response(
                200,
                json={
                    "result": [
                        {"name": "@cf/meta/llama-free", "properties": []},
                        {
                            "name": "@cf/vendor/paid-only",
                            "properties": [{"property_id": "price", "value": "paid"}],
                        },
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(cf_handler),
        base_url="https://api.cloudflare.com/client/v4/accounts/acct1",
    ) as client:
        cf = CloudflareWorkersAIProvider(api_token="tok", account_id="acct1", client=client)
        models = await cf.discover_models()
        assert len(models) == 2
        assert (await cf.get_free_eligibility("@cf/meta/llama-free")).status == (
            FreeEligibilityStatus.FREE_WITH_CONDITIONS
        )
        assert (await cf.get_free_eligibility("@cf/vendor/paid-only")).status == (
            FreeEligibilityStatus.PAID
        )

    # NVIDIA NIM
    def nv_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "nvidia/llama-3.1"}]})
        return httpx.Response(404)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(nv_handler),
        base_url="https://integrate.api.nvidia.com/v1",
    ) as client:
        nv = NvidiaNIMInferenceProvider(api_key="test", client=client)
        models = await nv.discover_models()
        assert models[0].model_id == "nvidia/llama-3.1"
        assert (await nv.get_free_eligibility("nvidia/llama-3.1")).status == (
            FreeEligibilityStatus.FREE_WITH_CONDITIONS
        )


def test_strict_free_only_eligibility_and_l4_guard(tmp_path: Path):
    eng, db = make_db(tmp_path / "elig.db")
    engine = EligibilityEngine()

    caps = ModelCapabilities(
        streaming=True,
        structured_output=True,
        code_generation=True,
        supported_profiles=(TaskProfile.TEST_GENERATION, TaskProfile.SMALL_WORKER),
    )
    local_small = ModelProfileInfo(
        provider_type="ollama",
        model_id="gemma3:1b",
        display_name="gemma3:1b",
        context_limit=8192,
        capabilities=caps,
        execution_location="local",
        cost_classification=CostClassification.FREE_LOCAL,
        privacy_tier="local",
        size_bytes=815_000_000,
        verified_at=datetime.now(UTC),
    )
    unknown_hosted = ModelProfileInfo(
        context_limit=32768,
        provider_type="sambanova",
        model_id="sn-unknown",
        display_name="sn-unknown",
        capabilities=caps,
        execution_location="hosted",
        cost_classification=CostClassification.UNKNOWN,
        privacy_tier="hosted",
    )
    paid_hosted = ModelProfileInfo(
        context_limit=32768,
        provider_type="openrouter",
        model_id="paid",
        display_name="paid",
        capabilities=caps,
        execution_location="hosted",
        cost_classification=CostClassification.PAID,
        privacy_tier="hosted",
    )

    assert engine.is_allowed_in_strict_free(engine.evaluate(local_small))[0] is True
    assert engine.is_allowed_in_strict_free(engine.evaluate(unknown_hosted))[0] is False
    assert engine.is_allowed_in_strict_free(engine.evaluate(paid_hosted))[0] is False
    assert (
        engine.is_allowed_in_strict_free(engine.evaluate(local_small, is_trial_credits=True))[0]
        is True
    )
    assert (
        engine.is_allowed_in_strict_free(engine.evaluate(unknown_hosted, is_trial_credits=True))[0]
        is False
    )

    router = InferenceRouter(db)
    # FREE_ONLY selects local_small and excludes unknown + paid
    plan = router.route(
        RoutingRequirement(mode=RoutingMode.FREE_ONLY, task_type="test_generation"),
        models=[local_small, unknown_hosted, paid_hosted],
    )
    assert plan.selected is not None
    assert plan.selected.model_id == "gemma3:1b"
    excl = {e["model"]: e["reason"] for e in plan.excluded}
    assert "strict_free_only_blocks:unknown" in excl["sn-unknown"]
    assert "strict_free_only_blocks:paid" in excl["paid"]

    # L4 task excludes small local model and signals escalation to senior coding agent
    l4_plan = router.route(
        RoutingRequirement(
            mode=RoutingMode.FREE_ONLY,
            task_type="complex_reasoning",
            task_tier=TaskTier.L4,
        ),
        models=[local_small],
    )
    assert l4_plan.selected is None
    assert l4_plan.escalate_to_coding_agent is True

    # ModelHealthMonitor circuit breaker
    hm = ModelHealthMonitor()
    assert hm.is_healthy("ollama", "gemma3:1b") is True
    hm.record_failure("ollama", "gemma3:1b", "e1")
    assert hm.get("ollama", "gemma3:1b").status == "DEGRADED"
    hm.record_failure("ollama", "gemma3:1b", "e2")
    hm.record_failure("ollama", "gemma3:1b", "e3")
    assert hm.is_healthy("ollama", "gemma3:1b") is False
    hm.record_success("ollama", "gemma3:1b")
    assert hm.is_healthy("ollama", "gemma3:1b") is True

    db.close()
    eng.dispose()


def test_cloudflare_account_id_rejects_unsafe_url_segments() -> None:
    with pytest.raises(ValueError, match="safe URL path segment"):
        CloudflareWorkersAIProvider(api_token="test", account_id="../attacker")
    with pytest.raises(ValueError, match="safe URL path segment"):
        CloudflareWorkersAIProvider(api_token="test", account_id="abc%2fdef")
