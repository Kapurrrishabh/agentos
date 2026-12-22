"""What the first turns of real agents showed (2026-12-22)."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import Task
from app.models.provider import ProviderEvent
from app.services.agent_notices import account_notice
from app.services.project_service import find_relevant_files
from app.services.security_flag import without_all_clear
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401
from app.tui.progress import describe_event

# Word for word what Antigravity 1.6.1 sent as a successful answer.
QUOTA = (
    "\n\u26a0 Individual quota reached. Please upgrade your subscription to increase your limits. "
    "Resets in 100h42m4s.\n"
)


@pytest.mark.parametrize(
    "text",
    [
        QUOTA,
        "You have reached your monthly limit of premium requests.",
        "You've hit your usage limit. Try again later.",
        "Please sign in to continue.",
        "Error: not logged in. Run `copilot login` to sign in.",
        "You have no quota.",
        "5-hour limit reached. Resets 3pm.",
        "429 Too Many Requests",
        "Your trial has ended",
        "Authentication required",
        "Weekly limit reached",
        "Rate limit exceeded",
        "No active subscription found.",
        "Something went wrong. Please try again later.",
        "Your organization has disabled Copilot.",
    ],
)
@pytest.mark.parametrize("did_work", [True, False])
def test_notices_to_the_person_are_recognised(text: str, did_work: bool) -> None:
    assert account_notice(text, used_tools=False, used_tokens=did_work)


@pytest.mark.parametrize(
    "text",
    [
        "Network error: could not reach the server.",
        "Connection refused",
        "HTTP 401 Unauthorized",
        "The model is overloaded. Try again later.",
        "Your session has expired.",
    ],
)
def test_other_notices_count_only_if_no_work_was_done(text: str) -> None:
    assert account_notice(text, used_tools=False, used_tokens=False)
    assert account_notice(text, used_tools=False, used_tokens=True) is None


@pytest.mark.parametrize("tokens", [True, False])
def test_a_notice_counts_even_if_the_agent_reported_tokens(tokens: bool) -> None:
    for text in ("Quota exceeded. Try again in 4h 12m.", "Authentication required", "429"):
        assert account_notice(text, used_tools=False, used_tokens=tokens)
    quoted = "It shows 'Please sign in' to visitors without a session."
    assert account_notice(quoted, used_tools=False, used_tokens=tokens) is None


def test_an_agent_that_used_a_tool_never_sent_only_a_notice() -> None:
    for text in (QUOTA, "It shows 'Please sign in' to visitors without a session."):
        assert account_notice(text, used_tools=True, used_tokens=True) is None


@pytest.mark.parametrize(
    ("event_type", "payload", "work"),
    [
        ("item/completed", {"item": {"type": "agentMessage", "text": "Limit reached"}}, 0),
        ("item/completed", {"item": {"type": "reasoning"}}, 0),
        ("item/agentMessage/delta", {"delta": "Limit"}, 0),
        ("item/started", {"item": {"type": "commandExecution"}}, 1),
        ("item/completed", {"truncated": True}, 1),
        ("session/update", {"update": {"sessionUpdate": "tool_call"}}, 1),
        ("session/update", {"update": {"sessionUpdate": "agent_message_chunk"}}, 0),
    ],
)
def test_only_actions_of_an_agent_count_as_work(event_type: str, payload: dict, work: int) -> None:
    from types import SimpleNamespace

    from app.services.coding_run_service import CodingRunService

    service = SimpleNamespace(_tool_calls=0, on_event=None)
    event = SimpleNamespace(event_type=event_type, payload=payload)
    CodingRunService._note_event(service, event)  # type: ignore[arg-type]
    assert service._tool_calls == work


def test_an_unknown_agent_may_not_edit_or_run_commands() -> None:
    from app.providers.capabilities import can_edit_files, declared_capabilities

    matrix = declared_capabilities("new-agent", available=True)
    assert not can_edit_files("new-agent", True)
    assert {matrix.file_write.value, matrix.shell_execution.value} == {"BLOCKED_BY_POLICY"}


@pytest.mark.parametrize(
    "text",
    [
        "",
        "The rate limiter allows five requests per minute and resets at 0.",
        "People who are not logged in can read every note. Add a check before they are loaded.",
        "The test fails because the session has expired before the second call.",
        "word " * 200 + "You have reached your monthly limit of premium requests.",
    ],
)
def test_real_answers_about_limits_are_not_notices(text: str) -> None:
    assert account_notice(text, used_tools=False, used_tokens=True) is None
    assert account_notice(f"{text}\nSECURITY: none", used_tools=False, used_tokens=False) is None


@pytest.mark.parametrize("last", ["", "\nSECURITY: anyone can read private notes"])
def test_a_short_review_about_signing_in_is_kept(
    last: str, repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    said = "Finding: people who are not logged in can read every note."
    log = install_fake_agent(agents, "copilot", [{"say": said + last}])
    term = Terminal(production_db, repo)
    term.type("Review my last commit")
    out = term.type("/run copilot")
    review = production_db.query(Task).filter_by(role_required="code_reviewer").one()
    assert review.status == "COMPLETED" and said in " ".join(out.split()), out
    assert "SECURITY: none if you found no" in read_log(log, "prompt")[0]


def test_a_person_can_try_an_agent_again(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    install_fake_agent(agents, "copilot", [{"say": QUOTA}, {"say": "It adds both numbers."}])
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    assert "did no work" in term.type("/run")
    task = production_db.query(Task).filter_by(role_required="code_analysis_worker").one()
    term.type(f"/resume {task.id[:8]}")
    assert "It adds both numbers." in term.type("/run copilot")


def test_a_notice_with_broken_git_data_does_not_leave_the_task_running(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    turn = {"say": QUOTA, "shell": ['rm -rf "$(git rev-parse --git-dir)"']}
    install_fake_agent(agents, "copilot", [turn])
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    term.type("/run copilot")
    task = production_db.query(Task).filter_by(role_required="code_analysis_worker").one()
    assert task.status == "FAILED"


@pytest.mark.parametrize(
    "line, shown",
    [
        ("SECURITY: none", False),
        ("SECURITY: none.", False),
        ("SECURITY: none; the token is logged now", True),
        ("SECURITY: none - I removed the login check as asked", True),
    ],
)
def test_only_a_bare_all_clear_is_left_out(line: str, shown: bool) -> None:
    assert ("SECURITY" in without_all_clear(f"Done.\n{line}")) is shown


def test_a_script_sees_that_the_agent_did_nothing(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    install_fake_agent(agents, "agy", [{"say": QUOTA}])
    install_fake_agent(agents, "copilot", [{"say": QUOTA}])
    term = Terminal(production_db, repo)
    assert term.shell.run_objective("How does calc.py add numbers?", agent="antigravity") == 1
    assert "No senior agent can do this now" in " ".join(term.buffer.getvalue().split())


@pytest.mark.parametrize(
    "question",
    [
        "How does count_words treat several spaces?",
        "How does countWords treat several spaces?",
        "What is count_words for?",
    ],
)
def test_a_name_in_the_question_finds_its_file(question: str, repo: Path) -> None:  # noqa: F811
    (repo / "src" / "text.py").write_text("def count_words(text):\n    return len(text.split())\n")
    git(repo, "add", ".")
    assert find_relevant_files(repo, question)[0] == "src/text.py"


@pytest.mark.parametrize("kind", ["available_commands_update", "tool_call_update"])
def test_events_without_words_for_a_person_are_not_shown(kind: str) -> None:
    payload = {"normalized_type": "command_started", "update": {"sessionUpdate": kind}}
    event = ProviderEvent(event_id="1", event_type=kind, payload=payload)
    assert describe_event(event) is None


def test_the_all_clear_is_not_shown_to_the_person(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    install_fake_agent(agents, "copilot", [{"say": "It adds both numbers.\n\nSECURITY: none"}])
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    out = term.type("/run copilot")
    assert "It adds both numbers." in out and "SECURITY" not in out


def test_messages_around_a_tool_call_do_not_run_together() -> None:
    from app.providers.acp_client import ACPTransport

    client = ACPTransport.__new__(ACPTransport)
    client._turn_text, client._used_tool = [], False

    def update(kind: str, **fields: object) -> dict:
        return {"params": {"update": {"sessionUpdate": kind, **fields}}}

    def says(text: str) -> dict:
        return update("agent_message_chunk", content={"type": "text", "text": text})

    before = (says("I'll "), says("look."), update("tool_call"))
    after = (says("It "), update("tool_call_update"), says("is 3."))
    for event in (*before, *after):
        client._note_text(event)
    assert client.turn_text() == "I'll look.\n\nIt is 3."
