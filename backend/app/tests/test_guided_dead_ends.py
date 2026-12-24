"""Places where a person got stuck in the guided terminal. Each was found in a review."""

from __future__ import annotations

import json
import re
import signal
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.pty_terminal import PtyTerminal
from app.tests.test_cli_and_terminal import (  # noqa: F401
    FIXED,
    agents,
    git,
    home,
    open_terminal,
    prepared_home,
    repo,
)
from app.tests.test_guided_terminal import FINE, PLAN, WISH, WRITES, start_change
from app.tui.stopping import run_to_the_end

Opener = Callable[..., PtyTerminal]
DECIDE = "What should happen with this change?"


def with_checks(repo: Path, code: str) -> None:  # noqa: F811
    command = f"{sys.executable} -c '{code}'"
    (repo / ".agentos.json").write_text(json.dumps({"verification": {"tests": command}}))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "checks")


# -- stopping ----------------------------------------------------------------------------------


@pytest.mark.parametrize("gap", [0.0, 0.05, 0.3])
def test_an_impatient_ctrl_c_leaves_a_step_that_can_go_on(
    gap: float, home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [{"sleep": 60}])
    term = open_terminal(repo)
    term.ready()
    term.type(WISH)
    term.expect("Ctrl+C stops")
    marker = Path(f"{log}.sleeping")
    for _ in range(100):
        if marker.exists():
            break
        term._read(0.1)
    for _ in range(3):
        term.type("\x03")
        time.sleep(gap)
    out = term.expect("/resume")
    found = re.search(r"/resume ([0-9a-f]{8})", out)
    assert found is not None, out
    term.ready()
    assert "RuntimeError" not in term.raw
    # It goes on with one command, up to the next question.
    install_fake_agent(agents, "copilot", [PLAN])
    term.type(f"/resume {found[1]}\r")
    out = term.expect("Files: ")
    assert "Plan: add sub next to add." in out and "NOTHING_TO_RESUME" not in out


def test_only_the_first_signal_counts_until_the_cleanup_is_done() -> None:
    import asyncio
    import os

    settled = []

    async def work() -> None:
        try:
            os.kill(os.getpid(), signal.SIGINT)
            await asyncio.sleep(5)
        finally:
            for _ in range(3):
                os.kill(os.getpid(), signal.SIGINT)
                await asyncio.sleep(0.02)
            settled.append(True)

    before = signal.getsignal(signal.SIGINT)
    # A test run in the background may ignore the signal, so it is set as in a terminal.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with pytest.raises(KeyboardInterrupt):
            run_to_the_end(work())
        os.kill(os.getpid(), signal.SIGINT)  # Still the same impatient person.
        assert settled == [True]
        assert run_to_the_end(asyncio.sleep(0, "fine")) == "fine"
    finally:
        signal.signal(signal.SIGINT, before)


# -- checks ------------------------------------------------------------------------------------


def test_refused_checks_can_be_run_later(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    with_checks(repo, "import src.calc")
    install_fake_agent(agents, "copilot", [PLAN, {**WRITES, "sleep": 1}])
    term = open_terminal(repo)
    start_change(term)
    term.type("y\r")  # Too early: it must not allow the command that is asked about later.
    term.choose("Approve this exact command", "\r")
    shown = term.choose(DECIDE, "\x1b")
    assert "The checks have not run." in shown and "correct" not in shown, shown
    found = re.search(r"/diff ([0-9a-f]{8})", term.expect("brings this question back"))
    assert "1 change to decide" in term.ready() and found is not None
    term.type("/diff\r")
    term.choose("The checks have not run.", "1")
    term.choose("Approve this exact command", "y")
    term.choose(f"Checks passed. {DECIDE}", "\x1b")


def test_failed_checks_are_corrected_from_the_menu(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    with_checks(repo, "import src.calc as c; assert c.sub(3, 1) == 2")
    backwards = FIXED.replace("a - b", "b - a")
    wrong = {"write": {"src/calc.py": backwards}, "say": "Done.\nSECURITY: no"}
    log = install_fake_agent(agents, "copilot", [PLAN, wrong, WRITES])
    term = open_terminal(repo)
    start_change(term)
    term.choose("Approve this exact command", "y")
    shown = term.choose("The checks did not pass.", "1")
    assert "AssertionError" in shown
    term.choose("Allow copilot to change src/**", "y")
    # The same command was allowed a moment ago, so it is not asked about again.
    term.choose(f"Checks passed. {DECIDE}", "\x1b")
    assert "AssertionError" in str(read_log(log, "prompt")[-1]), "the agent saw why"


def test_ctrl_c_ends_a_slow_check(
    home: Path, repo: Path, agents: Path, open_terminal: Opener, tmp_path: Path  # noqa: F811
) -> None:
    started, ended = tmp_path / "started", tmp_path / "ended"
    (repo / "slow.py").write_text(
        f"import time\nopen({str(started)!r}, 'w')\ntime.sleep(25)\nopen({str(ended)!r}, 'w')\n"
    )
    with_checks(repo, "import slow")
    install_fake_agent(agents, "copilot", [PLAN, WRITES])
    term = open_terminal(repo)
    start_change(term)
    term.choose("Approve this exact command", "y")
    for _ in range(80):
        if started.exists():
            break
        term._read(0.1)
    assert started.exists(), term.recent
    begun = time.monotonic()
    term.type("\x03")
    term.expect("Stopped during the checks")
    term.ready()
    assert time.monotonic() - begun < 12 and not ended.exists()
    assert DECIDE not in term.recent
    term.type("/diff\r")
    term.choose("The checks have not run.", "\x1b")


def test_ctrl_c_at_a_question_stops_the_run(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    ask = {"toolCall": {"kind": "execute", "title": "Run", "rawInput": {"command": "make all"}}}
    log = install_fake_agent(agents, "copilot", [PLAN, {"ask": [ask] * 6}])
    term = open_terminal(repo)
    start_change(term)
    term.choose("Allow it once?", "\x1b")  # Esc is a no to this one, and the run goes on.
    term.choose("Allow it once?", "\x03")
    term.expect("/resume")
    term.ready()
    assert len(read_log(log, "answer")) <= 3


# -- deciding ----------------------------------------------------------------------------------


def test_the_end_of_a_long_review_is_shown_before_the_question(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    review = "The change in src/calc.py was read line by line.\n" * 120
    review += "FINDING: CRITICAL, sub deletes the database"
    install_fake_agent(agents, "copilot", [PLAN, WRITES, {"say": review}])
    term = open_terminal(repo)
    start_change(term)
    shown = term.choose(DECIDE, "\r")
    assert "only by copilot, which wrote it" in shown, "nobody else is there to review it"
    shown = term.choose(DECIDE, "\x1b")
    assert "sub deletes the database" in shown and "[shortened]" not in shown


def test_no_words_for_a_correction_bring_the_question_back(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    install_fake_agent(agents, "copilot", [PLAN, WRITES])
    term = open_terminal(repo)
    start_change(term)
    term.choose(DECIDE, "3")
    term.expect("What should be different?")
    term.type("\r")
    term.choose(DECIDE, "\x1b")
    term.expect("Nothing was merged")


def test_a_waiting_change_comes_before_new_work(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [PLAN, WRITES])
    term = open_terminal(repo)
    start_change(term)
    term.choose(DECIDE, "\x1b")
    term.ready()
    term.type("Multiply two numbers in src/calc.py\r")
    term.choose("A change from before waits for your decision", "\r")
    term.choose(DECIDE, "\x1b")
    term.expect("The new work was not started")
    assert len(read_log(log, "prompt")) == 2, "no turn was spent on work that has to wait"


def test_a_change_is_always_shown_before_it_can_be_merged(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    install_fake_agent(agents, "copilot", [PLAN, WRITES, FINE])
    term = open_terminal(repo)
    start_change(term)
    term.choose(DECIDE, "\x1b")
    for command in ("/clear\r", "/diff\r", "/run\r"):
        term.ready()
        term.type(command)
        if command != "/clear\r":
            assert "def sub(a, b):" in term.choose(DECIDE, "\x1b"), command


def test_a_plan_is_worked_through_by_run(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    install_fake_agent(agents, "copilot", [PLAN])
    term = open_terminal(repo)
    term.ready()
    term.type("/plan Add a subtraction function\r")
    term.expect("Only planned")
    term.ready()
    term.type("/run\r")
    out = term.expect("Files: ")
    assert "Plan: add sub next to add." in out


def test_a_greeting_starts_nothing(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    install_fake_agent(agents, "copilot", [PLAN])
    term = open_terminal(repo)
    term.ready()
    term.type("hello\r")
    term.expect("I work on whatever is in this folder")
    term.type("bananas\r")
    term.choose("Should AgentOS start working on 'bananas'?", "\r")
    term.expect("Not started")
    assert "Architecture" not in term.raw


def test_without_any_agent_the_way_on_is_named(
    home: Path, repo: Path, open_terminal: Opener  # noqa: F811
) -> None:
    term = open_terminal(repo)
    term.ready()
    term.type(WISH)
    out = term.expect("--senior")
    assert "/connect gemini, then /allow gemini" in out
    assert "A senior coding agent does it instead" not in out


# -- small windows -----------------------------------------------------------------------------


def test_menus_work_in_a_small_window(
    home: Path, repo: Path, open_terminal: Opener  # noqa: F811
) -> None:
    term = open_terminal(repo, columns=40)
    term.resize(40, 10)
    term.ready()
    term.type("/connect\r")
    term.expect("Which of these 13 providers?")
    term._read(0.5)
    term.type("\x1b[A")  # Up from the first one is the last one.
    term.expect("13. Exa Search")
    time.sleep(0.35)
    term.type("1")
    term._read(0.3)
    term.type("0")
    term.expect("NVIDIA NIM")


def test_long_labels_are_broken_between_words() -> None:
    from app.tui.menu import wrapped

    label = "Merge it into main without passed checks"
    assert wrapped(label, 24) == ["Merge it into main", "without passed checks"]
    assert wrapped("x" * 50, 20) == ["x" * 20, "x" * 20, "x" * 10]
    # Found in the benchmark: unchanged lines of a change lost their indentation.
    assert wrapped("     args = parse()", 40) == ["     args = parse()"]
    assert wrapped("", 40) == [""] and wrapped(" " * 30 + "x" * 15, 20) == ["x" * 15]
    assert " ".join(wrapped(label * 3, 13)).replace(" ", "") == (label * 3).replace(" ", "")
