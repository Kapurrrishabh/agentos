# ruff: noqa: F811 - fixtures of other test files are used by name
"""No single senior agent may hold up the work while another one can do it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import IntegrationProposal, Provider, RoutingDecision, Task
from app.database.models import Session as SessionRow
from app.routing.senior_pool import SeniorPool, available_again
from app.services.agent_notices import stopped_by_limit
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_live_findings import QUOTA
from app.tests.test_ordinary_projects import EDIT
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401

ANSWER = {"say": "It adds both numbers."}


def said(term: Terminal, line: str) -> str:
    return " ".join(term.type(line).split())


def used(db: Session) -> list[str]:
    rows = db.query(SessionRow).order_by(SessionRow.created_at)
    return [db.get(Provider, row.provider_id).provider_type for row in rows]


@pytest.mark.parametrize("command", ["/run", "/run antigravity"])
def test_a_used_up_quota_passes_the_task_on(
    command: str, repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "agy", [{"say": QUOTA}])
    install_fake_agent(agents, "copilot", [ANSWER, ANSWER])
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    out = said(term, command)
    assert "copilot takes over" in out and "It adds both numbers." in out, out
    assert used(production_db) == ["antigravity", "copilot"]
    until = SeniorPool(production_db).unavailable_until("antigravity")
    assert until and timedelta(hours=100) < until - datetime.now(UTC) < timedelta(hours=101)
    # Another session still knows it, and wastes no turn on asking again.
    later = Terminal(production_db, repo)
    assert "antigravity (again" in said(later, "/status")
    later.type("/plan --new How does calc.py add two numbers?")
    assert "It adds both numbers." in said(later, "/run")
    assert used(production_db)[2:] == ["copilot"]


def test_the_step_waits_only_if_every_agent_is_used_up(
    repo: Path, agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(agents, "agy", [{"say": QUOTA}, ANSWER])
    install_fake_agent(agents, "copilot", [{"say": "You've hit your usage limit. Resets in 2h"}])
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    out = said(term, "/run")
    assert "No senior agent can do this now" in out, out
    assert "antigravity (again" in out and "copilot (again" in out and "/run" in out
    task = production_db.query(Task).filter_by(role_required="code_analysis_worker").one()
    assert task.status in {"READY", "QUEUED"}, "nothing is wrong with the step"
    asked = len(read_log(log, "prompt"))
    assert "ALL_AGENTS_UNAVAILABLE" in said(term, "/run")
    assert len(read_log(log, "prompt")) == asked, "no turn is spent on an agent that cannot work"
    # A person may know better, for example after buying more quota.
    assert "It adds both numbers." in said(term, "/run antigravity")
    assert SeniorPool(production_db).unavailable_until("antigravity") is None


@pytest.mark.parametrize(
    "stop",
    [
        {"say": "I began.\n\nYou've hit your usage limit. Resets in 3h"},
        {"say": "Error: usage limit reached", "stop": "refusal"},
    ],
)
def test_half_finished_work_goes_to_the_next_agent(
    stop: dict, repo: Path, agents: Path, production_db: Session
) -> None:
    half = "def add(a, b):\n    return a + b\n\n\n# sub is still missing\n"
    install_fake_agent(agents, "copilot", [{"say": "Cause."}])
    first = install_fake_agent(agents, "agy", [{"write": {"src/calc.py": half}, **stop}])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    second = install_fake_agent(agents, "copilot", [EDIT])
    out = said(term, "/run --scope src/")
    assert "copilot takes over" in out and "Proposal" in out, out
    assert len(read_log(first, "prompt")) == 1
    prompt = read_log(second, "prompt")[-1]
    assert prompt.startswith("Another agent began this task")
    proposal = production_db.query(IntegrationProposal).one()
    assert "+def sub" in proposal.diff_text and proposal.changed_files_json == ["src/calc.py"]
    short = proposal.id[:8]
    term.type(f"/approve {short} --accept-unverified --yes")
    assert "Merged into main" in said(term, f"/apply {short} --allow-protected --yes")
    assert (repo / "src" / "calc.py").read_text() == FIXED


def test_codex_may_lead_a_change_too(
    repo: Path, agents: Path, production_db: Session, monkeypatch
) -> None:
    term = Terminal(production_db, repo)
    monkeypatch.setattr(term.shell, "_installed", lambda _agent: True)
    # It still only reads: it answers with edits, which AgentOS applies (``test_k_tree.py``).
    assert term.shell._capable_agents(read_only=False) == ["antigravity", "copilot", "codex"]
    assert term.shell._capable_agents(read_only=True) == ["antigravity", "copilot", "codex"]


def test_work_is_shared_and_reviews_go_to_another_agent(
    repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "agy", [ANSWER] * 3)
    install_fake_agent(agents, "copilot", [ANSWER] * 3)
    term = Terminal(production_db, repo)
    for number in range(4):
        term.type(f"/plan --new How does calc.py add {number} numbers?")
        term.type("/run")
    assert used(production_db) == ["antigravity", "copilot"] * 2

    install_fake_agent(agents, "copilot", [{"say": "Cause."}, EDIT, ANSWER])
    install_fake_agent(agents, "agy", [{"say": "Fine.\nSECURITY: none"}])
    term.type("/plan --new Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    review = production_db.query(Task).filter_by(role_required="code_reviewer").one()
    plan = term.shell.orchestrator.choose_senior(review, ["antigravity", "copilot"])
    assert [item.provider_type for item in plan.ranked] == ["antigravity", "copilot"]
    assert plan.ranked[1].wrote_what_is_reviewed
    decision = production_db.get(RoutingDecision, plan.decision_id)
    assert decision.outcome_json["policy"]["budget"] == "senior_quota"


def test_looking_for_agents_again_does_not_forget_a_used_up_quota(production_db: Session) -> None:
    from app.core.provider_registry import ProviderRegistry, db_get_or_create_provider
    from app.providers.discovery import ProviderDiscovery

    db_get_or_create_provider(production_db, provider_type="copilot", display_name="Copilot")
    production_db.commit()
    pool = SeniorPool(production_db)
    pool.mark_unavailable("copilot", "Resets in 5h")
    ProviderRegistry(production_db).upsert_discovered(
        ProviderDiscovery("copilot", "Copilot", None, None, False, False, "UNKNOWN")
    )
    production_db.commit()
    assert pool.unavailable_until("copilot") is not None


@pytest.mark.parametrize(
    ("notice", "wait"),
    [
        ("Resets in 100h42m4s.", timedelta(hours=100, minutes=42, seconds=4)),
        ("Try again in 45 minutes", timedelta(minutes=45)),
        ("available in 2 days and 3 hours", timedelta(days=2, hours=3)),
        ("Resets in 900 days", timedelta(days=32)),
        ("Please sign in", timedelta(hours=1)),
        ("Network error: could not reach the server", timedelta(minutes=1)),
        ("resets in 1 month", timedelta(days=30)),
        ("Resets in 99999999999d", timedelta(days=32)),
        ("", timedelta(hours=1)),
    ],
)
def test_the_time_an_agent_names_is_used(notice: str, wait: timedelta) -> None:
    now = datetime.now(UTC)
    assert available_again(notice, now) - now == wait


@pytest.mark.parametrize("notice", ["Resets 3pm", "resets at 14:30", "Resets 12am"])
def test_a_time_of_day_is_the_next_one(notice: str) -> None:
    now = datetime.now(UTC)
    assert timedelta(0) < available_again(notice, now) - now <= timedelta(days=1)


@pytest.mark.parametrize(
    ("text", "stopped"),
    [
        ("Done half.\n\nYou've hit your usage limit.", True),
        ("5-hour limit reached. Resets 3pm", True),
        (QUOTA, True),
        ("The limiter raises an error once the usage limit is reached.", False),
        ("You've hit your usage limit.\n\nSECURITY: none", False),
        ("It shows 'Please sign in' to visitors without a session.", False),
        ("Usage limit reached is now shown in red.", False),
        ("I added a test for the case that the daily limit is used up.", False),
    ],
)
def test_only_last_words_about_the_own_limit_stop_the_work(text: str, stopped: bool) -> None:
    assert bool(stopped_by_limit(text)) is stopped


def test_each_agent_is_asked_once_per_run(
    repo: Path, agents: Path, production_db: Session, monkeypatch
) -> None:
    now = {"say": "You've hit your usage limit. Resets in 0m"}
    logs = [install_fake_agent(agents, name, [now] * 5) for name in ("agy", "copilot")]
    monkeypatch.setattr(SeniorPool, "unavailable_until", lambda *_args: None)
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    term.type("/run")
    assert [len(read_log(log, "prompt")) for log in logs] == [1, 1]


@pytest.mark.parametrize(
    ("detail", "worked", "code"),
    [
        ("Real failure in login.py: the form is broken", True, "AGENT_FAILED"),
        ("You've hit your usage limit", True, "AGENT_UNAVAILABLE"),
        ("Authentication required", False, "AGENT_UNAVAILABLE"),
        ("The process ended with a stack trace", False, "AGENT_FAILED"),
    ],
)
def test_a_failure_after_real_work_is_not_a_used_up_quota(
    detail: str, worked: bool, code: str
) -> None:
    from app.services.coding_run_service import _failure_code

    assert _failure_code(detail, "AGENT_FAILED", used_tools=worked, used_tokens=worked) == code


# -- answers that are none (F-78 to F-80) ------------------------------------------------------


@pytest.mark.parametrize(
    "useless",
    [
        "ok",
        "I cannot help with that.",
        "I'm sorry, but I do not have access to the repository.",
        "Could you please provide the file you want me to look at?",
        "Bananas are yellow because of carotenoids which appear while chlorophyll breaks down.",
        "I cannot help with that.\n\nSECURITY: none",
        "ok\nSECURITY: none",
        "I'm unable to access the repository from here.\nSECURITY: none",
        "Leider kann ich dabei nicht helfen.",
    ],
)
def test_a_useless_answer_goes_to_another_senior(
    useless: str, repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "agy", [{"say": useless, "raw": True}])
    install_fake_agent(agents, "copilot", [ANSWER])
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    out = said(term, "/run")
    assert "The answer cannot be used" in out and "copilot takes over" in out, out
    assert "It adds both numbers." in out and used(production_db) == ["antigravity", "copilot"]
    step = production_db.query(Task).filter(Task.name.contains(":answer]")).one()
    assert step.status == "COMPLETED"
    # Nothing is wrong with the agent itself, so it is not left out.
    assert SeniorPool(production_db).unavailable_until("antigravity") is None


@pytest.mark.parametrize(
    "good",
    [
        "It returns a + b.",
        "`add` gives back the sum of its two arguments. There is no check of the types.",
        "I can't see any problem in src/calc.py: add returns the sum.",
        "No problem found.",
        "Ich habe calc.py gelesen: die Funktion liefert die Summe.",
        "I cannot find a caller of add in src/. It only returns the sum of both numbers.",
        "Nothing to change.\nSECURITY: none",
        "I can't find any code that checks the types.",
        "I could not find any files that use add.",
        "No.",
        "Yes.",
        "\u8be5\u51fd\u6570\u8fd4\u56de\u4e24\u4e2a\u6570\u7684\u548c\u3002",
    ],
)
def test_short_and_careful_answers_are_kept(
    good: str, repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "agy", [{"say": good, "raw": True}])
    install_fake_agent(agents, "copilot", [ANSWER])
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    term.type("/run")
    assert used(production_db) == ["antigravity"]


def test_a_useless_answer_of_the_only_senior_is_reported(
    repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "copilot", [{"say": "I cannot help with that.", "raw": True}])
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    out = said(term, "/run")
    assert "It said: I cannot help with that." in out, out
    step = production_db.query(Task).filter(Task.name.contains(":answer]")).one()
    assert step.status != "COMPLETED"


@pytest.mark.parametrize("goal", ["Fix the crash in calc.py", "Add a subtraction to calc.py"])
def test_the_command_line_succeeds_if_a_change_waits_for_review(
    goal: str, repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:9")
    turns = [EDIT] if "Fix" in goal else [{"say": "Plan: add sub to calc.py."}, EDIT]
    install_fake_agent(agents, "copilot", turns)
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    assert term.shell.run_objective(goal, agent="copilot", scope="src/") == 0
    # Asked again, it made nothing new, and the old change still needs the person.
    assert term.shell.run_objective(goal, agent="copilot", scope="src/") == 1


def test_a_sentence_about_limits_is_an_answer() -> None:
    from app.services.agent_notices import account_notice

    text = "If you hit the rate limit, the client waits 30 seconds and tries again."
    assert account_notice(text, used_tools=False, used_tokens=True) is None
    for notice in ("You hit your usage limit.", "You've reached your weekly quota."):
        assert account_notice(notice, used_tools=False, used_tokens=True)


def test_a_monthly_quota_is_back_on_the_first() -> None:
    """Found with the real Copilot, which was asked again every hour."""
    from datetime import UTC, datetime

    from app.routing.senior_pool import available_again

    said = "Error: You have exceeded your monthly quota (Request ID: d321172e)"
    for now, back in (
        (datetime(2026, 12, 23, 14, 15, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)),
        (datetime(2027, 1, 31, 23, 59, tzinfo=UTC), datetime(2027, 2, 1, tzinfo=UTC)),
    ):
        assert available_again(said, now) == back
    named = available_again("Monthly limit reached. Resets in 3 days", now)
    assert named == now + timedelta(days=3), "a time that the agent names itself comes first"


def test_the_date_that_codex_names_is_understood() -> None:
    """Found with the real Codex, which was asked again after an hour."""
    from datetime import UTC, datetime, timedelta

    from app.routing.senior_pool import available_again

    now = datetime(2026, 12, 22, 18, 0, tzinfo=UTC)
    said = "You\u2019ve hit your usage limit. Upgrade, or try again at Jan 18th, 2027 4:07 PM."
    assert available_again(said, now) == datetime(2027, 1, 18, 16, 7).astimezone(UTC)
    assert available_again("Resets on Jan 3 at 9:30 am", now) == (
        datetime(2027, 1, 3, 9, 30).astimezone(UTC)
    )
    today = now.astimezone().strftime("resets %b %d")
    for unclear in (today, "try again on Feb 31, 2027", "try again at Jan 18th, 2020 4:07 PM"):
        assert available_again(unclear, now) == now + timedelta(hours=1)
    assert available_again("try again on Dec 1, 2027", now) == now + timedelta(days=32)


def test_another_agent_answers_if_one_says_nothing(
    repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "copilot", [{"say": ""}])
    install_fake_agent(agents, "agy", [{"say": "The function add returns a + b."}])
    term = Terminal(production_db, repo)
    term.type("Explain how the add function in src/calc.py works")
    out = term.type("/run copilot --senior")
    assert "takes over" in out, out
