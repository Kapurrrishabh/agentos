# ruff: noqa: F811 - fixtures of other test files are used by name
"""A quota is known, used up or unknown, and nobody mixes these up (F-323 to F-326)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import Provider, ProviderUsage, RateLimitEvent
from app.providers.antigravity.adapter import AntigravityACPProvider
from app.providers.codex.adapter import _RateLimits
from app.routing.quota import (
    ASKED,
    REFUSED,
    Quota,
    note,
    quota_of,
    says_the_same_as_before_it_refused,
    told,
)
from app.routing.senior_pool import SeniorPool
from app.routing.switches import switch
from app.services.agent_notices import (
    about_limit,
    about_one_request,
    about_sign_in,
    account_notice,
)
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_benchmark_findings import _quota
from app.tests.test_senior_handover import ANSWER, QUOTA, said
from app.tests.test_workflow_end_to_end import Terminal, agents, git, repo  # noqa: F401

QUESTION = "How does calc.py add numbers?"


def agent(db: Session, name: str = "codex") -> Provider:
    row = Provider(provider_type=name, display_name=name, enabled=True, concurrency_limit=1,
                   capabilities_json={"category": "coding_agent"})  # fmt: skip
    db.add(row)
    db.commit()
    return row


def in_days(days: float) -> datetime:
    return datetime.now(UTC) + timedelta(days=days)


def test_unknown_is_not_zero(production_db: Session) -> None:
    agent(production_db)
    assert quota_of(production_db, "codex") == Quota()
    assert quota_of(production_db, "codex").enough, "nobody knows, so it may work"
    note(production_db, "codex", told(None))
    now = quota_of(production_db, "codex")
    assert now.state == "unknown" and now.enough and not now.low and "unknown" in now.in_words()
    note(production_db, "codex", told(0.0, in_days(3)))
    now = quota_of(production_db, "codex")
    assert now.state == "zero" and not now.enough and "used up until" in now.in_words()
    note(production_db, "codex", told(0.86, in_days(20)))
    now = quota_of(production_db, "codex")
    assert now.state == "known" and now.enough and now.in_words().startswith("86% left, renewed")


def test_every_answer_leaves_a_record(production_db: Session) -> None:
    agent(production_db)
    note(production_db, "codex", told(0.5, in_days(1)))
    note(production_db, "codex", told(None))
    note(production_db, "codex", told(0.0, in_days(1), source=REFUSED))
    rows = production_db.query(ProviderUsage).order_by(ProviderUsage.observed_at).all()
    assert [(row.quota_status, row.quota_remaining, row.quota_confidence) for row in rows] == [
        ("KNOWN", 50, "REPORTED"),
        ("UNKNOWN", None, "UNKNOWN"),
        ("ZERO", 0, "OBSERVED"),
    ]
    assert [row.usage_source for row in rows] == [ASKED, ASKED, REFUSED]


@pytest.mark.parametrize(
    ("share", "renewed", "asked", "state"),
    [
        (0.0, -0.1, 5.0, "unknown"),  # Renewed since, so it may be full again.
        (0.0, 20.0, 5.0, "zero"),  # Until next month is until next month.
        (0.0, None, 5.0, "unknown"),
        (0.8, 20.0, 5.0, "unknown"),  # Nobody knows what was used since then.
        (0.8, 20.0, 0.5, "known"),
    ],
)
def test_an_old_answer_holds_only_as_long_as_it_can(
    share: float, renewed: float | None, asked: float, state: str, production_db: Session
) -> None:
    agent(production_db)
    ends = in_days(renewed) if renewed is not None else None
    old = told(share, ends).model_copy(update={"at": in_days(-asked)})
    note(production_db, "codex", old)
    assert quota_of(production_db, "codex").state == state


def test_a_broken_record_is_unknown(production_db: Session) -> None:
    row = agent(production_db)
    for value in ("no json", "[]", '{"share": "x"}'):
        production_db.add(ProviderUsage(provider_id=row.id, usage_source="x", usage_value=value,
                                        quota_status="KNOWN"))  # fmt: skip
        production_db.commit()
        assert quota_of(production_db, "codex") == Quota()


def test_it_is_asked_again_while_working_and_not_at_every_step(
    repo: Path, agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(agents, "agy", [ANSWER] * 4)
    _quota(agents, 0.9, in_days(3).isoformat())
    agent(production_db, "antigravity")
    term = Terminal(production_db, repo)

    def asked() -> int:
        return sum(entry[:1] == ["usage"] for entry in read_log(log, "argv"))

    for _ in range(3):
        term.shell._look_at_quota()
    assert asked() == 1, "it takes seconds, so not at every step"
    other = Terminal(production_db, repo)
    other.shell._look_at_quota()
    assert asked() == 1, "another window knows it from the record"
    # Half an hour later, in the same window.
    production_db.query(ProviderUsage).update({"observed_at": in_days(-0.03)})
    production_db.commit()
    term.shell._quota_asked["antigravity"] = in_days(-0.03)
    _quota(agents, 0.4, in_days(3).isoformat())
    term.shell._look_at_quota()
    assert asked() == 2 and quota_of(production_db, "antigravity").share == 0.4
    assert "40% left" in said(term, "/agents")


def test_silence_does_not_make_an_agent_wait(
    repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "agy", [ANSWER])  # Its "usage" answers with a question mark.
    agent(production_db, "antigravity")
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    assert "It adds both numbers." in said(term, "/run")
    assert quota_of(production_db, "antigravity").state == "unknown"
    assert SeniorPool(production_db).unavailable_until("antigravity") is None


def test_used_up_without_a_date_still_waits(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """"0% left" without a time of renewal changed nothing, and a turn was wasted on it."""
    install_fake_agent(agents, "agy", [ANSWER])
    agent(production_db, "antigravity")

    async def left(_self: object) -> tuple[float, None]:
        return 0.0, None

    where = "app.providers.antigravity.adapter.AntigravityACPProvider.quota_left"
    monkeypatch.setattr(where, left)
    Terminal(production_db, repo).shell._look_at_quota()
    assert SeniorPool(production_db).unavailable_until("antigravity") is not None


def test_a_refusal_is_a_record_too(repo: Path, agents: Path, production_db: Session) -> None:
    install_fake_agent(agents, "copilot", [{"say": QUOTA}])
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    term.type("/run")
    now = quota_of(production_db, "copilot")
    assert now.state == "zero" and now.source == REFUSED and now.renewed is not None
    assert "used up until" in said(term, "/agents")


def test_an_agent_that_works_is_not_called_used_up(
    repo: Path, agents: Path, production_db: Session
) -> None:
    """The person knew better, and the table still said "used up until"."""
    install_fake_agent(agents, "copilot", [{"say": QUOTA}, ANSWER])
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    term.type("/run")
    assert quota_of(production_db, "copilot").state == "zero"
    assert "It adds both numbers." in said(term, "/run copilot")
    now = quota_of(production_db, "copilot")
    assert now.state == "unknown" and now.source == "you asked for it again"
    assert "used up" not in said(term, "/agents")


def test_looking_for_programs_again_forgets_no_quota(production_db: Session) -> None:
    from app.core.provider_registry import ProviderRegistry
    from app.providers.discovery import ProviderDiscovery

    agent(production_db)
    note(production_db, "codex", told(0.05, in_days(3)))
    found = ProviderDiscovery(
        provider_type="codex", display_name="Codex", executable_path="/x", version="1",
        authentication="AUTHENTICATED", acp_supported=False, usage_supported=False,
    )  # fmt: skip
    ProviderRegistry(production_db).upsert_discovered(found)
    production_db.commit()
    assert SeniorPool(production_db).runs_low("codex")


def test_no_answer_erases_nothing(production_db: Session) -> None:
    """Five percent were left. The next question timed out, and the agent went first again."""
    agent(production_db)
    note(production_db, "codex", told(0.05, in_days(3)))
    note(production_db, "codex", told(None))
    assert SeniorPool(production_db).runs_low("codex")
    for _ in range(30):  # For many hours.
        note(production_db, "codex", told(None))
    assert SeniorPool(production_db).runs_low("codex")
    note(production_db, "codex", told(None, source="it has worked since then"))
    assert quota_of(production_db, "codex").state == "unknown"


def test_a_time_that_moves_on_is_no_new_period(production_db: Session) -> None:
    """ "Renewed in five hours", whenever one asks. Each time it looked like another account."""
    agent(production_db)
    note(production_db, "codex", told(0.9, in_days(0.2)))
    note(production_db, "codex", told(0.0, in_days(9), source=REFUSED))
    for row in production_db.query(ProviderUsage):
        row.observed_at = row.observed_at - timedelta(hours=3)
    asked = production_db.query(ProviderUsage).order_by(ProviderUsage.observed_at).first()
    kept = json.loads(asked.usage_value)
    asked.usage_value = json.dumps({**kept, "renewed": in_days(0.2 - 3 / 24).isoformat()})
    production_db.commit()
    same = says_the_same_as_before_it_refused
    assert same(production_db, "codex", told(0.9, in_days(0.2)))
    assert not same(production_db, "codex", told(0.9, in_days(6))), "another period"
    assert not same(production_db, "codex", told(1.0, in_days(0.2))), "there is more now"
    note(production_db, "codex", told(0.0, in_days(1)))
    assert not same(production_db, "codex", told(0.9, in_days(0.2))), "it has told of zero itself"


@pytest.mark.parametrize(
    ("share", "renewed", "words"),
    [
        (float("nan"), None, "unknown"),
        (0.5, datetime(2099, 1, 1), "50% left"),  # Without a time zone.
        (7.0, None, "100% left"),
        (-1.0, None, "unknown"),
    ],
)
def test_odd_answers_break_nothing(
    share: float, renewed: datetime | None, words: str, production_db: Session
) -> None:
    agent(production_db)
    note(production_db, "codex", told(share, renewed))
    assert words in quota_of(production_db, "codex").in_words()
    until = SeniorPool(production_db).mark_unavailable("codex", "x", wait=timedelta(days=9000))
    assert until < in_days(33)


def test_an_answer_without_buckets_is_no_empty_quota(
    repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "agy", [ANSWER])
    plan = agents / "agy-plan.json"
    usage = {"command": {"data": {"groups": [{"name": "x", "buckets": []}]}}}
    plan.write_text(json.dumps({**json.loads(plan.read_text()), "usage": usage}))
    agent(production_db, "antigravity")
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    assert "It adds both numbers." in said(term, "/run")
    assert quota_of(production_db, "antigravity").state == "unknown"


def test_a_quota_that_did_not_help_is_not_believed_again(
    repo: Path, agents: Path, production_db: Session
) -> None:
    """It told of 90% and refused every task. That would have cost a turn every half hour."""
    log = install_fake_agent(agents, "agy", [{"say": QUOTA}] * 5)
    install_fake_agent(agents, "copilot", [ANSWER] * 5)
    ends = in_days(3)
    _quota(agents, 0.9, ends.isoformat())
    agent(production_db, "antigravity")
    term = Terminal(production_db, repo)
    for number in range(3):
        term.type(f"/plan --new How does calc.py add {number} numbers?")
        assert "It adds both numbers." in said(term, "/run")
        term.shell._quota_asked.clear()
        rows = production_db.query(ProviderUsage).order_by(ProviderUsage.observed_at).all()
        for row in rows:  # As if half an hour had passed.
            row.observed_at = row.observed_at - timedelta(minutes=31)
        production_db.commit()
    assert len(read_log(log, "prompt")) == 1
    _quota(agents, 1.0, in_days(9).isoformat())
    term.type("/plan --new How does calc.py add nine numbers?")
    assert "it is used again" in said(term, "/run"), "another period, or another account"


def test_asking_for_quotas_does_not_end_a_rest_after_crashes(
    repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "agy", [ANSWER])
    _quota(agents, 0.9, in_days(3).isoformat())
    agent(production_db, "antigravity")
    pool = SeniorPool(production_db)
    pool.crashed("antigravity", "it did not answer")
    Terminal(production_db, repo).shell._look_at_quota(now_please=True)
    assert pool.unavailable_until("antigravity") is not None


# -- signed out -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("notice", "sign_in"),
    [
        ("Please sign in to continue", True),
        ("You are not logged in. Run agy login", True),
        ("401 Unauthorized", True),
        ("Your session has expired", True),
        ("You've hit your usage limit. Resets in 3h", False),
        ("Quota exceeded. Sign in with a paid plan for higher limits", False),
        ("429 too many requests", False),
        ("Not logged in. Log in to see your usage", True),
        ("You have been logged out. Please sign in to use your premium requests", True),
        ("gemini:x does not accept the key", False),
    ],
)
def test_a_missing_sign_in_is_no_used_up_quota(notice: str, sign_in: bool) -> None:
    assert about_sign_in(notice) is sign_in


@pytest.mark.parametrize(
    ("notice", "limit"),
    [
        ("You've hit your usage limit. Resets in 3h", True),
        ("You have exceeded your monthly quota", True),
        ("Individual quota reached. Please upgrade", True),
        ("429 too many requests", True),
        ("gemini:x is overloaded. Resets in 600s", False),
        ("gemini:x does not accept the key", False),
        ("network error", False),
        ("You have been logged out. Please sign in to use your premium requests", False),
        ("Connection timed out, 3 requests failed", False),
        ("There is no limit on this plan, but the service is down", False),
        ("You have no premium requests left", True),
        ("You are out of credits", True),
        ("groq:x has used the 200,000 tokens (or 200 requests) that AgentOS allows it", True),
        ("Service unavailable, try again later", False),
        ("Not logged in. Log in to see your usage", False),
    ],
)
def test_only_a_limit_is_a_used_up_quota(notice: str, limit: bool) -> None:
    assert about_limit(notice) is limit


@pytest.mark.parametrize(
    "notice",
    [
        "You are out of credits.",
        "You have no premium requests left",
        "You are out of premium requests for this month",
        "You've hit your usage limit. Resets in 3h",
    ],
)
def test_a_short_refusal_is_no_finished_work(
    notice: str, repo: Path, agents: Path, production_db: Session
) -> None:
    """Copilot said "You are out of credits", and the step was done in two seconds."""
    assert about_limit(notice)
    assert account_notice(notice, used_tools=False, used_tokens=True) is not None
    install_fake_agent(agents, "copilot", [{"say": notice}])
    install_fake_agent(agents, "agy", [ANSWER])
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    assert "It adds both numbers." in said(term, "/run copilot")
    assert quota_of(production_db, "copilot").state == "zero"


def test_an_answer_about_limits_is_an_answer() -> None:
    for text in (
        "The API answers with 429 when you are out of credits.",
        "It shows 'You are out of credits' as soon as the counter is at zero.",
        "You have no open pull requests.",
        "You have no failed requests in this log.",
    ):
        assert account_notice(text, used_tools=False, used_tokens=True) is None, text


@pytest.mark.parametrize(
    "notice",
    [
        "Quota exceeded. This request was not processed. Resets in 3h",
        "You have used up your monthly allowance of input tokens. Renews on Jan 1",
        "You've hit your weekly limit. Each message counts.",
    ],
)
def test_a_used_up_quota_is_not_about_one_request(notice: str) -> None:
    """Each /run used up another turn, because nothing about the agent changed."""
    assert about_limit(notice) and not about_one_request(notice)


@pytest.mark.parametrize(
    "notice",
    [
        "You have exceeded the maximum input limit of 200000 tokens for one request",
        "You've reached the file size limit of 10 MB",
        "You have reached the limit of 3 devices",
    ],
)
def test_one_request_that_was_too_large_is_no_used_up_quota(
    notice: str, repo: Path, agents: Path, production_db: Session
) -> None:
    assert not about_limit(notice) and about_one_request(notice)
    install_fake_agent(agents, "copilot", [{"say": notice}])
    install_fake_agent(agents, "agy", [ANSWER])
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    assert "too large for one request" in said(term, "/run copilot")
    assert quota_of(production_db, "copilot").state == "unknown"
    assert SeniorPool(production_db).unavailable_until("copilot") is None


def test_a_guessed_time_is_not_shown_as_a_fact(
    repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "copilot", [{"say": "You have reached your usage limit."}])
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    term.type("/run")
    now = quota_of(production_db, "copilot")
    assert now.state == "zero" and now.renewed is None
    assert "nobody knows until when" in now.in_words()
    assert SeniorPool(production_db).unavailable_until("copilot") is not None, "it rests a while"


def test_who_waits_for_a_sign_in_waits_for_no_time(
    repo: Path, agents: Path, production_db: Session
) -> None:
    """ "copilot (again 23:16)", and an hour later "HEALTHY", though nobody had signed in."""
    install_fake_agent(agents, "copilot", [{"say": "Please sign in to use Copilot."}] * 3)
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    term.type("/run")
    for command in ("/run", "/status"):
        out = said(term, command)
        assert "not signed in: copilot login" in out and "copilot (again" not in out, command
        assert ("then /run copilot" in out) is (command == "/run")
    pool = SeniorPool(production_db)
    row = pool._provider("copilot")
    assert row is not None
    facts = dict(row.capabilities_json or {})
    facts["unavailable"] = {**facts["unavailable"], "until": in_days(-0.1).isoformat()}
    row.capabilities_json = facts
    production_db.commit()
    assert "not signed in" in said(term, "/agents")
    pool.mark_working("copilot")
    assert "not signed in" not in said(term, "/agents")


def test_three_ways_of_not_knowing(repo: Path, agents: Path, production_db: Session) -> None:
    """The owner's point: nobody asked, it cannot be asked, and it gave no answer."""
    for name in ("agy", "copilot"):
        install_fake_agent(agents, name, [ANSWER])
    for name in ("antigravity", "copilot"):
        agent(production_db, name)
    term = Terminal(production_db, repo)
    out = said(term, "/agents")
    assert "not asked yet" in out and "it cannot be asked" in out
    note(production_db, "antigravity", told(None))
    assert "it gave no answer" in said(term, "/agents")
    note(production_db, "antigravity", told(0.4, in_days(2)))
    assert "40% left, renewed" in said(term, "/agents")
    note(production_db, "antigravity", told(0.015, in_days(2)))
    assert "less than 2% left" in said(term, "/agents")


def test_a_clock_that_ran_ahead_holds_nothing_back(production_db: Session) -> None:
    agent(production_db)
    note(production_db, "codex", told(0.8, in_days(30)).model_copy(update={"at": in_days(2)}))
    production_db.query(ProviderUsage).update({"observed_at": in_days(2)})
    production_db.commit()
    note(production_db, "codex", told(0.0, in_days(5)))
    assert quota_of(production_db, "codex").state == "zero"


def test_if_both_windows_are_full_the_later_one_counts(
    repo: Path, agents: Path, production_db: Session
) -> None:
    soon, late = in_days(0.1), in_days(5)
    windows = {"primary": {"usedPercent": 100, "resetsAt": int(soon.timestamp())},
               "secondary": {"usedPercent": 100, "resetsAt": int(late.timestamp())}}  # fmt: skip
    left = _RateLimits.model_validate({"rateLimits": windows}).left()
    assert left is not None and left[1] is not None and abs(left[1] - late) < timedelta(minutes=1)
    install_fake_agent(agents, "agy", [ANSWER])
    agent(production_db, "antigravity")

    def told_by_agy(*groups: list[tuple[float, datetime]]) -> tuple[float, datetime | None] | None:
        plan = agents / "agy-plan.json"
        data = [{"name": "x", "buckets": [
            {"remaining_fraction": share, "reset_time": at.isoformat()} for share, at in group
        ]} for group in groups]  # fmt: skip
        usage = {"command": {"data": {"groups": data}}}
        plan.write_text(json.dumps({**json.loads(plan.read_text()), "usage": usage}))
        return asyncio.run(AntigravityACPProvider().quota_left())

    both = told_by_agy([(0.0, soon), (0.0, late)])
    assert both is not None and both[0] == 0.0 and both[1] == late
    families = told_by_agy([(0.0, late)], [(0.0, soon)])
    assert families is not None and families[1] == soon, "one family of models is enough"
    some = told_by_agy([(0.0, late), (0.9, soon)], [(0.4, late), (0.7, soon)])
    assert some is not None and some == (0.4, late)


def test_why_an_agent_stays_out_is_said(repo: Path, agents: Path, production_db: Session) -> None:
    install_fake_agent(agents, "agy", [{"say": QUOTA}, ANSWER])
    ends = in_days(8).isoformat()
    _quota(agents, 0.9, ends)
    agent(production_db, "antigravity")
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    term.type("/run")
    _quota(agents, 0.6, ends)
    out = said(Terminal(production_db, repo), "/run")
    assert "antigravity tells of 60%, but has refused a task with that before" in out
    assert "/run antigravity" in out


def test_the_person_hears_how_to_sign_in_again(
    repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "copilot", [{"say": "Please sign in to use Copilot."}, ANSWER])
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    out = said(term, "/run")
    assert "copilot is not signed in. Sign in with `copilot login`" in out, out
    assert "not signed in" in said(term, "/agents")
    assert quota_of(production_db, "copilot").state == "unknown", "that says nothing about it"
    assert "It adds both numbers." in said(term, "/run copilot")
    assert not SeniorPool(production_db).signed_out("copilot")


# -- crashes and models that are gone -------------------------------------------------------------


def test_an_agent_that_keeps_crashing_rests_longer(production_db: Session) -> None:
    agent(production_db)
    pool = SeniorPool(production_db)
    minutes = []
    for _ in range(8):
        until = pool.crashed("codex", "it did not answer")
        minutes.append(round((until - datetime.now(UTC)).total_seconds() / 60))
    assert minutes == [1, 2, 4, 8, 16, 32, 60, 60]
    pool.mark_working("codex")
    until = pool.crashed("codex", "again")
    assert round((until - datetime.now(UTC)).total_seconds() / 60) == 1


def test_a_model_that_is_gone_is_not_asked_all_day(production_db: Session) -> None:
    from app.inference.base import InferenceError
    from app.inference.mock_provider import MockInferenceProvider
    from app.inference.registry import InferenceModelRegistry
    from app.inference.schemas.request import ChatMessage, RoutingRequirement
    from app.inference.schemas.response import InferenceErrorInfo
    from app.inference.worker_pool import InferenceWorkerPool
    from app.tests.test_free_models import allow, hosted

    asked: list[str] = []

    class Gone(MockInferenceProvider):
        provider_type = "groq"

        async def generate(self, request: object) -> object:
            asked.append("x")
            raise InferenceError(InferenceErrorInfo(
                provider_type="groq", code="model_not_found", message="gone", status_code=404
            ))  # fmt: skip

    InferenceModelRegistry(production_db).upsert_model(hosted())
    allow(production_db)

    def ask() -> None:
        pool = InferenceWorkerPool(production_db, {"groq": Gone(provider_type="groq")})
        need = RoutingRequirement(task_type="general_reasoning", max_output_tokens=64)
        with pytest.raises((InferenceError, RuntimeError)):
            asyncio.run(pool.execute_routed(
                requirement=need, messages=[ChatMessage(role="user", content="Hi")]
            ))  # fmt: skip

    ask()
    ask()
    assert len(asked) == 1, "the second step asks nobody"
    row = production_db.query(RateLimitEvent).one()
    assert row.limit_type == "not_found"
    InferenceModelRegistry(production_db).upsert_model(hosted())
    allow(production_db)
    ask()
    assert len(asked) == 2, "the provider lists it again"
    ask()
    production_db.query(RateLimitEvent).update({"observed_at": in_days(-1.1)})
    production_db.commit()
    ask()
    assert len(asked) == 3, "a day later it may be back"


def test_the_command_line_tells_what_is_known(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from app import cli

    install_fake_agent(agents, "agy", [ANSWER])
    _quota(agents, 0.42, in_days(3).isoformat())
    agent(production_db, "antigravity")
    term = Terminal(production_db, repo)
    monkeypatch.setattr(cli, "_terminal", lambda: term.shell)
    out = CliRunner().invoke(cli.app, ["providers", "usage"]).output
    assert "not asked yet" in out and "not installed" in out
    switch(production_db, "antigravity", on=False)
    out = CliRunner().invoke(cli.app, ["providers", "usage", "--ask"]).output
    assert "switched off by you, not asked" in " ".join(out.split())
    switch(production_db, "antigravity", on=True)
    out = " ".join(CliRunner().invoke(cli.app, ["providers", "usage", "--ask"]).output.split())
    assert "42% left" in out and "asked the agent" in out



# -- what a person says about a private file ------------------------------------------------------


@pytest.mark.parametrize(
    ("wish", "file", "remark", "asks"),
    [
        ("Write a page", "salaries.md", "Ana earns 4,000, not 3,000", False),
        ("Change salaries.md", "salaries.md", "Ana earns 4,000, not 3,000", True),
        ("Write a page", "members.csv", "Ana is missing", False),  # A table nobody named.
        ("Write a page", "page.md", "It has to fit salaries.md", False),
        ("Write a page", "page.md", "It is too long", True),
        ("Write a page", "gone", "It has to fit the page", False),  # The private one was deleted.
        ("Write a page", "page.md", "It has to fit payroll.xlsx", False),  # It is not even here.
        ("Write a page", "page.md", "Her salary is wrong", False),
        ("Write a page", "team.csv", "Ana is missing", False),  # New, and no free model made it.
    ],
)
def test_a_remark_about_a_private_file_stays_with_the_senior(
    wish: str,
    file: str,
    remark: str,
    asks: bool,
    tmp_path: Path,
    production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """"Ana earns 4,000, not 3,000" went to a free model with the correction (F-328)."""
    from types import SimpleNamespace

    from app.database.models import Project, Task, Workspace
    from app.services import delegated_step_service as module

    root = tmp_path / "project"  # The database of the test lies beside it.
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    for name in ("salaries.md", "members.csv", "page.md"):
        (root / name).write_text("Ana,3000\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "start")
    base = git(root, "rev-parse", "HEAD").strip()
    if file == "gone":
        (root / "salaries.md").unlink()
        (root / "page.md").write_text("Ana,5000\n")
    else:
        (root / file).write_text("Ana,5000\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "work")
    project = Project(name="p", root_path=str(root), default_branch="main")
    production_db.add(project)
    production_db.flush()
    task = Task(
        project_id=project.id,
        name="[small_task:make] Make It",
        role_required="maker",
        description=f"d\nObjective: {wish}",
        status="READY",
    )
    production_db.add(task)
    production_db.flush()
    space = Workspace(
        project_id=project.id,
        task_id=task.id,
        branch_name="main",
        worktree_path=str(root),
        file_ownership_json={"base_commit": base},
    )
    production_db.add(space)
    production_db.commit()
    monkeypatch.setattr(module, "requested_correction", lambda *_args: {"reason": remark})
    sent: list[str] = []

    class Service:
        def __init__(self, *_args: object, **_more: object) -> None: ...

        async def delegate_and_execute(self, request: object) -> dict:
            sent.append(str(request))
            return {"status": "FAILED"}

    monkeypatch.setattr(module, "DelegationService", Service)
    nobody = SimpleNamespace()
    service = module.DelegatedStepService(production_db, nobody, routing_mode="free_only")  # type: ignore[arg-type]
    monkeypatch.setattr(service, "_input_budget", lambda _tokens: 4000)
    result = asyncio.run(service._correct(project, task))
    assert bool(sent) is asks, result.reason
    why = str(result.reason)
    assert ("private" in why or "stays with a senior" in why) is not asks, why
