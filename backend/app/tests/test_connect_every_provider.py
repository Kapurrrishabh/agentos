"""`agentos connect` from the typed key to the last line, with each provider's real client.

Only the network is replaced, by answers shaped like the ones the providers send.
"""

from __future__ import annotations

import ast
import enum
import importlib
import json
import pkgutil
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

import app
from app import cli
from app.credentials.onboarding import _map_cost_to_eligibility
from app.inference.eligibility import FreeEligibilityStatus
from app.inference.free_models import approve_models
from app.inference.registry import InferenceModelRegistry
from app.inference.schemas.capability import CostClassification
from app.tests.test_phase2_onboarding_credentials import InMemoryTestKeyring

KEY = "synthetic-key-0123456789abcdefghij"
OPENAI_LIST = {
    "object": "list",
    "data": [
        {
            "id": "big-1", "object": "model", "created": 1, "owned_by": "x", "active": True,
            "context_window": 131072, "context_length": 131072,
        }
    ],
}  # fmt: skip
FREE = {"id": "big-1", "name": "Big", "context_length": 131072}
ANSWERS = {
    "groq": OPENAI_LIST,
    "sambanova": OPENAI_LIST,
    "nvidia_nim": {"object": "list", "data": [{"id": "big-1", "object": "model"}]},
    "openrouter": {
        "data": [
            {**FREE, "id": "big-1:free", "pricing": {"prompt": "0", "completion": "0"}},
            {**FREE, "id": "paid-1", "pricing": {"prompt": "0.1", "completion": "0.2"}},
        ]
    },
    "gemini": {
        "models": [
            {
                "name": "models/big-1", "displayName": "Big", "inputTokenLimit": 1048576,
                "outputTokenLimit": 65536, "supportedGenerationMethods": ["generateContent"],
            }
        ]
    },
    "cloudflare": {
        "success": True, "errors": [], "messages": [],
        "result": [
            {
                "id": "u-1", "name": "@cf/x/big-1", "task": {"name": "Text Generation"},
                "properties": [{"property_id": "context_window", "value": "128000"}],
            }
        ],
    },
}  # fmt: skip


@pytest.fixture
def terminal(production_db, monkeypatch: pytest.MonkeyPatch):
    """Types at a terminal, with a Keychain in memory. Returns the requests that were sent."""
    ring, sent, answer = InMemoryTestKeyring(), [], {"status": 200, "body": {}}
    from app.credentials import manager, onboarding

    usual = manager.CredentialManager

    def credentials(session, **_other):
        return usual(session, keyring_backend=ring, allow_test_backend=True)

    async def reply(_self, request: httpx.Request) -> httpx.Response:
        sent.append(request)
        body = json.dumps(answer["body"]).encode()
        kind = {"content-type": "application/json"}
        return httpx.Response(answer["status"], content=body, headers=kind, request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", reply)
    monkeypatch.setattr(cli, "db", lambda: production_db)
    monkeypatch.setattr(cli, "CredentialManager", credentials)
    monkeypatch.setattr(onboarding, "CredentialManager", credentials)
    monkeypatch.setattr(cli.TerminalPromptDriver, "is_interactive", lambda _self: True)

    async def nobody() -> list:
        return []

    monkeypatch.setattr(onboarding, "discover_providers", nobody)
    return sent, answer


def needs_package(name: str) -> None:
    """Groq and Gemini are used through their own packages, which are optional."""
    package = {"groq": "groq", "gemini": "google.genai"}.get(name)
    if package:
        pytest.importorskip(package)


def run(*words: str, typed: str = "") -> str:
    result = CliRunner().invoke(cli.app, list(words), input=typed)
    assert result.exit_code == 0, (words, result.output, result.exception)
    return " ".join(result.output.split())


@pytest.mark.parametrize("name", sorted(ANSWERS))
def test_connecting_works_to_the_last_line(name: str, terminal, production_db) -> None:
    needs_package(name)
    sent, answer = terminal
    answer["body"] = ANSWERS[name]
    typed = f"{KEY}\n" + ("0123456789abcdef0123456789abcdef\n" if name == "cloudflare" else "")
    shown = run("connect", name, typed=typed)
    assert "Healthy" in shown and f"agentos models allow {name}" in shown, shown
    assert KEY not in shown and sent, "the key is used, and never shown"
    assert all(KEY not in str(request.url) for request in sent)
    assert "Healthy" in run("providers", "inspect", name)
    assert "big-1" in run("models", "discover", "--all")
    known = InferenceModelRegistry(production_db).list_models(provider_type=name)
    assert known and all(m.cost_classification != CostClassification.FREE_LOCAL for m in known)
    run("providers", "list")


@pytest.mark.parametrize("name", ["gemini", "groq", "openrouter", "sambanova", "cloudflare"])
def test_a_wrong_key_is_explained(name: str, terminal) -> None:
    needs_package(name)
    _sent, answer = terminal
    answer.update(status=401, body={"error": {"message": "invalid key", "code": 401}})
    typed = f"{KEY}\n" + ("0123456789abcdef0123456789abcdef\n" if name == "cloudflare" else "")
    shown = run("connect", name, typed=typed)
    assert "Healthy" not in shown and KEY not in shown, shown
    assert "does not work yet" in shown and "models allow" not in shown, shown


def test_a_new_key_replaces_the_old_one(terminal, production_db) -> None:
    from app.database.models import ProviderCredential

    sent, answer = terminal
    answer["body"] = ANSWERS["openrouter"]
    run("connect", "openrouter", typed=f"{KEY}\n")
    models = InferenceModelRegistry(production_db).list_models(provider_type="openrouter")
    approve_models(production_db, models[:1], terms_url="https://example.com")
    sent.clear()
    newer = KEY.replace("synthetic", "replaced1")
    assert "Healthy" in run("connect", "openrouter", typed=f"{newer}\n")
    used = {request.headers.get("authorization", "") for request in sent}
    assert used == {f"Bearer {newer}"}, "only the new key is used"
    row = production_db.query(ProviderCredential).filter_by(provider_type="openrouter").one()
    production_db.refresh(row)
    assert row.rotated_at and row.revoked_at is None
    after = InferenceModelRegistry(production_db).list_models(provider_type="openrouter")
    allowed = [m for m in after if m.cost_classification == CostClassification.FREE_TIER_VERIFIED]
    assert not allowed, "models have to be allowed again after a new key"


@pytest.mark.parametrize("name", ["tavily", "brave_search", "exa"])
def test_a_search_key_says_how_to_go_on(name: str, terminal) -> None:
    shown = run("connect", name, typed=f"{KEY}\n")
    assert f"models allow-search {name}" in shown and "not available" not in shown, shown


def test_an_allowed_model_is_shown_as_free(terminal, production_db) -> None:
    _sent, answer = terminal
    answer["body"] = ANSWERS["sambanova"]
    run("connect", "sambanova", typed=f"{KEY}\n")
    models = InferenceModelRegistry(production_db).list_models(provider_type="sambanova")
    approve_models(production_db, models, terms_url="https://example.com")
    run("providers", "inspect", "sambanova")
    again = InferenceModelRegistry(production_db).list_models(provider_type="sambanova")
    assert [m.cost_classification for m in again] == [CostClassification.FREE_TIER_VERIFIED]


def test_every_kind_of_cost_has_a_state() -> None:
    from types import SimpleNamespace

    expected = {
        CostClassification.FREE_LOCAL: FreeEligibilityStatus.FREE_VERIFIED,
        CostClassification.FREE_TIER_VERIFIED: FreeEligibilityStatus.FREE_VERIFIED,
        CostClassification.FREE_TIER_UNVERIFIED: FreeEligibilityStatus.FREE_WITH_CONDITIONS,
        CostClassification.PAID: FreeEligibilityStatus.PAID,
        CostClassification.UNKNOWN: FreeEligibilityStatus.UNKNOWN,
    }
    assert set(expected) == set(CostClassification)
    for cost, state in expected.items():
        assert _map_cost_to_eligibility([SimpleNamespace(cost_classification=cost)]) == state


def test_every_name_of_an_enum_exists() -> None:
    """A wrong one is only noticed when its line runs, which for `connect` was too late."""
    enums: dict[tuple[str, str], type[enum.Enum]] = {}
    for found in pkgutil.walk_packages(app.__path__, "app."):
        if ".tests" in found.name:
            continue
        for name, value in vars(importlib.import_module(found.name)).items():
            if isinstance(value, type) and issubclass(value, enum.Enum):
                enums[found.name, name] = value
    root, wrong, checked = Path(app.__path__[0]), [], 0
    for path in root.rglob("*.py"):
        place = path.relative_to(root.parent)
        if "tests" in place.parts:
            continue
        module = ".".join(place.with_suffix("").parts).removesuffix(".__init__")
        nodes = list(ast.walk(ast.parse(path.read_text(encoding="utf-8"))))
        imported = {
            alias.asname or alias.name: (node.module, alias.name)
            for node in nodes
            if isinstance(node, ast.ImportFrom) and node.module
            for alias in node.names
        }
        for node in nodes:
            if not (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)):
                continue
            name = node.value.id
            kind = enums.get((module, name)) or enums.get(imported.get(name, ("", "")))
            if kind is not None:
                checked += 1
                if not hasattr(kind, node.attr):
                    wrong.append(f"{place}:{node.lineno} {name}.{node.attr}")
    assert checked > 1_000 and not wrong, wrong


CHAT = {
    "id": "c1", "object": "chat.completion", "created": 1, "model": "big-1",
    "choices": [
        {
            "index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": "A new sorted list."},
        }
    ],
    "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
}  # fmt: skip
SAID = {
    "gemini": {
        "candidates": [
            {
                "content": {"role": "model", "parts": [{"text": "A new sorted list."}]},
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": {
            "promptTokenCount": 12, "candidatesTokenCount": 5, "totalTokenCount": 17,
        },
    },
}  # fmt: skip


def ask(session, name: str):
    """One question through the same pool that every step of AgentOS uses."""
    import asyncio

    from app.inference.discovery import build_default_inference_providers
    from app.inference.schemas.capability import BudgetPolicy, RoutingMode
    from app.inference.schemas.request import ChatMessage, RoutingRequirement
    from app.inference.worker_pool import InferenceWorkerPool

    models = InferenceModelRegistry(session).list_models(provider_type=name)
    models = [m for m in models if "big-1" in m.model_id]
    approve_models(session, models, terms_url="https://example.com")
    models = InferenceModelRegistry(session).list_models(provider_type=name)

    async def run_it():
        adapters = build_default_inference_providers(
            credential_manager=cli.CredentialManager(session)
        )
        try:
            return await InferenceWorkerPool(session, adapters).execute_routed(
                requirement=RoutingRequirement(
                    mode=RoutingMode.FREE_ONLY,
                    budget_policy=BudgetPolicy.FREE_ONLY,
                    timeout_seconds=1,
                ),
                messages=[ChatMessage(role="user", content="What does sorted() return?")],
                models=[m for m in models if "big-1" in m.model_id][:1],
            )
        finally:
            for adapter in adapters.values():
                await adapter.close()

    return asyncio.run(run_it())


ANSWERING = ["gemini", "groq", "openrouter", "sambanova", "cloudflare"]


@pytest.mark.parametrize("name", ANSWERING)
def test_every_real_client_answers(name: str, terminal, production_db) -> None:
    needs_package(name)
    sent, answer = terminal
    answer["body"] = ANSWERS[name]
    typed = f"{KEY}\n" + ("0123456789abcdef0123456789abcdef\n" if name == "cloudflare" else "")
    run("connect", name, typed=typed)
    answer["body"] = SAID.get(name, CHAT)
    sent.clear()
    response, _plan = ask(production_db, name)
    assert response.content == "A new sorted list." and response.usage.total_tokens == 17
    assert len(sent) == 1


@pytest.mark.parametrize("name", ANSWERING)
@pytest.mark.parametrize("trouble", ["silence", "overloaded"])
def test_a_provider_in_trouble_is_left_alone_for_a_while(
    name: str, trouble: str, terminal, production_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from app.inference import worker_pool
    from app.inference.base import InferenceError
    from app.inference.rate_limiter import RateLimiter

    needs_package(name)
    sent, answer = terminal
    answer["body"] = ANSWERS[name]
    typed = f"{KEY}\n" + ("0123456789abcdef0123456789abcdef\n" if name == "cloudflare" else "")
    run("connect", name, typed=typed)
    monkeypatch.setattr(worker_pool, "GRACE_SECONDS", 0.1)
    if trouble == "silence":

        async def silence(_self, _request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(3600)
            raise AssertionError

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", silence)
    else:
        answer.update(status=503, body={"error": {"code": 503, "message": "high demand"}})
    with pytest.raises(InferenceError) as failed:
        ask(production_db, name)
    known = InferenceModelRegistry(production_db).list_models(provider_type=name)
    model = next(m.model_id for m in known if "big-1" in m.model_id)
    assert RateLimiter(production_db).cooldown_until(name, model), failed.value.info
    if trouble == "silence":
        assert "did not answer within 1 seconds" in failed.value.info.message


def test_a_busy_model_behind_openrouter_is_explained() -> None:
    from app.security.plain_error import plain_error

    said = '{"error":{"message":"Provider returned error","code":429,"metadata":{"raw":"glm is '
    said += 'temporarily rate-limited upstream. Please retry shortly, or add your own provider key'
    assert plain_error(said) == "glm is temporarily rate-limited upstream. Please retry shortly"


def test_a_refused_account_is_not_asked_again_until_there_is_a_new_key(
    terminal, production_db
) -> None:
    from app.inference.base import InferenceError
    from app.inference.rate_limiter import RateLimiter
    from app.inference.worker_pool import NoEligibleModelError

    sent, answer = terminal
    from datetime import timedelta

    from app.database.models import Provider
    from app.routing.senior_pool import SeniorPool

    name = "sambanova:big-1"
    production_db.add(Provider(provider_type=name, display_name=name))
    production_db.commit()
    SeniorPool(production_db).mark_unavailable(name, "key refused", wait=timedelta(hours=1))
    answer["body"] = ANSWERS["sambanova"]
    run("connect", "sambanova", typed=f"{KEY}\n")
    assert SeniorPool(production_db).unavailable_until(name) is None
    answer.update(status=402, body={"error": {"message": "A payment method is required."}})
    with pytest.raises(InferenceError, match="payment method"):
        ask(production_db, "sambanova")
    left = InferenceModelRegistry(production_db).list_models(provider_type="sambanova")
    assert all(m.cost_classification != CostClassification.FREE_TIER_VERIFIED for m in left)
    sent.clear()
    with pytest.raises(NoEligibleModelError):
        ask(production_db, "sambanova")
    assert not sent, "it is not asked a second time"
    answer.update(status=200, body=ANSWERS["sambanova"])
    run("connect", "sambanova", typed=f"{KEY}2\n")
    assert RateLimiter(production_db).cooldown_until("sambanova", "big-1") is None
