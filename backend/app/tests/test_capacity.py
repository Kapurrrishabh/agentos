"""As many free workers side by side as the accounts can take, and never more than three."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.database.models import RateLimitEvent
from app.database.session import create_session_factory
from app.inference.base import InferenceError
from app.inference.capacity import Places, places_of, workers_beside
from app.inference.registry import InferenceModelRegistry
from app.inference.schemas.capability import RoutingMode
from app.inference.schemas.model import ModelProfileInfo
from app.inference.schemas.request import ChatMessage, InferenceRequest, RoutingRequirement
from app.inference.schemas.response import InferenceResponse
from app.inference.schemas.usage import ModelUsage
from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError
from app.orchestration.tree import Question, Tree
from app.services.private_files import PrivateFiles
from app.services.tree_work import TreeWork
from app.tests.test_free_models import allow, hosted
from app.tests.test_workflow_end_to_end import git


def accounts(db: Session, *names: str) -> list[ModelProfileInfo]:
    registry = InferenceModelRegistry(db)
    for name in names:
        registry.upsert_model(hosted(provider=name))
        allow(db, provider=name)
    return registry.list_models()


def refuses(
    db: Session,
    name: str,
    ago: timedelta,
    seconds: float = 1.0,
    model: str | None = "other",
) -> None:
    db.add(
        RateLimitEvent(
            provider_type=name,
            model_id=model,
            limit_type="429",
            retry_after_seconds=seconds,
            observed_at=datetime.now(UTC) - ago,
        )
    )
    db.commit()


@pytest.mark.parametrize(
    ("names", "limited", "workers"),
    [
        ((), (), 1),
        (("groq",), (), 2),
        (("groq",), ("groq",), 1),
        (("groq", "gemini"), (), 3),
        (("groq", "gemini"), ("groq",), 3),
        (("groq", "gemini"), ("groq", "gemini"), 2),
        (("groq", "gemini", "cloudflare"), ("groq", "gemini", "cloudflare"), 3),
    ],
)
def test_the_number_follows_the_accounts(
    names: tuple[str, ...], limited: tuple[str, ...], workers: int, production_db: Session
) -> None:
    models = accounts(production_db, *names)
    for name in limited:
        refuses(production_db, name, timedelta(minutes=10))
    assert workers_beside(production_db, models) == workers


def test_an_old_refusal_and_a_resting_account(production_db: Session) -> None:
    models = accounts(production_db, "groq", "gemini")
    refuses(production_db, "groq", timedelta(hours=3))
    assert workers_beside(production_db, models) == 3, "that was long ago"
    refuses(production_db, "groq", timedelta(0), seconds=900, model=None)
    assert workers_beside(production_db, models) == 2, "groq rests now, so only gemini counts"


# -- two questions about the finished text ---------------------------------------------------------


def _judge(db: Session, tmp_path: Path, answers: list[object]) -> tuple[TreeWork, list[str]]:
    asked: list[str] = []

    async def routed(**request: object) -> object:
        packet = json.loads(request["messages"][-1].content)  # type: ignore[index]
        asked.append("sentences" if "sentences" in packet else "questions")
        await asyncio.sleep(0)
        asked.append("done")
        answer = answers.pop(0) if answers else NoEligibleModelError("none")
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(content=json.dumps(answer), structured_output=None), None

    registry = InferenceModelRegistry(db)
    pool = SimpleNamespace(registry=registry, execute_routed=routed)
    git(tmp_path, "init", "-q")
    (tmp_path / "brand.md").write_text("It is free.")
    judge = object.__new__(TreeWork)
    judge.root, judge.tree, judge.heard, judge.entries = tmp_path, None, False, []
    judge.authors, judge.private = {}, PrivateFiles("Write it", tmp_path)
    judge.task = SimpleNamespace(id="t" * 36, description="x\nObjective: Write it")  # type: ignore[assignment]
    judge.step = SimpleNamespace(  # type: ignore[assignment]
        db=db, pool=pool, routing_mode=RoutingMode.FREE_ONLY,
        found_before=lambda _t: "", hints=lambda *_a: "",
    )  # fmt: skip
    return judge, asked


YES = {"answers": [{"n": 1, "yes": True, "why": "", "from": "L1"}]}
TREE = Tree(questions=[Question(file="a.md", ask="Is it friendly?")])


@pytest.mark.parametrize(("names", "together"), [(["groq"], False), (["groq", "gemini"], True)])
def test_one_busy_account_gets_one_question_at_a_time(
    names: list[str], together: bool, production_db: Session, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Both at once were refused, and nobody had read the sentences."""
    monkeypatch.setattr("app.services.tree_work.asked_before", lambda *_a: "")
    monkeypatch.setattr("app.services.tree_work.notes_about_photos", lambda *_a: {})
    monkeypatch.setattr("app.services.tree_work.about_photos", lambda *_a: "")
    accounts(production_db, *names)
    refuses(production_db, "groq", timedelta(minutes=10))
    judge, asked = _judge(production_db, tmp_path, [YES, YES])
    asyncio.run(judge._judged(TREE, {"a.md": "It is free."}))
    in_turn = ["sentences", "done", "questions", "done"]
    assert (asked != in_turn) is together and sorted(asked) == sorted(in_turn)
    assert {item.result for item in judge.entries} == {"ok"}


@pytest.mark.parametrize(("seconds", "answered"), [(1.0, True), (3600.0, False)])
def test_a_limit_of_the_minute_is_waited_for(
    seconds: float, answered: bool, production_db: Session, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr("app.services.tree_work.asked_before", lambda *_a: "")
    monkeypatch.setattr("app.services.tree_work.notes_about_photos", lambda *_a: {})
    monkeypatch.setattr("app.services.tree_work.about_photos", lambda *_a: "")
    accounts(production_db, "groq")
    refuses(production_db, "groq", timedelta(0), seconds, model=None)
    judge, asked = _judge(production_db, tmp_path, [NoEligibleModelError("busy"), YES])
    asyncio.run(judge._claims({"a.md": "It is free."}))
    assert [item.result for item in judge.entries] == ["ok" if answered else "open"]
    assert asked.count("sentences") == (2 if answered else 1)


def test_a_short_wait_never_becomes_a_long_one(
    production_db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shortest pause ended between two looks, and the next one was a day."""
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    judge, _asked = _judge(production_db, tmp_path, [])
    waits = iter([0.5, 900.0, 900.0])
    monkeypatch.setattr(judge, "_free_again", lambda: next(waits))
    monkeypatch.setattr("app.services.tree_work.asyncio.sleep", sleep)
    assert asyncio.run(judge._second_opinion({"sentences": []})) is None
    assert max(slept) <= 0.5


def test_a_long_text_waits_for_its_turn_too(
    production_db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its sentences go out in two requests."""
    monkeypatch.setattr("app.services.tree_work.asked_before", lambda *_a: "")
    monkeypatch.setattr("app.services.tree_work.notes_about_photos", lambda *_a: {})
    monkeypatch.setattr("app.services.tree_work.about_photos", lambda *_a: "")
    accounts(production_db, "groq")
    refuses(production_db, "groq", timedelta(minutes=10))
    judge, asked = _judge(production_db, tmp_path, [YES, YES, YES])
    text = "\n".join(f"Sentence number {n} says something." for n in range(30))
    asyncio.run(judge._judged(TREE, {"a.md": text}))
    assert asked == ["sentences", "done", "sentences", "done", "questions", "done"]


# -- one account is not everybody's first choice ---------------------------------------------------


async def _four(places: Places, db: Session, order: list[str]) -> list[str]:
    """Four requests that choose like the pool: the first account that is not full."""
    went: list[str] = []

    async def one() -> None:
        name = next((n for n in order if not places.is_full(db, n)), order[0])
        with places.chosen(name):
            async with places.turn(db, name):
                went.append(name)
                busy = [places._now().active.get(n, 0) for n in order]
                most = [places_of(db, n) for n in order]
                assert all(now <= limit for now, limit in zip(busy, most, strict=True))
                await asyncio.sleep(0.01)

    await asyncio.gather(*(one() for _ in range(4)))
    assert not any(places._now().active.values()) and not any(places._now().wanted.values())
    return went


def test_the_work_is_spread_over_the_accounts(production_db: Session) -> None:
    accounts(production_db, "groq", "gemini")
    went = asyncio.run(_four(Places(), production_db, ["gemini", "groq"]))
    assert sorted(went) == ["gemini", "gemini", "groq", "groq"]
    refuses(production_db, "gemini", timedelta(minutes=10))
    went = asyncio.run(_four(Places(), production_db, ["gemini", "groq"]))
    assert went.count("groq") == 2 and went[0] == "gemini", "one at a time, and the rest elsewhere"


def test_a_request_that_is_stopped_gives_its_place_back(production_db: Session) -> None:
    accounts(production_db, "groq")

    async def stopped() -> None:
        places = Places()

        async def hold() -> None:
            async with places.turn(production_db, "ollama"):
                await asyncio.sleep(60)

        first, second = asyncio.create_task(hold()), asyncio.create_task(hold())
        await asyncio.sleep(0.01)
        second.cancel()
        first.cancel()
        await asyncio.gather(first, second, return_exceptions=True)
        async with asyncio.timeout(1), places.turn(production_db, "ollama"):
            assert places._now().active["ollama"] == 1

    asyncio.run(stopped())


def test_two_workers_with_their_own_pools_go_to_two_accounts(
    production_db: Session, production_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With Groq and Gemini, all four requests went to Gemini."""
    accounts(production_db, "groq", "gemini")
    went: list[str] = []

    class Slow:
        def __init__(self, name: str) -> None:
            self.provider_type = name

        async def generate(self, request: InferenceRequest) -> InferenceResponse:
            went.append(self.provider_type)
            await asyncio.sleep(0.05)
            return InferenceResponse(
                request_id=request.request_id, provider_type=self.provider_type,
                model_id=request.model_id, content="{}", usage=ModelUsage(
                    provider_type=self.provider_type, model_id=request.model_id
                ),
                duration_seconds=0.05,
            )  # fmt: skip

    adapters = {name: Slow(name) for name in ("groq", "gemini")}
    open_session = create_session_factory(production_engine)

    async def work() -> None:
        async def one() -> None:
            with open_session() as session:
                pool = InferenceWorkerPool(production_db, adapters).for_session(session)  # type: ignore[arg-type]
                await pool.execute_routed(
                    requirement=RoutingRequirement(
                        task_type="general_reasoning", max_output_tokens=100
                    ),
                    messages=[ChatMessage(role="user", content="Hi")],
                )

        await asyncio.gather(*(one() for _ in range(4)))

    asyncio.run(work())
    assert sorted(went) == ["gemini", "gemini", "groq", "groq"]


def test_a_busy_database_costs_no_place_on_this_mac(
    production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After three such errors no slot was free, and every request waited until a restart."""
    accounts(production_db, "groq")

    class Never:
        provider_type = "groq"

        async def generate(self, request: InferenceRequest) -> InferenceResponse:
            raise AssertionError("it never gets its turn")

    pool = InferenceWorkerPool(production_db, {"groq": Never()})  # type: ignore[dict-item]
    released: list[bool] = []
    lease = pool.resources.lease_when_free

    async def watched(*args: object, **more: object) -> object:
        decision, slot = await lease(*args, **more)  # type: ignore[arg-type]
        assert slot is not None
        free = slot.release
        monkeypatch.setattr(slot, "release", lambda: (released.append(True), free())[1])
        return decision, slot

    def locked(*_args: object) -> int:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(pool.resources, "lease_when_free", watched)
    monkeypatch.setattr("app.inference.capacity.places_of", locked)
    request = InferenceRequest(model_id="m", messages=[ChatMessage(role="user", content="Hi")])
    with pytest.raises(InferenceError):
        asyncio.run(
            pool._execute_single(adapter=Never(), request=request, routing_mode="free_only")  # type: ignore[arg-type]
        )
    assert released, "the slot is free again"
