"""Hosted free models: blocked until a person allows each one, then really usable."""

# ruff: noqa: F811 - fixtures of other test files are used by name
from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as Fake

import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner

import app.cli as cli
from app.database.models import AuditLog, ModelEligibility, Task, WorkerRun
from app.inference.free_models import (
    HOSTED_PROVIDERS,
    approve_models,
    approved_models,
    withdraw_approvals,
)
from app.inference.providers.cloudflare.mapper import map_cloudflare_model
from app.inference.providers.groq.adapter import GroqInferenceProvider
from app.inference.providers.ollama.adapter import OllamaInferenceProvider
from app.inference.providers.openrouter.mapper import map_openrouter_model
from app.inference.registry import InferenceModelRegistry
from app.inference.router import InferenceRouter, is_chat_model
from app.inference.schemas.capability import BudgetPolicy, CostClassification, RoutingMode
from app.inference.schemas.model import ModelProfileInfo
from app.inference.schemas.request import RoutingRequirement
from app.tests.fake_agent import install_fake_agent
from app.tests.fake_ollama import real_quotes
from app.tests.test_cli_and_terminal import home, open_terminal, prepared_home  # noqa: F401
from app.tests.test_workflow_end_to_end import Terminal, agents, repo  # noqa: F401

TERMS = "https://example.com/limits"
LLAMA = "llama-3.1-8b-instant"


def hosted(provider: str = "groq", model: str = LLAMA, **values: object) -> ModelProfileInfo:
    return ModelProfileInfo(
        **{
            "provider_type": provider,
            "model_id": model,
            "display_name": model,
            "context_limit": 131_072,
            **values,
        }
    )


def allow(db: Session, provider: str = "groq", *names: str) -> None:
    models = InferenceModelRegistry(db).list_models(provider_type=provider)
    approve_models(db, [m for m in models if m.model_id in (names or (LLAMA,))], terms_url=TERMS)


def chosen(db: Session, mode: RoutingMode = RoutingMode.FREE_ONLY) -> str | None:
    need = RoutingRequirement(
        task_type="code_explanation",
        input_tokens_estimate=1000,
        max_output_tokens=512,
        budget_policy=BudgetPolicy.FREE_ONLY,
        mode=mode,
    )
    plan = InferenceRouter(db).route(need, persist=False)
    return plan.selected.model_id if plan.selected else None


@pytest.mark.parametrize("provider", HOSTED_PROVIDERS)
def test_blocked_until_allowed_and_again_afterwards(provider: str, production_db: Session) -> None:
    cost = CostClassification.FREE_TIER_UNVERIFIED
    registry = InferenceModelRegistry(production_db)
    registry.upsert_model(hosted(provider, cost_classification=cost))
    assert chosen(production_db) is None
    allow(production_db, provider)
    assert chosen(production_db) == LLAMA
    assert chosen(production_db, RoutingMode.LOCAL) is None
    # Finding the models again must neither lose nor store the approval in the model.
    row = registry.upsert_model(hosted(provider, cost_classification=cost))
    assert row.cost_classification == cost.value and chosen(production_db) == LLAMA
    allow(production_db, provider)  # For longer.
    assert withdraw_approvals(production_db, provider) == [LLAMA]
    assert chosen(production_db) is None
    actions = [entry.action for entry in production_db.query(AuditLog)]
    assert actions.count("free_model_allowed") == 2
    assert actions.count("free_model_withdrawn") == 1


def test_an_approval_covers_exactly_one_model_and_ends_by_itself(production_db: Session) -> None:
    registry = InferenceModelRegistry(production_db)
    for provider, name in (("groq", "a-8b"), ("groq", "b-70b"), ("gemini", "a-8b")):
        registry.upsert_model(hosted(provider, name))
    allow(production_db, "groq", "a-8b")
    found = {
        (m.provider_type, m.model_id): m.cost_classification.value for m in registry.list_models()
    }
    assert found == {
        ("groq", "a-8b"): "free_tier_verified",
        ("groq", "b-70b"): "unknown",
        ("gemini", "a-8b"): "unknown",
    }
    allow(production_db, "groq", "b-70b")
    assert set(approved_models(production_db)) == {("groq", "a-8b"), ("groq", "b-70b")}
    withdraw_approvals(production_db, "groq", "b-70b")
    assert set(approved_models(production_db)) == {("groq", "a-8b")}
    row = production_db.query(ModelEligibility).filter_by(model_id="a-8b").one()
    approval = row.conditions_json["approval"]
    assert approval["terms_url"] == TERMS and approval["price"] == "not published"
    ends = datetime.fromisoformat(approval["expires_at"])
    assert timedelta(days=29) < ends - datetime.now(UTC) <= timedelta(days=30)
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    row.conditions_json = {"approval": {**approval, "expires_at": past}}
    production_db.commit()
    assert approved_models(production_db) == {} and chosen(production_db) is None


def test_priced_models_stay_blocked(production_db: Session) -> None:
    registry = InferenceModelRegistry(production_db)
    models = [
        hosted(provider, cost_classification=CostClassification.PAID)
        for provider in HOSTED_PROVIDERS
    ]
    for name, pricing in (
        ("vendor/paid-70b", {"prompt": "0.0000001", "completion": "0"}),
        ("vendor/silent-70b", {}),
    ):
        entry = {"id": name, "context_length": 131_072, "pricing": pricing}
        models.append(map_openrouter_model(entry, configured=True, paid_authorized=False)[0])
    for info in models:
        registry.upsert_model(info)
        with pytest.raises(ValueError, match="price"):
            approve_models(production_db, [info], terms_url=TERMS)
    # A model that gets a price later is blocked, although it was allowed before.
    registry.upsert_model(hosted("groq", "later-8b"))
    allow(production_db, "groq", "later-8b")
    assert chosen(production_db) == "later-8b"
    registry.upsert_model(hosted("groq", "later-8b", cost_classification=CostClassification.PAID))
    assert chosen(production_db) is None


def test_models_for_other_purposes_are_not_asked(production_db: Session) -> None:
    others = (
        "whisper-large-v3 playai-tts canopylabs/orpheus-v1-english meta-llama/llama-guard-4-12b "
        "openai/gpt-oss-safeguard-20b meta-llama/llama-prompt-guard-2-86m gemini-embedding-001 "
        "gemini-2.5-flash-image gemini-2.5-flash-preview-tts gemini-2.0-flash-live-001 imagen-4.0 "
        "veo-3.0-generate @cf/baai/bge-m3 @cf/black-forest-labs/flux-1-schnell nvidia/nv-embed-v1 "
        "nvidia/llama-3.1-nemotron-70b-reward @cf/facebook/bart-large-cnn nvidia/parakeet-ctc-1.1b"
    ).split()
    chat = (
        "llama-3.1-8b-instant openai/gpt-oss-120b qwen/qwen3-32b gemini-2.5-flash gemma3:1b "
        "deepseek/deepseek-r1:free mistralai/mistral-small-3.2-24b-instruct:free Llama-4-Maverick "
        "@cf/meta/llama-3.3-70b-instruct-fp8-fast moonshotai/kimi-k2-instruct qwen2.5-coder:7b "
        "liveliness-7b"
    ).split()
    assert [m for m in others if is_chat_model(hosted(model=m))] == []
    assert [m for m in chat if not is_chat_model(hosted(model=m))] == []
    registry = InferenceModelRegistry(production_db)
    for name in others:
        registry.upsert_model(hosted(model=name))
    allow(production_db, "groq", *others)
    assert chosen(production_db) is None


@pytest.mark.parametrize(
    ("value", "limit"), [("24000", 24000), ("0", None), ("many", None), (None, None)]
)
def test_cloudflare_window_is_read_but_never_guessed(value: object, limit: int | None) -> None:
    entry = {"name": "@cf/m", "properties": [{"property_id": "context_window", "value": value}]}
    info, _ = map_cloudflare_model(entry, configured=True, paid_authorized=False)
    assert info.context_limit == limit


# -- confirming ------------------------------------------------------------------------------


def test_nobody_but_a_person_at_a_terminal_can_allow_a_model(
    production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "db", lambda: production_db)

    def run(*words: str) -> tuple[int, str]:
        result = CliRunner().invoke(cli.app, ["models", "allow", *words], input="y\n")
        return result.exit_code, " ".join(result.output.split())

    code, said = run("groq", LLAMA)
    assert code == 2 and "agentos connect groq" in said
    InferenceModelRegistry(production_db).upsert_model(hosted())
    code, said = run("groq", LLAMA)
    assert code == 2 and "Only a person at a terminal" in said
    assert run("ollama")[0] == 2
    assert approved_models(production_db) == {}


@pytest.mark.parametrize(
    ("words", "typed", "answer", "allowed"),
    [
        ((), "2", "y", ["b-8b"]),
        ((), "1, 2", "y", ["a-8b", "b-8b"]),
        ((), "1", "", []),
        ((), "9", None, []),
        ((), "", None, []),
        (("b-8b",), None, "y", ["b-8b"]),
    ],
)
def test_allowing_models_at_a_real_terminal(
    words: tuple[str, ...],
    typed: str | None,
    answer: str | None,
    allowed: list[str],
    tmp_path: Path,
    home: Path,
    open_terminal,
) -> None:
    from app.database.session import create_agentos_engine, create_session_factory

    engine = create_agentos_engine(cli_database=home / "agentos.db")
    db = create_session_factory(engine)()
    for name in ("a-8b", "b-8b", "whisper-large"):
        InferenceModelRegistry(db).upsert_model(hosted(model=name))
    term = open_terminal(tmp_path, "models", "allow", "groq", *words, columns=120)
    if typed is not None:
        listed = term.expect("separated by commas")
        assert "whisper" not in listed and "not published" in listed
        term.type(typed + "\n")
    if answer is not None:
        asked = " ".join(term.expect("Esc not now").split())
        assert "no payment method" in asked and "use them for training" in asked, asked
        time.sleep(0.35)  # As long as a person needs at least.
        term.type(answer + "\n")
    code = term.wait()
    db.expire_all()
    found = sorted(model for _provider, model in approved_models(db))
    db.close()
    engine.dispose()
    assert found == allowed and (code == 0) is bool(allowed), term.recent


@pytest.mark.parametrize("action", ["connect", "disconnect"])
def test_another_key_needs_new_approvals(
    action: str, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from app.credentials.onboarding import ProviderOnboardingService

    service = ProviderOnboardingService(
        production_db, inference_providers_factory=lambda *_a, **_k: {}
    )
    monkeypatch.setattr(service.credentials, "add_credential", lambda *_a, **_k: None)
    monkeypatch.setattr(service.credentials, "disconnect_provider", lambda *_a, **_k: None)
    InferenceModelRegistry(production_db).upsert_model(hosted())
    allow(production_db)
    if action == "connect":
        with pytest.raises(ValueError):  # There is no adapter to try the key with.
            asyncio.run(service.connect_provider("groq", secrets={"api_key": "made-up"}))
    else:
        service.disconnect_provider("groq")
    assert approved_models(production_db) == {}


# -- the whole way ---------------------------------------------------------------------------


def _packet(asked: str) -> dict:
    """What a worker was given. Other requests are plain text."""
    try:
        return json.JSONDecoder().raw_decode(asked)[0]
    except ValueError:
        return {}


class FakeGroq:
    """Stands in for the client of the Groq package. Nothing leaves this computer."""

    def __init__(self, answer: str) -> None:
        self.sent: list[dict] = []
        self.edits: list[dict[str, str]] = []  # What it proposes where a change is asked for.

        async def models() -> Fake:
            return Fake(data=[Fake(id=LLAMA, context_window=131_072)])

        async def create(**kwargs: object) -> Fake:
            self.sent.append(kwargs)
            asked = kwargs["messages"][-1]["content"]
            if '"responds_to_question"' in asked:
                content = json.dumps({"responds_to_question": True})
            else:
                packet = _packet(asked)
                example = packet.get("output_contract", {}).get("reply_with_json_like", {})
                reply = {"answer": answer, "criteria": [], "confidence": 0.9}
                if "quotes" in example:
                    reply["quotes"] = real_quotes(packet)
                # New files are asked for as whole texts. An answer in JSON is understood as well.
                whole = "form" in packet.get("output_contract", {})
                if ("edits" in example or whole) and self.edits:
                    reply = {"summary": "The change.", "edits": self.edits}
                content = json.dumps(reply)
            message = Fake(content=content, tool_calls=None)
            usage = Fake(prompt_tokens=400, completion_tokens=40, total_tokens=440)
            reply = Fake(choices=[Fake(message=message, finish_reason="stop")], usage=usage)
            return Fake(headers={}, parse=lambda: reply)

        self.models = Fake(list=models)
        self.chat = Fake(completions=Fake(with_raw_response=Fake(create=create)))


def test_question_answered_by_an_allowed_hosted_model(
    repo: Path,
    agents: Path,
    production_db: Session,
    monkeypatch,
) -> None:
    client = FakeGroq("src/calc.py defines add, which returns the sum of both arguments.")

    def adapters(*_args: object, **_kwargs: object) -> dict:
        groq = GroqInferenceProvider(api_key="made-up", client=client)
        return {"ollama": OllamaInferenceProvider(), "groq": groq}

    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:9")
    monkeypatch.setattr("app.inference.discovery.build_default_inference_providers", adapters)
    log = install_fake_agent(agents, "copilot", [])
    InferenceModelRegistry(production_db).upsert_model(hosted())
    term = Terminal(production_db, repo)
    assert "groq (no model allowed yet)" in term.type("/status")
    term.type("How does the calc module add numbers?")
    refused = " ".join(term.type("/run").split())
    assert "agentos models allow groq" in refused, refused
    assert client.sent == [], "nothing may be sent before the person allowed it"

    allow(production_db)
    turns = log.read_text()
    term.type("/plan --new How does the calc module add numbers?")
    out = term.type("/run")
    assert "returns the sum" in out and "440" in out, out
    assert "No senior credit used" in out
    assert log.read_text() == turns, "no senior agent may start"
    assert client.sent and "def add(a, b)" in client.sent[0]["messages"][-1]["content"]
    assert "Free models: groq" in term.type("/status")
    assert production_db.query(Task).filter_by(role_required="objective").count() == 2


@pytest.mark.parametrize(
    ("cost", "confirmed", "asked"),
    [
        (CostClassification.PAID, True, False),
        (CostClassification.UNKNOWN, False, False),
        (None, True, False),
        (CostClassification.UNKNOWN, True, True),
    ],
)
def test_a_direct_request_follows_the_same_rules(
    cost: CostClassification | None,
    confirmed: bool,
    asked: bool,
    production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeGroq("Hello.")
    groq = GroqInferenceProvider(api_key="made-up", client=client)
    monkeypatch.setattr(cli, "db", lambda: production_db)
    monkeypatch.setattr(cli, "build_default_inference_providers", lambda *_a, **_k: {"groq": groq})
    if cost is not None:
        InferenceModelRegistry(production_db).upsert_model(hosted(cost_classification=cost))
    if confirmed and cost == CostClassification.UNKNOWN:
        allow(production_db)
    command = ["inference", "run", LLAMA, "Hi", "--provider", "groq"]
    result = CliRunner().invoke(cli.app, command)
    assert (result.exit_code == 0) is asked, result.output
    assert len(client.sent) == int(asked)
    if not asked:
        assert "was not asked" in result.output


def test_a_model_that_reports_a_cost_is_blocked_at_once(production_db: Session) -> None:
    import asyncio

    from app.inference.mock_provider import MockInferenceProvider
    from app.inference.schemas.request import ChatMessage
    from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError

    class Charging(MockInferenceProvider):
        provider_type = "groq"

        async def generate(self, request):
            response = await super().generate(request)
            usage = response.usage.model_copy(update={"actual_cost_usd": 0.0001})
            return response.model_copy(update={"usage": usage})

    InferenceModelRegistry(production_db).upsert_model(hosted())
    allow(production_db)
    pool = InferenceWorkerPool(production_db, {"groq": Charging(provider_type="groq")})

    def ask() -> None:
        need = RoutingRequirement(task_type="general_reasoning", max_output_tokens=64)
        messages = [ChatMessage(role="user", content="Hi")]
        asyncio.run(pool.execute_routed(requirement=need, messages=messages))

    ask()
    assert approved_models(production_db) == {}
    with pytest.raises(NoEligibleModelError):
        ask()
    assert production_db.query(WorkerRun).count() == 1
