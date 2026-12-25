# ruff: noqa: F811 - fixtures of other test files are used by name
"""Less quota for seniors, and faults that only a person had found: Phase 12 of the plan."""

from __future__ import annotations

import asyncio
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.database.models import (
    FileOwnership,
    IntegrationProposal,
    ProposalStatus,
    ProviderTurn,
    RateLimitEvent,
    Task,
    WorkerRun,
)
from app.inference.rate_limiter import LONGEST_PAUSE, RateLimiter
from app.models.provider import quota_units
from app.observability.performance import Tokens
from app.orchestration.outcome import absent_files, said_twice
from app.security.sandbox import has_sandbox
from app.services.coding_run_service import CodingRunService, _table_in_short, doubts_about
from app.services.private_files import PrivateFiles
from app.services.quality import Looked
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_free_team import FIXED, build, job, plan, team  # noqa: F401
from app.tests.test_k_tree import (  # noqa: F401
    MAKE,
    ReadingLead,
    Writers,
    dictates,
    edits,
    lead_with,
    part,
    sales_plan,
    texts,
    the_change,
    tree,
    with_a_person,
    work,
    writers,
)
from app.tests.test_orchestration import groq, keychain  # noqa: F401
from app.tests.test_workflow_end_to_end import Terminal, agents, git, repo  # noqa: F401

# -- what Codex is told in every turn --------------------------------------------------------------


@pytest.mark.parametrize("text_only", [True, False])
def test_codex_gets_no_tools_for_what_agentos_does_itself(
    text_only: bool, tmp_path: Path
) -> None:
    """They took 1,900 tokens of each turn, and its own agents would work past every gate."""
    from app.providers.codex.adapter import CodexSDKProvider

    given: list[dict] = []

    async def start(**options: object) -> object:
        given.append(options)
        return SimpleNamespace(id="t1")

    async def resume(_thread: str, **options: object) -> object:
        given.append(options)
        return SimpleNamespace(id="t1")

    provider = CodexSDKProvider()
    provider._sdk = SimpleNamespace(
        Sandbox=SimpleNamespace(read_only="read"), ApprovalMode=SimpleNamespace(deny_all="no")
    )
    provider._load_sdk = lambda: provider._sdk
    provider._codex = SimpleNamespace(thread_start=start, thread_resume=resume)
    config = {"cwd": str(tmp_path), "permission_mode": "PLAN", "agentos_session_id": "s"}
    asyncio.run(provider.create_session({**config, "text_only": text_only}))
    asyncio.run(provider.resume_session("t1"))
    for options in given:
        sent = options["config"]
        assert sent["agents"] == {"enabled": False}
        assert sent["skills"]["include_instructions"] is False
        assert not any(sent["features"].values())
        assert {"apps", "multi_agent", "plugins", "memories"} <= set(sent["features"])
    first, again = given
    assert ("base_instructions" in first) is text_only
    assert ("shell_tool" in first["config"]["features"]) is text_only, "else it reads files"
    assert "shell_tool" not in again["config"]["features"]
    assert again["sandbox"] == "read" and again["approval_mode"] == "no"


# -- quota instead of raw tokens -------------------------------------------------------------------


def test_quota_counts_as_the_provider_does() -> None:
    used = {"input_tokens": 6000, "cached_input_tokens": 3000, "output_tokens": 200}
    assert quota_units("codex", used) == 3000 + 300 + 1000
    assert quota_units("codex", {"input_tokens": 10, "output_tokens": 0}) == 10
    for agent, tokens in (("copilot", used), ("codex", None), ("codex", {"total_tokens": 9})):
        assert quota_units(agent, tokens) is None, "nobody knows, so nothing is claimed"
    both = Tokens(turns=2, tokens=12_400, quota=8_600, quota_turns=2)
    assert "12,400 tokens, counted as 8,600 from the quota" in both.text()
    assert "quota" not in both.model_copy(update={"quota_turns": 1}).text()


# -- a model that is down --------------------------------------------------------------------------


def test_a_model_that_hangs_again_and_again_rests_longer(production_db: Session) -> None:
    """One failed 33 of 35 times, and each try held the work up for a hundred seconds."""
    limiter = RateLimiter(production_db)

    def hang(model: str = "slow") -> float:
        until = limiter.record_rate_limit(
            provider_type="gemini", model_id=model, limit_type="overloaded",
            retry_after_seconds=300,
        )  # fmt: skip
        return round((until - datetime.now(UTC)).total_seconds())

    def later() -> None:
        for row in production_db.query(RateLimitEvent):
            row.observed_at -= timedelta(minutes=61)
        production_db.commit()

    assert [hang(), hang(), hang()] == [300] * 3, "three workers at once are one failure"
    pauses = []
    for _ in range(3):
        later()
        pauses.append(hang())
    assert pauses == [1200, LONGEST_PAUSE, LONGEST_PAUSE]
    assert hang("other") == 300, "it says nothing about another model"
    short = [
        limiter.record_rate_limit(
            provider_type="gemini", model_id="busy", limit_type="overloaded", retry_after_seconds=30
        )
    ]
    for pause in (30, 120):  # Asked again right after each pause.
        for row in production_db.query(RateLimitEvent).filter_by(model_id="busy"):
            row.observed_at -= timedelta(seconds=pause + 1)
        production_db.commit()
        short.append(
            limiter.record_rate_limit(
                provider_type="gemini", model_id="busy", limit_type="overloaded",
                retry_after_seconds=30,
            )  # fmt: skip
        )
    rests = [round((until - datetime.now(UTC)).total_seconds(), -1) for until in short]
    assert rests == [30, 120, 480], "it is not the same failure any more"
    production_db.add(
        WorkerRun(
            provider_type="gemini", model_id="slow", request_id="r", execution_status="completed",
            completed_at=datetime.now(UTC) + timedelta(seconds=1),
        )
    )  # fmt: skip
    production_db.commit()
    assert hang() == 300, "it answered since then"
    stored = production_db.query(RateLimitEvent).filter_by(model_id="slow").all()
    assert max(row.retry_after_seconds for row in stored) == LONGEST_PAUSE


def test_a_limit_of_a_minute_stays_a_limit_of_a_minute(production_db: Session) -> None:
    senior = RateLimiter(production_db, double_repeats=False)
    for _ in range(3):  # It has no other model to turn to, and gives up if it has to wait long.
        until = senior.record_rate_limit(
            provider_type="gemini", model_id="s", limit_type="overloaded", retry_after_seconds=30
        )
        assert (until - datetime.now(UTC)).total_seconds() < 31
    limiter = RateLimiter(production_db)
    for _ in range(3):
        until = limiter.record_rate_limit(provider_type="groq", model_id="m", retry_after_seconds=9)
        assert (until - datetime.now(UTC)).total_seconds() < 10


# -- names and repetitions -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "text", "absent"),
    [
        ("plan.csv", "date,file\n1.1.,posts/a.md\n2.1.,posts/b.md\n", ["posts/b.md"]),
        ("plan.csv", "date;file\n1.1.;posts/b.md\n", ["posts/b.md"]),
        ("plan.csv", "date,note\n1.1.,see posts/b.md for more\n", []),  # Only a remark.
        ("plan.csv", "date,site\n1.1.,example.com\n2.1.,v1.2\n", []),
        ("plan.csv", "date,page\n1.1.,example.com/index.html\n", []),
        ("reels.csv", "date,clip\n1.1.,reel-01.mp4\n", []),  # Still to be filmed.
        ("posts/x.md", "Use `[a](no.md)`\n```\n[b](no.md)\n```\n![x](//cdn.example.com/l.png)", []),
        ("posts/x.md", "[one](a.md) ![two](../img/no.png) [web](https://a.example/b.md)",
         ["../img/no.png"]),
        ("posts/x.md", "Write to b.md tomorrow. [up](../../../etc/passwd.txt)", []),
        ("index.html", '<img src="pic.png?x=1"><a href="#top">x</a><a href="posts/a.md#y">',
         ["pic.png"]),
        ("make.py", "open('posts/b.md')", []),
    ],
)  # fmt: skip
def test_files_that_are_named_have_to_be_there(name: str, text: str, absent: list[str]) -> None:
    """A calendar named five posts that nobody had written. Only a senior saw it."""
    assert absent_files(name, text, lambda item: item == "posts/a.md") == absent


TABLE = "| Month | Revenue |\n|---|---|\n" + "".join(
    f"| 2026-0{n} | €{n}3,146.75 |\n" for n in range(1, 5)
)
SOURCE = "Source: sales.csv, exported on 3 January, all amounts with VAT" + " in euros" * 9


def test_a_report_that_says_everything_twice() -> None:
    assert said_twice("r.md", f"**Total:** €29,452.65\n\n{TABLE}\nIt grew.\n{TABLE}") is not None
    long = "The South region sold more than all the other regions in every single month " * 2
    assert said_twice("r.md", f"{long}\n\nSo:\n\n{long}") is not None


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("r.md", TABLE),
        ("r.md", f"{TABLE}\n{SOURCE}\n\n{TABLE.replace('3,1', '4,2')}\n{SOURCE}\n"),
        ("song.md", "Oh take me home tonight\nWhere all lights are bright\nAnd sing with me\n" * 2),
        ("mail.md", "Hello Ana\n\nBest regards\nMeera Shah\nSpendlog team, Pune office\n" * 3),
        ("r.md", "| a | 0 |\n| b | 0 |\n| c | 0 |\nand\n| a | 0 |\n| b | 0 |\n| c | 0 |\n"),
        ("data.json", f"{TABLE}{TABLE}"),
    ],
)
def test_what_may_well_come_back_is_no_fault(name: str, text: str) -> None:
    assert said_twice(name, text) is None


def test_a_senior_hears_of_missing_files_and_no_free_model_takes_them_out(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict
) -> None:
    table = "date,file\n1,posts/a.md\n2,posts/no.md\n"
    writers.texts = {"plan.csv": [table]}
    log = install_fake_agent(
        agents, "copilot", [tree([part("Plan", "plan.csv")]), {"say": "It is right."}]
    )
    out = work(Terminal(production_db, texts), "Write a series of posts and a calendar for them")
    assert len(writers.jobs) == 1, "they may still have to be written"
    review = read_log(log, "prompt")[1]
    assert "names files that do not exist: posts/no.md. Is that meant?" in review
    assert "names files that do not exist: posts/no.md" in out, "it is still so, and said"


REPEATS = MAKE.replace("Total 42", "Total 42").rstrip() + (
    "\nrows = ''.join(f'| 2026-0{n} | {n}3,146 |\\n' for n in range(1, 5))\n"
    "Path('out/total.txt').write_text('Total 42\\n' + rows + 'again\\n' + rows)\n"
)


def test_a_result_that_says_things_twice_is_a_question_and_costs_nothing(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """As a fault, it cost one more turn of a senior and two more questions to the person."""
    (texts / "sales.csv").write_text("month,amount\n1,20\n2,22\n")
    writers.texts = {"make.py": [REPEATS]}
    log = install_fake_agent(
        agents, "copilot", [sales_plan(), {"say": "It is right.\n\nSECURITY: none"}]
    )
    term = Terminal(production_db, texts)
    asked = with_a_person(term, monkeypatch, [True, True])
    out = work(term, "Compute the total of sales.csv")
    prompts = read_log(log, "prompt")
    assert len(prompts) == 2 and len(writers.jobs) == 1 and len(asked) == 1
    assert "Is that meant?" in prompts[1] and "This is still wrong" not in prompts[1]
    assert "this stands in the text twice" in out and "2026-01 | 13,146" in out


# -- the checks of the project before the review ---------------------------------------------------

TESTED = "import sys\nsys.path.insert(0, 'src')\nimport unittest\nfrom calc import sub\n\n\n"
GOOD = (
    f"{TESTED}class T(unittest.TestCase):\n    def test_a(self):\n        assert sub(3, 1) == 2\n"
)
BAD = GOOD.replace("sub(3, 1)", "sub(3, one)")


def _with_checks(repo: Path) -> None:
    checks = {"verification": {"tests": "python3 -m unittest discover -s tests"}}
    (repo / ".agentos.json").write_text(json.dumps(checks))
    git(repo, "add", ".agentos.json")
    git(repo, "commit", "-qm", "checks")


@pytest.mark.skipif(not has_sandbox(), reason="needs the sandbox of macOS")
@pytest.mark.parametrize("allowed", [True, False])
def test_a_broken_test_goes_back_down_before_the_senior_reads_it(
    allowed: bool, repo: Path, agents: Path, team, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The senior repaired a test that did not even run. In another run it cost a second review."""
    _with_checks(repo)
    client = team(src__calc=FIXED, tests__test_sub=BAD)
    repairs: list[tuple[str, list[str]]] = []
    parts = (job("Subtraction", "src/calc.py"), job("Tests", "tests/test_sub.py"))
    log = install_fake_agent(agents, "copilot", [plan(*parts), {"say": "All of it is right."}])
    term = Terminal(production_db, repo)

    async def mend(_task: Task, name: str, text: str, points: list[str]) -> str:
        repairs.append((name, points))
        return text.replace("sub(3, one)", "sub(3, 1)")

    monkeypatch.setattr(term.shell, "_mend", mend)
    asked = with_a_person(term, monkeypatch, [allowed, True, True])
    build(term)
    assert client.jobs, "free models wrote it"
    review = read_log(log, "prompt")[1]
    assert asked[0].endswith("-m unittest discover -s tests")
    if not allowed:
        assert not repairs and "sub(3, one)" in review and "ran a check" not in review
        return
    assert repairs[0][0] == "tests/test_sub.py" and "one" in repairs[0][1][0]
    assert "sub(3, one)" not in review and "+        assert sub(3, 1) == 2" in review
    assert "ran a check of the project" in review and "passed" in review
    assert len(asked) == 3, "each version, and once more after the review, outside the sandbox"


def test_tests_of_a_missing_part_are_not_run(
    repo: Path, agents: Path, team, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The free model for the main part gave up, and the person was asked to run the tests."""
    _with_checks(repo)
    team(tests__test_sub=GOOD)  # Nobody writes the subtraction.
    parts = (job("Subtraction", "src/calc.py"), job("Tests", "tests/test_sub.py"))
    log = install_fake_agent(
        agents, "copilot", [plan(*parts), {"say": "Done.", "write": {"src/calc.py": FIXED}}]
    )
    term = Terminal(production_db, repo)
    asked = with_a_person(term, monkeypatch, [True, True])
    build(term)
    assert "Still missing" in read_log(log, "prompt")[1]
    # On the version of the senior, then as the check of the change itself.
    assert len(asked) == 2, "only after the senior has added it"


@pytest.mark.skipif(not has_sandbox(), reason="needs the sandbox of macOS")
def test_what_the_closed_copy_cannot_do_is_no_fault_of_the_change(
    repo: Path, agents: Path, team, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    _with_checks(repo)
    online = GOOD + (
        "\n    def test_b(self):\n        import socket\n"
        "        socket.create_connection(('127.0.0.1', 9), 1)\n"
    )
    team(src__calc=FIXED, tests__test_sub=online)
    parts = (job("Subtraction", "src/calc.py"), job("Tests", "tests/test_sub.py"))
    log = install_fake_agent(agents, "copilot", [plan(*parts), {"say": "All of it is right."}])
    term = Terminal(production_db, repo)

    async def mend(*_args: object) -> str:
        raise AssertionError("nothing is wrong with it")

    monkeypatch.setattr(term.shell, "_mend", mend)
    with_a_person(term, monkeypatch, [True, True])
    build(term)
    review = read_log(log, "prompt")[1]
    assert "it says nothing yet" in review and "This is still wrong" not in review


@pytest.mark.parametrize(
    "said",
    [
        "Error: listen EPERM: operation not permitted 127.0.0.1:3000",
        "getaddrinfo ENOTFOUND api.example.com",
        "PermissionError: [Errno 1] Operation not permitted",
        "dial tcp: lookup example.com: no such host",
        "zsh: command not found: jest",
    ],
)
def test_errors_of_the_closed_copy_are_known(said: str) -> None:
    from app.services.outcomes import _NOT_THE_CHANGE

    assert _NOT_THE_CHANGE.search(said)
    assert not _NOT_THE_CHANGE.search("NameError: name 'one' is not defined\nassert 3 == 2")


@pytest.mark.parametrize(
    ("said", "fault"),
    [
        ("ModuleNotFoundError: No module named 'calculator'", True),  # It is called calc.
        ("ModuleNotFoundError: No module named 'calc'", False),  # There, only not found from here.
        ("ModuleNotFoundError: No module named 'numpy'", False),  # The project used it before.
        ("ModuleNotFoundError: No module named 'pytest'", False),  # Nothing in the change names it.
        ("Error: Cannot find module './calculator'", True),
        ("Error: Cannot find module '../src/calc'", True),  # From the wrong folder.
        ("AssertionError: 3 != 2", None),
    ],
)
def test_an_import_of_something_that_is_not_there_is_a_fault(
    said: str, fault: bool | None, repo: Path
) -> None:
    from app.services.outcomes import _asks_for_nothing_there

    (repo / "src/old.py").write_text("import numpy\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "old")
    since = git(repo, "rev-parse", "HEAD")
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests/test_new.py").write_text(
        "from calculator import sub\nimport numpy, calc\n# './calculator' '../src/calc'\n"
    )
    assert _asks_for_nothing_there(said, repo, since) is fault


@pytest.mark.parametrize(
    "module",
    ["-vOtouch PWNED", "-Otouch PWNED", "--open-files-in-pager=touch PWNED", "-e", "a\0b", "$(id)"],
)
def test_what_a_test_prints_is_no_option_for_git(
    module: str, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git would have started that program, outside of the sandbox, before any senior looked."""
    from app.services import outcomes

    seen: list[tuple] = []
    real = outcomes.run_git
    monkeypatch.setattr(
        outcomes, "run_git", lambda *args, **more: (seen.append(args), real(*args, **more))[1]
    )
    since = git(repo, "rev-parse", "HEAD")
    said = f"Error: Cannot find module '{module}'"
    assert outcomes._asks_for_nothing_there(said, repo, since) is None
    assert not list(repo.rglob("*PWNED*")) and not [args for args in seen if "grep" in args]
    outcomes._asks_for_nothing_there("Cannot find module 'left-pad'", repo, since)
    [looked] = [args for args in seen if "grep" in args]
    assert looked[looked.index("left-pad") - 1] == "-e" and looked[-1] == "--"


@pytest.mark.skipif(not has_sandbox(), reason="needs the sandbox of macOS")
def test_an_old_test_that_the_change_breaks_is_not_explained_away(
    repo: Path, agents: Path, team, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """It names only the old test, as most broken things do."""
    (repo / "tests").mkdir(exist_ok=True)
    old = GOOD.replace("import sub", "import add").replace("sub(3, 1) == 2", "add(3, 1) == 4")
    (repo / "tests/test_old.py").write_text(old)
    git(repo, "add", "-A")
    _with_checks(repo)
    team(src__calc=FIXED.replace("a + b", "a + b + 1"), tests__test_sub=GOOD)
    parts = (job("Subtraction", "src/calc.py"), job("Tests", "tests/test_sub.py"))
    log = install_fake_agent(agents, "copilot", [plan(*parts), {"say": "All of it is right."}])
    term = Terminal(production_db, repo)
    with_a_person(term, monkeypatch, [True, True])
    build(term)
    review = read_log(log, "prompt")[1]
    assert "This is still wrong" in review and "Put it right if it was the change" in review


@pytest.mark.skipif(not has_sandbox(), reason="needs the sandbox of macOS")
@pytest.mark.parametrize("about", ["old", "security"])
def test_a_failure_that_no_free_model_should_repair(
    about: str, repo: Path, agents: Path, team, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    (repo / "tests").mkdir(exist_ok=True)
    if about == "old":  # It failed before, and has nothing to do with the change.
        (repo / "tests/test_old.py").write_text(
            "import unittest\n\n\nclass O(unittest.TestCase):\n    def test_o(self):\n"
            "        assert 1 == 2\n"
        )
        git(repo, "add", "-A")
    _with_checks(repo)
    leak = BAD.replace("sub(3, one)", "sub(3, 1) == 9, 'the login token of the admin is wrong'")
    team(src__calc=FIXED, tests__test_sub=GOOD if about == "old" else leak)
    parts = (job("Subtraction", "src/calc.py"), job("Tests", "tests/test_sub.py"))
    log = install_fake_agent(agents, "copilot", [plan(*parts), {"say": "All of it is right."}])
    term = Terminal(production_db, repo)

    async def mend(*_args: object) -> str:
        raise AssertionError("this is not for a free model")

    monkeypatch.setattr(term.shell, "_mend", mend)
    with_a_person(term, monkeypatch, [True, True])
    build(term)
    review = read_log(log, "prompt")[1]
    if about == "old":
        assert "Either the change broke it, or it failed before" in review
        assert "leave it" not in review, "it can well be the change"
    else:
        assert "This is still wrong" in review and "login token" in review


def test_a_change_does_not_choose_what_checks_it(repo: Path, production_db: Session) -> None:
    from app.services.outcomes import try_checks
    from app.services.project_service import ensure_project
    from app.workspaces.verification import VerificationRunner

    _with_checks(repo)
    copy = repo.parent / "copy"
    git(repo, "worktree", "add", "-q", str(copy), "-b", "copy")
    (copy / ".agentos.json").write_text('{"verification": {"tests": "rm -rf ."}}')
    asked: list[list[str]] = []

    class Runner(VerificationRunner):
        def run_for_proposal(self, *_args: object, commands: list, **_more: object) -> dict:
            asked.extend(item.argv for item in commands)
            assert all(set(item.scopes) >= {"program"} for item in commands), "in the sandbox"
            assert all(item.check_type == "program" for item in commands)
            return {"checks": [{"executed": True, "status": "PASSED", "exit_code": 0}]}

    project = ensure_project(production_db, repo, "")
    runner = Runner(production_db)
    tried = try_checks(runner, project, copy, since="HEAD", human_actor="me", by="")
    if has_sandbox():
        assert tried is not None and tried.checks and not tried.problems
        assert asked == [["python3", "-m", "unittest", "discover", "-s", "tests"]]
    asked.clear()
    assert try_checks(runner, project, repo, since="HEAD", human_actor="me", by="") is None
    assert not asked, "never in the project itself"


@pytest.mark.parametrize("command", ["python3 -m unittest", "pytest -q", "make test"])
def test_a_person_can_see_the_whole_change_before_its_tests_run(
    command: str, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.services.outcomes import changed_since_commit
    from app.workspaces import verification_approval as asks

    before = git(repo, "rev-parse", "HEAD").strip()
    (repo / "src/calc.py").write_text("x = 'SAVED'\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "saved by an agent that had to stop")
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests/.gitignore").write_text("*\n")  # It hides itself and what lies beside it.
    (repo / "tests/test_new.py").write_text("y = 'HIDDEN'\n")
    (repo / "tests/test_doc.txt").write_text(">>> 'RUNS TOO'\n")
    (repo / "tests/__pycache__").mkdir()
    (repo / "tests/__pycache__/a.pyc").write_text("x")
    names = ["src/calc.py", "tests/.gitignore", "tests/test_doc.txt", "tests/test_new.py"]
    assert changed_since_commit(repo, before) == names
    answers, offered = ["show", "no"], []

    def choose(_question: str, choices: list, **_more: object) -> str:
        offered.append([choice.label for choice in choices])
        return answers.pop(0)

    monkeypatch.setattr("app.tui.menu.choose", choose)
    asked = SimpleNamespace(
        canonical_working_dir=str(repo), argv_redacted_preview=command,
        scopes_json=["program", "version-1", f"changed-since-{before}"],
    )  # fmt: skip
    assert asks._ask_about_program(asked) is False
    assert "and 1 more first" in offered[0][-1]
    shown = capsys.readouterr().out
    assert all(word in shown for word in ("SAVED", "HIDDEN", "RUNS TOO"))


def test_free_models_do_not_hide_files_from_git() -> None:
    from app.security.file_policy import steers

    assert steers(".gitignore") and steers("tests/.gitignore")
    assert steers("src/node_modules/helper/index.js") and steers(".venv/lib/x.py")


def test_a_clone_goes_away_even_if_a_program_locked_it(tmp_path: Path) -> None:
    from app.services.outcomes import _sweep

    clone, kept = tmp_path / ".run-1", tmp_path / "kept"
    (clone / "deep").mkdir(parents=True)
    kept.mkdir()
    (kept / "mine.txt").write_text("x")
    (clone / "deep/a.txt").write_text("x")
    (clone / "link").symlink_to(kept)
    subprocess.run(["/usr/bin/chflags", "uchg", str(clone / "deep/a.txt")], check=True)
    (clone / "deep").chmod(0)
    clone.chmod(0)
    _sweep(clone)
    assert not clone.exists() and (kept / "mine.txt").read_text() == "x"
    (tmp_path / ".run-2").symlink_to(kept)
    _sweep(tmp_path / ".run-2")
    assert (kept / "mine.txt").exists() and not (tmp_path / ".run-2").is_symlink()


def test_the_next_senior_still_gets_the_change(
    repo: Path, agents: Path, team, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The first one reached its limit. What it had was saved, so the second saw no change."""
    _with_checks(repo)
    team(src__calc=FIXED, tests__test_sub=GOOD)
    parts = (job("Subtraction", "src/calc.py"), job("Tests", "tests/test_sub.py"))
    log = install_fake_agent(
        agents, "copilot",
        [plan(*parts), {"say": "You've hit your usage limit."}, {"say": "All of it is right."}],
    )  # fmt: skip
    term = Terminal(production_db, repo)
    with_a_person(term, monkeypatch, [False] * 4)  # A no must not empty it either.
    build(term)
    step = production_db.query(Task).filter(Task.name.contains(":impl]")).first()
    if step.status != "COMPLETED" and len(read_log(log, "prompt")) < 3:
        term.type(f"/run copilot {step.id[:8]}")
    first, second = read_log(log, "prompt")[1:3]
    assert "+def sub" in first and "+def sub" in second


@pytest.mark.skipif(not has_sandbox(), reason="needs the sandbox of macOS")
def test_a_test_cannot_print_secrets_to_a_free_model(
    repo: Path, agents: Path, team, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    (repo / "db.sqlite3").write_text("MARKER")
    git(repo, "add", "-f", "db.sqlite3")
    _with_checks(repo)
    team(src__calc=FIXED, tests__test_sub=BAD)
    parts = (job("Subtraction", "src/calc.py"), job("Tests", "tests/test_sub.py"))
    log = install_fake_agent(agents, "copilot", [plan(*parts), {"say": "All of it is right."}])
    term = Terminal(production_db, repo)

    async def mend(*_args: object) -> str:
        raise AssertionError("it would get what the test printed")

    monkeypatch.setattr(term.shell, "_mend", mend)
    with_a_person(term, monkeypatch, [True, True])
    build(term)
    assert "This is still wrong" in read_log(log, "prompt")[1], "the senior hears of it"


# -- follow-ups ------------------------------------------------------------------------------------


def test_a_follow_up_knows_what_was_asked_for_before(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict
) -> None:
    """"Make it shorter" lost what the first request had wanted, and nobody noticed."""
    first = "Write a post for the launch that ends with a question"
    writers.read = {"file": "posts/new.md", "checks": [], "questions": ["Is it friendly?"]}
    writers.texts = {"posts/new.md": ["It is free and works offline. Shall we?", "Free. Shall we?"]}
    log = install_fake_agent(agents, "copilot", [{"say": "It is right."}, {"say": "Right."}])
    term = Terminal(production_db, texts)
    work(term, first)
    change = the_change(production_db)
    assert "Earlier requests" not in read_log(log, "prompt")[0]
    change.status = ProposalStatus.MERGED.value
    production_db.query(FileOwnership).delete()  # As after a merge.
    production_db.commit()
    (texts / "posts/new.md").write_text("It is free and works offline. Shall we?\n")
    git(texts, "add", "-A")
    git(texts, "commit", "-qm", "merged")
    writers.judged.clear()
    work(term, "Change posts/new.md: Make it shorter")
    assert first in read_log(log, "prompt")[1], "the lead knows it"
    assert any(first in packet["earlier_requests"] for packet in writers.judged)
    other = Task(
        project_id=change.project_id, name="t", role_required="maker",
        description="Do it.\nObjective: Change posts/a.md: Make it shorter",
    )  # fmt: skip
    production_db.add(other)
    production_db.commit()
    from app.services.earlier import asked_before

    assert asked_before(production_db, other) == "", "it was about another file"
    assert first in asked_before(production_db, step := Task(
        project_id=change.project_id, name="t", role_required="maker",
        description="Do it.\nObjective: Change posts/new.md: Make it funny",
    ))  # fmt: skip
    production_db.expunge(step) if step in production_db else None
    other.description = "Do it.\nObjective: Shorten posts/brand-new.md"
    assert asked_before(production_db, other) == "", "its name only ends the same"


def test_the_first_wish_is_never_forgotten(texts: Path, production_db: Session) -> None:
    from app.database.models import Workspace
    from app.services.earlier import asked_before
    from app.services.project_service import ensure_project

    project = ensure_project(production_db, texts, "")

    def merged(wish: str, day: int) -> None:
        root = Task(project_id=project.id, name="o", description=wish, role_required="objective")
        production_db.add(root)
        production_db.flush()
        step = Task(
            project_id=project.id, parent_task_id=root.id, name="m", role_required="maker",
            description=f"Make it.\nObjective: {wish}",
        )  # fmt: skip
        production_db.add(step)
        production_db.flush()
        place = Workspace(
            project_id=project.id, task_id=step.id, worktree_path=str(texts / str(day)),
            branch_name=f"s{day}", status="ACTIVE",
        )  # fmt: skip
        production_db.add(place)
        production_db.flush()
        production_db.add(
            IntegrationProposal(
                project_id=project.id, task_id=step.id, workspace_id=place.id,
                source_branch=f"s{day}", target_branch="main", base_commit="b", head_commit="h",
                diff_hash=str(day), status=ProposalStatus.MERGED.value,
                changed_files_json=["posts/a.md"], created_at=datetime(2026, 12, day, tzinfo=UTC),
            )
        )  # fmt: skip
        production_db.commit()

    wishes = ["Write posts/a.md, we open on 5 March", "2: posts/a.md funny", "3: posts/a.md in red",
              "4: posts/a.md in German", "5: posts/a.md in English"]  # fmt: skip
    for day, wish in enumerate(wishes, 1):
        merged(wish, day)
    now = Task(project_id=project.id, name="n", role_required="maker",
               description="Make it.\nObjective: Change posts/a.md: Make it shorter")  # fmt: skip
    production_db.add(now)
    production_db.commit()
    assert asked_before(production_db, now).splitlines() == [
        f"- {wishes[0]}", f"- {wishes[3]}", f"- {wishes[4]}"
    ]  # fmt: skip


def test_a_correction_says_what_still_has_to_be_there(
    repo: Path, agents: Path, groq, production_db: Session
) -> None:
    """After "it stands there twice", a free model took both out."""
    from app.tests.test_free_team import ADD, FIX, plan_step

    groq.edits = [{"path": "src/calc.py", "old_text": ADD, "new_text": FIXED}]
    install_fake_agent(agents, "copilot", [{"say": "It is right."}, {"say": "Now it is."}])
    term = Terminal(production_db, repo)
    for line in (FIX, "/permission AUTO_EDIT", "/run", "/run copilot --scope src/"):
        term.type(line)
    first = production_db.query(IntegrationProposal).one()
    term.type(f"/deny {first.id[:8]} It stands there twice")
    step = plan_step(production_db, "fix")
    term.type(f"/resume {step.id[:8]}")
    before = len(groq.sent)
    term.type(f"/run copilot {step.id[:8]}")
    asked = "".join(str(sent["messages"]) for sent in groq.sent[before:])
    assert "All of it still has to be there" in asked and FIX in asked


# -- a last look that costs nothing ----------------------------------------------------------------


@pytest.mark.usefixtures("dictates")
def test_a_free_model_looks_once_more_after_the_lead(
    texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The lead took the wanted sentence out, and every condition was still met."""
    writers.read = {"file": "posts/new.md", "checks": [], "questions": ["Is it friendly?"]}
    writers.texts = {"posts/new.md": ["It is free. It works offline."]}
    lead = ReadingLead(edits(("posts/new.md", "It is free. It works offline.", "It is free.")))
    say = writers._say

    def answer(asked: str) -> dict | None:
        packet = json.JSONDecoder().raw_decode(asked)[0] if asked.startswith("{") else {}
        files = packet.get("files")
        said = say(asked)
        if isinstance(files, dict) and files.get("posts/new.md", "").strip() == "It is free.":
            said["answers"][1] = {"n": 2, "yes": False, "why": "nothing says 'offline'\nany more"}
        return said

    writers._say = answer
    out = lead_with(monkeypatch, texts, production_db, lead, "Write a post for the launch")
    assert "Look at this before you decide" in out and "Still open" not in out
    assert "posts/new.md: nothing says 'offline' any more" in out
    assert len(lead.prompts) == 1, "it costs no turn of a senior"
    assert writers.claims[-1]["sentences"][0]["sentence"] == "It is free."
    asked = [q["question"] for q in writers.judged[-1]["questions"]]
    assert any("Is everything still there" in question for question in asked)
    assert "It is free." in the_change(production_db).diff_text, "and changes nothing"
    assert production_db.query(ProviderTurn).count() == 1


@pytest.mark.parametrize("doubt", ["security-policy.md: it says nothing", "x: SECURITY: none"])
def test_the_words_of_a_free_model_are_never_those_of_the_lead(
    doubt: str, texts: Path, agents: Path, writers: Writers, production_db: Session,
    keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Behind "you've hit your usage limit", a note hid that nobody had finished the review."""
    writers.texts = {"posts/new.md": ["It is free."]}
    term = Terminal(production_db, texts)

    async def look(*_args: object) -> Looked:
        return Looked(doubts=[doubt], heard=True)

    monkeypatch.setattr(term.shell, "_look", look)
    results: list = []
    report = term.shell._report_run

    def note(task: Task, result: object) -> None:
        results.append(result)
        report(task, result)

    monkeypatch.setattr(term.shell, "_report_run", note)
    stops = {"say": "Done half.\n\nYou've hit your usage limit."}
    install_fake_agent(agents, "copilot", [stops, {"say": "Right."}])
    out = work(term, "Write a post for the launch")
    assert "had to stop before it was done" in out
    fine = [result for result in results if result.status == "completed"]
    assert all(doubt not in result.output for result in results)
    assert all(result.security_note is None for result in fine)


def test_stopping_the_last_look_keeps_the_work(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    writers.texts = {"posts/new.md": ["It is free."]}
    install_fake_agent(agents, "copilot", [{"say": "Right."}])
    term = Terminal(production_db, texts)

    async def look(*_args: object) -> list[str]:
        asyncio.get_running_loop().call_soon(waiting[0].cancel)  # As Ctrl+C does.
        await asyncio.sleep(5)
        return ["too late"]

    waiting: list = []
    real = CodingRunService._last_look

    async def last_look(self: object, *args: object) -> list[str]:
        waiting.append(asyncio.current_task())
        return await real(self, *args)

    monkeypatch.setattr(term.shell, "_look", look)
    monkeypatch.setattr(CodingRunService, "_last_look", last_look)
    out = work(term, "Write a post for the launch")
    assert "Ctrl+C skips that" in out and "The work of the senior is kept" in out
    assert the_change(production_db).changed_files_json == ["posts/new.md"]


@pytest.mark.parametrize("status", ["READY_FOR_REVIEW", "CHECKS_FAILED"])
def test_doubts_stand_where_the_decision_is_made(
    status: str, texts: Path, agents: Path, writers: Writers, production_db: Session,
    keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from app.tui.guided import GuidedWork

    writers.texts = {"posts/new.md": ["It is free."]}
    install_fake_agent(agents, "copilot", [{"say": "Right."}])
    term = Terminal(production_db, texts)

    async def look(*_args: object) -> Looked:
        return Looked(doubts=[f"doubt number {n}" for n in range(9)], heard=True)

    monkeypatch.setattr(term.shell, "_look", look)
    work(term, "Write a post for the launch")
    change = the_change(production_db)
    change.status = status
    production_db.commit()
    kept = doubts_about(production_db, change.task_id)
    assert kept[0] == "doubt number 0" and kept[-1] == "and 3 more like these" and len(kept) == 7
    out = term.type(f"/diff {change.id[:8]}")
    assert "doubt number 0" in out, "also with /diff, much later"
    said: list[str] = []
    guided = object.__new__(GuidedWork)
    guided.db, guided._seen_change = production_db, ("", False)
    guided._show_change = lambda _change: True
    guided._say_doubts = lambda key: said.extend(doubts_about(production_db, key))
    guided._say = lambda text, **_more: said.append(text)
    guided._say_quality = lambda _change: said.append("[what was checked]")
    guided._after_failed_checks = lambda _change: said.append("[asks about the failed checks]")
    guided._show_results = lambda _change: (_ for _ in ()).throw(StopIteration("[asks]"))
    if status == "CHECKS_FAILED":
        guided._decide(change, set())
        assert said[-1] == "[asks about the failed checks]"
    else:
        with pytest.raises((StopIteration, RuntimeError)):
            guided._decide(change, set())
    assert any("doubt number 0" in line for line in said), "before the question"


def test_a_program_cannot_print_secrets_to_a_free_model(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    (texts / "sales.csv").write_text("month,amount\n1,20\n2,22\n")
    (texts / "shop.sqlite").write_text("MARKER")
    git(texts, "add", "-f", "shop.sqlite")
    git(texts, "commit", "-qm", "shop")
    crash = "raise SystemExit(open('shop.sqlite').read())\n"
    writers.texts = {"make.py": [crash]}
    log = install_fake_agent(
        agents, "copilot", [sales_plan(), {"say": "I see it.\n\nSECURITY: none"}]
    )
    term = Terminal(production_db, texts)
    with_a_person(term, monkeypatch, [True, True])
    work(term, "Compute the total of sales.csv")
    assert len(writers.jobs) == 1 and "MARKER" not in str(writers.jobs + writers.judged)
    assert "This is still wrong" in read_log(log, "prompt")[1], "the senior does it"


def test_a_look_that_hangs_is_given_up(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    writers.texts = {"posts/new.md": ["It is free. See ![logo](../img/logo.png) and ![x](no.png)"]}
    (texts / ".gitignore").write_text("img/\n")
    (texts / "img").mkdir()
    (texts / "img/logo.png").write_text("x")
    git(texts, "add", ".gitignore")
    git(texts, "commit", "-qm", "ignore")
    install_fake_agent(agents, "copilot", [{"say": "Right."}])
    term = Terminal(production_db, texts)

    async def look(*_args: object) -> list[str]:
        await asyncio.sleep(60)
        return []

    monkeypatch.setattr(term.shell, "_look", look)
    monkeypatch.setattr("app.services.coding_run_service.LOOK_SECONDS", 0.05)
    out = work(term, "Write a post for the launch")
    change = the_change(production_db)
    assert doubts_about(production_db, change.task_id) == [
        "posts/new.md names files that do not exist: no.png"
    ], "a picture that Git leaves out is there"
    assert "no.png" in out


def test_after_a_skipped_look_ctrl_c_still_stops_the_checks() -> None:
    """It was ignored for 15 seconds, under a line that says "Ctrl+C stops them"."""
    import os
    import signal
    import threading
    import time

    from app.tui.stopping import go_on, run_to_the_end, while_blocking

    steps: list[str] = []

    async def run() -> None:
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            asyncio.current_task().uncancel()
            go_on()
            steps.append("skipped")
        while_blocking(lambda: time.sleep(0.5))
        steps.append("a double press does no harm")
        while_blocking(lambda: time.sleep(6))
        steps.append("never")

    for after in (0.3, 0.6, 3.0):
        threading.Timer(after, os.kill, (os.getpid(), signal.SIGINT)).start()
    with pytest.raises(KeyboardInterrupt):
        run_to_the_end(run())
    assert steps == ["skipped", "a double press does no harm"]


def test_a_stop_while_the_agent_closes_is_settled(
    texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The person read "interrupted", and the task still said RUNNING."""
    writers.texts = {"posts/new.md": ["It is free."]}
    lead = ReadingLead("Right.\n\nEDITS:\n" + json.dumps({"edits": []}))

    pressed: list[bool] = []

    async def close_session(_session: str) -> None:
        if not pressed:
            pressed.append(True)
            asyncio.get_running_loop().call_soon(asyncio.current_task().cancel)
            await asyncio.sleep(5)

    async def closing(self: object, adapter: object, session: str) -> None:
        await adapter.close_session(session)

    lead.close_session = close_session
    monkeypatch.setattr(CodingRunService, "_close_agent", closing)
    with pytest.raises((asyncio.CancelledError, KeyboardInterrupt)):
        lead_with(monkeypatch, texts, production_db, lead, "Write a post for the launch")
    production_db.expire_all()
    make = production_db.query(Task).filter(Task.name.contains(":make]")).first()
    assert make.status == "INTERRUPTED"


@pytest.mark.parametrize("answer", [None, []])
def test_silence_after_the_last_look_is_said(
    answer: list | None, texts: Path, agents: Path, writers: Writers, production_db: Session,
    keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    writers.texts = {"posts/new.md": ["It is free."]}
    install_fake_agent(agents, "copilot", [{"say": "Right."}])
    term = Terminal(production_db, texts)

    async def look(*_args: object) -> Looked | None:
        return answer if answer is None else Looked(doubts=answer, heard=True)

    monkeypatch.setattr(term.shell, "_look", look)
    out = work(term, "Write a post for the launch")
    assert ("No free model could look at it" in out) is (answer is None)


def test_a_task_stopped_in_another_window_stops_during_the_look(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    writers.texts = {"posts/new.md": ["It is free."]}
    install_fake_agent(agents, "copilot", [{"say": "Right."}])
    term = Terminal(production_db, texts)

    async def look(task: Task, *_more: object) -> list[str]:
        production_db.query(Task).filter_by(id=task.id).update({"status": "CANCELLED"})
        production_db.commit()
        await asyncio.sleep(20)
        return []

    monkeypatch.setattr(term.shell, "_look", look)
    out = work(term, "Write a post for the launch")
    assert "was cancelled from another window" in out
    assert production_db.query(IntegrationProposal).count() == 0


def test_matters_of_security_get_no_last_look(
    texts: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = object.__new__(CodingRunService)
    service.db = production_db
    where = "app.services.coding_run_service"
    monkeypatch.setattr(f"{where}.tree_of", lambda *_a: object())
    monkeypatch.setattr(f"{where}.contract_of", lambda _t: SimpleNamespace(risk="high"))
    monkeypatch.setattr(service, "_wish", lambda _task: "", raising=False)
    monkeypatch.setattr(service, "_names_of_change", lambda _space: ["a.md"], raising=False)
    monkeypatch.setattr(service, "_drawn", lambda *_a: {}, raising=False)
    monkeypatch.setattr(service, "_drawn_by_programs", lambda *_a: {}, raising=False)
    nobody = "no model may look"
    monkeypatch.setattr(service, "look", lambda *_a: pytest.fail(nobody), raising=False)
    monkeypatch.setattr(f"{where}.keep_record", lambda *_a: None)
    workspace = SimpleNamespace(worktree_path=str(texts))
    assert asyncio.run(service._last_look(None, workspace)) == []


def test_a_look_that_fails_costs_nothing(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    writers.texts = {"posts/new.md": ["It is free."]}
    install_fake_agent(agents, "copilot", [{"say": "Right."}])
    term = Terminal(production_db, texts)

    async def look(*_args: object) -> list[str]:
        raise OSError("database is locked")

    monkeypatch.setattr(term.shell, "_look", look)
    work(term, "Write a post for the launch")
    assert the_change(production_db).changed_files_json == ["posts/new.md"]


@pytest.mark.parametrize(
    ("wish", "beside", "seen"),
    [
        ("Compute the total of sales.csv", None, True),
        ("Compute the total of our numbers", None, False),  # Only the plan names the table.
        ("Compute the total of sales.csv", "orders.xlsx", False),
        ("Compute the total of sales.csv", "shop.sqlite", False),
        ("Compute the total of sales.csv", "salaries.md", False),
    ],
)
def test_what_comes_out_of_a_private_table_stays_here(
    wish: str, beside: str | None, seen: bool, texts: Path, agents: Path, writers: Writers,
    production_db: Session, keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    (texts / "sales.csv").write_text("month,amount\n1,20\n2,22\n")
    if beside is not None:
        (texts / beside).write_text("PRIVATE")
        git(texts, "add", "-f", beside)
        git(texts, "commit", "-qm", "more")
    writers.texts = {"make.py": [MAKE]}
    install_fake_agent(
        agents, "copilot", [sales_plan(), {"say": "It is right.\n\nSECURITY: none"}]
    )
    term = Terminal(production_db, texts)
    with_a_person(term, monkeypatch, [True, True])
    work(term, wish)
    sent = [packet["files"] for packet in writers.judged]
    assert any("Total 42" in str(files) for files in sent) is seen


# -- each sentence against the facts ---------------------------------------------------------------


def test_a_text_is_taken_apart_into_what_it_claims() -> None:
    from app.services.tree_work import _plain, sentences

    text = (
        "# A title that is long enough\n## Open since 2019\n\n"
        "It began in 2019. It is open 10:00–15:00 today! Hi.\n\n"
        "- **Free** for all [people](https://a.example/x.y)\n1. बचत करना आसान है। सब मुफ़्त है।\n"
        "[Show the empty room.] Then she says it loud.\n- Vegan, gluten-free\nOnly €5!\n"
        "我们的咖啡馆二〇一九年开业。欢迎大家来修理东西。\n"
    )
    assert sentences(text) == [
        "A title that is long enough", "Open since 2019", "It began in 2019.",
        "It is open 10:00–15:00 today!",
        "Free for all people",
        "बचत करना आसान है।", "सब मुफ़्त है।", "Then she says it loud.",
        "Vegan, gluten-free", "Only €5!", "我们的咖啡馆二〇一九年开业。", "欢迎大家来修理东西。",
    ]  # fmt: skip
    names = ("@cf/openai/gpt-oss-120b", "openai/gpt-oss-120b:free", "gpt-oss-120b")
    assert {_plain(name) for name in names} == {"gpt-oss-120b"}


def test_a_wrong_claim_goes_back_down_with_what_the_facts_say(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict
) -> None:
    """"Founded in 2019 by 34 volunteers" reached the person. All its numbers were right."""
    writers.read = {"file": "posts/new.md", "checks": [], "questions": ["Is it friendly?"]}
    writers.texts = {"posts/new.md": ["Nice to meet you. It syncs with your bank."] * 2
                     + ["It is free and works offline."]}  # fmt: skip
    writers.wrong = {"your bank": "the facts say it works offline"}
    log = install_fake_agent(agents, "copilot", [{"say": "It is right."}])
    work(Terminal(production_db, texts), "Write a post for the launch")
    assert "Earlier requests" not in read_log(log, "prompt")[0]
    repair = next(job for job in writers.jobs if "is nearly right" in job)
    assert "'It syncs with your bank.'" in repair and "the facts say it works offline" in repair
    assert "Nice to meet you" not in repair, "only what is wrong"
    review = read_log(log, "prompt")[0]
    assert "It is free and works offline." in review and "your bank" in review, "it hears of it"


@pytest.mark.parametrize(
    ("item", "said"),
    [
        ({"yes": True}, True), ({"yes": False}, False), ({"answer": "yes"}, True),
        ({"answer": "No"}, False), ({"yes": "true"}, True), ({"answer": "maybe"}, None), ({}, None),
        ({"yes": 1}, None),
    ],
)  # fmt: skip
def test_an_answer_in_another_form_is_not_lost(item: dict, said: bool | None) -> None:
    """In real runs, both questions of the lead counted as not answered."""
    from app.services.tree_work import _yes_or_no

    assert _yes_or_no(item) is said


def _judge(tmp_path: Path, replies: list) -> tuple:
    """A judge in an empty project, whose second model answers with ``replies``."""
    from app.services.tree_work import Opinion, TreeWork

    judge = object.__new__(TreeWork)
    judge._places, judge._free_again = (lambda: 2), (lambda: None)
    judge.private = PrivateFiles("Write it")
    judge.root, judge.tree, judge.heard, sent = tmp_path, None, False, []
    judge.entries = []
    (tmp_path / "brand.md").write_text("The tool is free.")
    git(tmp_path, "init", "-q")
    judge.task = SimpleNamespace(id="t" * 36, description="x\nObjective: Write it")
    judge.step = SimpleNamespace(
        db=None,
        found_before=lambda _task: "On the web: it opens in May.",
        hints=lambda *_args: "",
    )

    async def opinion(packet: dict, **_more: object) -> object:
        sent.append(packet)
        reply = replies.pop(0)
        return Opinion(answered=reply[0], no=reply[1]) if isinstance(reply, tuple) else reply

    judge._second_opinion = opinion
    return judge, sent


@pytest.mark.parametrize(
    ("reply", "open_ones"), [(None, 3), ((set(), {}), 3), (({1}, {}), 2), (({1, 2, 3}, {}), 0)]
)
def test_silence_about_a_sentence_is_no_yes(
    reply: tuple | None, open_ones: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.services.tree_work.asked_before", lambda *_a: "we open on 5 March")
    monkeypatch.setattr("app.services.tree_work.notes_about_photos", lambda *_a: {})
    monkeypatch.setattr("app.services.tree_work.about_photos", lambda *_a: "")
    judge, sent = _judge(tmp_path, [reply])
    (tmp_path / "a.md").write_text("It was red before.")
    no, nobody = asyncio.run(judge._claims({"a.md": "It is free now. It opens in May. It is red."}))
    assert no == {}
    said = f"a.md: {open_ones} of its sentences were not compared with the facts"
    if open_ones == 3:
        said = "a.md: no free model was there to compare this with the facts. Do that, and change"
    assert [item.startswith(said) for item in nobody] == ([True] if open_ones else [])
    assert sent[0]["earlier_requests"] .endswith("| we open on 5 March"), "so that it can be named"
    assert "opens in May" in sent[0]["found_before"] and "red before" in sent[0]["facts"]
    assert "--- old a.md ---" in sent[0]["facts"] and "text_before" not in sent[0]


def test_an_old_result_is_not_sent_along(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """It was worked out from salaries, and lies in a folder that Git leaves out."""
    monkeypatch.setattr("app.services.tree_work.asked_before", lambda *_a: "")
    monkeypatch.setattr("app.services.tree_work.notes_about_photos", lambda *_a: {})
    monkeypatch.setattr("app.services.tree_work.about_photos", lambda *_a: "")
    judge, sent = _judge(tmp_path, [({1}, {})])
    (tmp_path / "total.txt").write_text("PRIVATE")
    (tmp_path / ".gitignore").write_text("total.txt\n")
    asyncio.run(judge._claims({"total.txt": "The total is 42."}))
    assert "text_before" not in sent[0] and "42" in str(sent) and "PRIVATE" not in str(sent)


def test_nobody_doubts_the_numbers_that_a_program_worked_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seven doubts stood under a right report: "Sales data not provided in facts"."""
    monkeypatch.setattr("app.services.tree_work.notes_about_photos", lambda *_a: {})
    judge, sent = _judge(tmp_path, [])
    program = SimpleNamespace(creates=["report.md"])
    judge.tree = SimpleNamespace(outcome=SimpleNamespace(programs=[program]))
    assert asyncio.run(judge._claims({"report.md": "The total is 94,939 euros."})) == ({}, [])
    assert not sent


def test_the_live_view_shows_words_and_no_code_for_agentos() -> None:
    from rich.console import Console

    from app.tui.progress import RunProgress

    view = RunProgress(Console(), "codex")
    for piece in ("I made it sh", "orter.\n\nEDI", "TS:\n", '{"edits": [{"path": ', '"x"}]}'):
        view._hear(piece)
    assert view._answer_rows(80) == ["I made it shorter.", "Writes it down for AgentOS ..."]
    view.forget()
    view._hear("The edits: they are small.\nAnd more\n")
    assert view._answer_rows(80) == ["The edits: they are small.", "And more"]


def test_a_repair_knows_the_earlier_wish_and_the_repetition_is_asked_about(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.orchestration.outcome import Outcome
    from app.orchestration.tree import Tree
    from app.services.tree_work import Made

    monkeypatch.setattr("app.services.tree_work.asked_before", lambda *_a: "we open on 5 March")
    monkeypatch.setattr("app.services.tree_work.notes_about_photos", lambda *_a: {})
    monkeypatch.setattr("app.services.tree_work.about_photos", lambda *_a: "")
    judge, _sent = _judge(tmp_path, [])
    assert "we open on 5 March" in judge._rules("a.md") and "tool is free" in judge._rules("a.md")
    judge.made, judge.tree = Made(), Tree(parts=[], outcome=Outcome(), questions=[])
    judge._written = lambda: {"r.md": f"{TABLE}\nand\n{TABLE}"}
    judge._sources = lambda: TABLE

    async def judged(*_args: object) -> tuple[dict, list]:
        return {}, []

    judge._judged = judged
    asyncio.run(judge._gates(judge.tree))
    assert any("this stands in the text twice" in point for point in judge.made.open_points)


def _rests_after(db: Session, info: object, *, seconds: float) -> list[dict]:
    """What the pool writes down after the only model answered with this error."""
    from app.inference.base import InferenceError
    from app.inference.schemas.request import ChatMessage, RoutingRequirement
    from app.inference.worker_pool import InferenceWorkerPool

    pool, rests = object.__new__(InferenceWorkerPool), []
    route = SimpleNamespace(
        selected=SimpleNamespace(provider_type="groq", model_id="m"), decision_id="d",
        mode=SimpleNamespace(value="x"), reason="none",
    )  # fmt: skip
    pool.db, pool.tokens_per_byte, pool.adapters = db, 0.4, {"groq": object()}
    pool.router = SimpleNamespace(route=lambda *_a, **_k: route)
    pool.rate_limiter = SimpleNamespace(record_rate_limit=lambda **facts: rests.append(facts))
    pool.note_outcome = lambda *_a, **_k: None

    async def fail(**_more: object) -> None:
        raise InferenceError(info)

    pool._execute_single = fail
    need = RoutingRequirement(task_type="general_reasoning", timeout_seconds=seconds)
    with pytest.raises(InferenceError):
        asyncio.run(
            pool.execute_routed(
                requirement=need, messages=[ChatMessage(role="user", content="x")],
                models=[SimpleNamespace(provider_type="other", model_id="o")], max_fallbacks=1,
            )  # fmt: skip
        )
    return rests


def test_a_slow_judge_rests_only_for_a_minute(production_db: Session) -> None:
    from app.inference.schemas.response import InferenceErrorInfo
    from app.services.tree_work import OPINION_SECONDS

    assert OPINION_SECONDS < 60
    info = InferenceErrorInfo(provider_type="groq", code="timeout", message="too slow")
    rests = [
        _rests_after(production_db, info, seconds=seconds)[0]["retry_after_seconds"]
        for seconds in (OPINION_SECONDS, 60.0)
    ]
    assert rests == [60.0, 300.0]


def test_a_long_text_is_compared_in_parts_and_the_points_stay_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.tree_work import MAX_CLAIMS, _some

    monkeypatch.setattr("app.services.tree_work.asked_before", lambda *_a: "")
    monkeypatch.setattr("app.services.tree_work.notes_about_photos", lambda *_a: {})
    monkeypatch.setattr("app.services.tree_work.about_photos", lambda *_a: "")
    every = set(range(1, MAX_CLAIMS + 1))
    judge, sent = _judge(tmp_path, [(every, dict.fromkeys(every, "no")), (every, {})])
    lines = [f"Sentence number {n} says something." for n in range(MAX_CLAIMS * 2 + 7)]
    no, nobody = asyncio.run(judge._claims({"a.md": "\n".join(lines)}))
    assert [len(packet["sentences"]) for packet in sent] == [MAX_CLAIMS] * 2
    assert len(no["a.md"]) == MAX_CLAIMS and "a.md: 7 of its sentences" in nobody[0]
    assert len(_some(no["a.md"])) == 6 and _some(no["a.md"])[-1] == "and 19 more like these"


@pytest.mark.parametrize("why", ["nobody else is there", "the others are at their limit"])
@pytest.mark.parametrize("author_too", [True, False])
def test_another_model_judges_if_there_is_one(why: str, author_too: bool) -> None:
    """In three real runs, all others were at their limit, and the senior wrote everything anew."""
    from app.inference.base import InferenceError
    from app.inference.router import RoutingMode
    from app.inference.schemas.request import RoutingRequirement
    from app.inference.schemas.response import InferenceErrorInfo
    from app.inference.worker_pool import NoEligibleModelError
    from app.services.tree_work import TreeWork

    wrote, twin = ("groq", "openai/gpt-oss-120b"), ("cloudflare", "@cf/openai/gpt-oss-120b")
    known = [SimpleNamespace(provider_type=a, model_id=b) for a, b in (wrote, twin)]
    tried: list[set] = []

    async def execute_routed(
        *, exclude: set, requirement: RoutingRequirement, **_more: object
    ) -> tuple:
        tried.append(exclude)
        assert requirement.timeout_seconds == 20, "somebody waits for it"
        if wrote in exclude:
            if why.startswith("nobody"):
                raise NoEligibleModelError("no other")
            raise InferenceError(
                InferenceErrorInfo(provider_type="x", code="rate_limited", message="429")
            )
        said = {"answers": [{"n": 1, "yes": False, "why": "no\nsuch thing"}, {"n": 2}]}
        judge_was = SimpleNamespace(provider_type=wrote[0], model_id=wrote[1])
        chosen = SimpleNamespace(selected=judge_was)
        return SimpleNamespace(content=json.dumps(said), structured_output=None), chosen

    judge = object.__new__(TreeWork)
    judge._places, judge._free_again = (lambda: 2), (lambda: None)
    judge.private = PrivateFiles("Write it")
    judge.authors, judge.task = {"a.md": wrote}, SimpleNamespace(id="t" * 36)
    judge.heard = False
    registry = SimpleNamespace(list_models=lambda: known)
    pool = SimpleNamespace(registry=registry, execute_routed=execute_routed)
    judge.step = SimpleNamespace(pool=pool, routing_mode=RoutingMode.FREE_ONLY)
    answer = asyncio.run(judge._second_opinion({}, author_too=author_too))
    known_as = "no such thing (it wrote this itself)"
    said = (answer.answered, answer.no, answer.own) if answer is not None else None
    assert said == (({1}, {1: known_as}, True) if author_too else None)
    ways = [{wrote, twin}, {wrote}, set()]
    assert tried == (ways if author_too else ways[:2]), "others first, the author at last"
    assert judge.heard is author_too


@pytest.mark.parametrize("does", ["hangs", "talks"])
def test_a_judge_that_is_no_help(does: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """All ways together get one limit of time, and "Sorry" is not an answer."""
    import time

    from app.inference.router import RoutingMode
    from app.inference.worker_pool import NoEligibleModelError
    from app.services.tree_work import TreeWork

    monkeypatch.setattr("app.services.tree_work.GATE_SECONDS", 0.4)
    wrote, twin = ("a", "x/m"), ("b", "y/m")

    async def execute_routed(**_more: object) -> tuple:
        if does == "talks":
            return SimpleNamespace(content="Sorry, I cannot.", structured_output=None), None
        await asyncio.sleep(0.3)
        raise NoEligibleModelError("slow, and then nothing")

    judge = object.__new__(TreeWork)
    judge._places, judge._free_again = (lambda: 2), (lambda: None)
    judge.private = PrivateFiles("Write it")
    judge.authors, judge.heard = {"a.md": wrote}, False
    judge.task = SimpleNamespace(id="t" * 36)
    known = [SimpleNamespace(provider_type=a, model_id=b) for a, b in (wrote, twin)]
    pool = SimpleNamespace(
        registry=SimpleNamespace(list_models=lambda: known), execute_routed=execute_routed
    )
    judge.step = SimpleNamespace(pool=pool, routing_mode=RoutingMode.FREE_ONLY)
    started = time.monotonic()
    answer = asyncio.run(judge._second_opinion({}, author_too=True))
    assert time.monotonic() - started < 0.7 and judge.heard is False
    assert answer is None if does == "hangs" else answer.answered == set() and answer.no == {}


@pytest.mark.parametrize(
    ("wish", "rules"),
    [
        ("a script for a 30 second video as scripts/launch.md with directions",
         {"max_spoken_seconds": 30, "min_spoken_seconds": 24}),
        ("a script of at most 30 seconds in scripts/launch.md", {"max_spoken_seconds": 30}),
        ("a script of at least 30 seconds in scripts/launch.md", {"min_spoken_seconds": 30}),
        ("a script of 30 seconds or more as scripts/launch.md", {"min_spoken_seconds": 30}),
        ("a script over 45 seconds as scripts/launch.md", {"min_spoken_seconds": 45}),
        ("a script of no more than 30 seconds in scripts/launch.md", {"max_spoken_seconds": 30}),
        ("a script not longer than 30 seconds as scripts/launch.md", {"max_spoken_seconds": 30}),
        ("a script no shorter than 30 seconds as scripts/launch.md", {"min_spoken_seconds": 30}),
        ("a script that must not be longer than 30 seconds as scripts/launch.md",
         {"max_spoken_seconds": 30}),
        ("a script, never more than 30 seconds in scripts/launch.md, and a script", {}),
        ("a script never over 30 seconds as scripts/launch.md", {"max_spoken_seconds": 30}),
        ("ein script, mindestens 40 sec in scripts/launch.md", {}),
        ("a 2 minute speech as scripts/launch.md", {"max_spoken_seconds": 120,
                                                    "min_spoken_seconds": 96}),
        ("a 30 second video, and scripts/launch.md", {}),
        ("a 30 second video as other.md", {}),
        ("scripts/launch.md about the 30 seconds that count", {}),
        ("a summary of my 30 minute talk as scripts/launch.md", {}),
        ("notes on the 45 minute interview in scripts/launch.md", {}),
        ("the agenda for a 60 minute meeting as scripts/launch.md", {}),
        ("a post, a voice-over of 45 seconds in scripts/launch.md", {"max_spoken_seconds": 45,
                                                                     "min_spoken_seconds": 36}),
    ],
)  # fmt: skip
def test_a_speaking_time_that_the_plan_forgot_is_measured(
    wish: str, rules: dict, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In two of twelve real runs a script for 30 seconds had 18, and nobody noticed."""
    from app.orchestration import tree as trees

    ready = tree([part("Script", "scripts/launch.md")])["say"]
    monkeypatch.setattr(trees, "plan_before", lambda *_a: ready)
    task = SimpleNamespace(id="x", description=f"Make it.\nObjective: Prepare {wish}.")
    found = trees.tree_of(production_db, task).outcome.conditions
    assert {item.rule: item.value for item in found} == rules
    named = tree(
        [part("Script", "scripts/launch.md")],
        checks=[{"file": "scripts/launch.md", "rule": "max_spoken_seconds", "value": 40}],
    )["say"]
    monkeypatch.setattr(trees, "plan_before", lambda *_a: named)
    found = trees.tree_of(production_db, task).outcome.conditions
    assert [item.value for item in found] == [40], "the plan knows it better"


@pytest.mark.parametrize(
    ("wish", "rules"),
    [
        ("Write a 30 second script", {"max_spoken_seconds": 30}),
        ("Write a 30 second or longer script", {"min_spoken_seconds": 30}),
        ("Write a 30 second minimum script", {"min_spoken_seconds": 30}),
    ],
)
def test_or_longer_is_a_minimum(wish: str, rules: dict) -> None:
    from app.orchestration.outcome import plain_limits

    found = plain_limits(wish, "scripts/a.md")
    assert {item.rule: item.value for item in found} == rules
    assert all("30 second" in item.because for item in found)


@pytest.mark.parametrize(
    ("code", "message", "rest", "kind"),
    [
        ("insufficient_memory", "Not loading gemma3:1b", 120.0, "memory"),
        ("rate_limited", "you have used up your daily free allocation", 3600.0, "today"),
        ("rate_limited", "Limit 200000 tokens per day (TPD)", 3600.0, "today"),
        ("rate_limited", "GenerateRequestsPerDayPerProject", 3600.0, "today"),
        ("rate_limited", "Limit 8000 tokens per minute (TPM)", None, "429"),
    ],
)
def test_a_model_rests_as_long_as_its_reason_lasts(
    code: str, message: str, rest: float | None, kind: str, production_db: Session
) -> None:
    from app.inference.schemas.response import InferenceErrorInfo

    info = InferenceErrorInfo(
        provider_type="groq", code=code, message=message, rate_limited=code == "rate_limited"
    )
    named = info.model_copy(update={"retry_after_seconds": 640.0})
    if code == "rate_limited":
        [facts] = _rests_after(production_db, named, seconds=60.0)
        assert facts["retry_after_seconds"] == 640.0, "the provider knows it best"
    [facts] = _rests_after(production_db, info, seconds=60.0)
    assert facts["retry_after_seconds"] == rest and facts["limit_type"] == kind
    limiter = RateLimiter(production_db)
    # One is used up for today, the other for this minute.
    for model, pause, kind in (("large", 3600, "today"), ("small", 5, "429")):
        limiter.record_rate_limit(
            provider_type="gemini", model_id=model, retry_after_seconds=pause, limit_type=kind
        )
    wait = limiter._recorded("gemini", "small") - datetime.now(UTC)
    assert wait.total_seconds() < 6, "the small one does not rest for an hour as well"
    limiter.record_rate_limit(
        provider_type="gemini", model_id="third", retry_after_seconds=3600, limit_type="today"
    )
    wait = limiter._recorded("gemini", "fourth") - datetime.now(UTC)
    assert wait.total_seconds() > 3000, "two used up for today: it is the account"


# -- nothing twice in the message ------------------------------------------------------------------


def test_a_lead_gets_each_fact_once_and_long_tables_in_short(
    texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Half of a review message was a table that only the program has to read."""
    rows = "".join(f"2026-01-{day % 28 + 1:02},Product number {day},{day}\n" for day in range(200))
    (texts / "sales.csv").write_text(f"date,product,amount\n{rows}")
    git(texts, "add", "-A")
    git(texts, "commit", "-qm", "sales")
    writers.texts = {"make.py": [MAKE]}
    program = {"argv": ["python3", "make.py"], "needs": ["sales.csv"], "creates": ["out/total.txt"]}
    ready = tree([part("Script", "make.py")], programs=[program])
    lead = ReadingLead(ready["say"], "It is right.\n\nEDITS:\n" + json.dumps({"edits": []}))
    lead_with(monkeypatch, texts, production_db, lead, "Compute the total of sales.csv by brand.md")
    review = lead.prompts[1]
    assert "Product number 3," in review and "Product number 150" not in review
    assert "192 more rows are left out here" in review
    assert review.count("The tool is free and works offline.") == 1


def test_a_row_that_is_different_is_always_shown() -> None:
    rows = [f"2026-01-{n % 28 + 1:02},Lamp {n},{n}.50" for n in range(200)]
    whole = "date,product,amount\n" + "\n".join(rows)
    assert _table_in_short("s.csv", whole).endswith("[192 more rows are left out here]")
    rows[150], rows[160], rows[170] = "TOTAL,,refund -50;n/a", "2026-01-03,Lamp,-5.00", "x"
    short = _table_in_short("s.csv", "date,product,amount\n" + "\n".join(rows))
    for row in ("TOTAL,,refund -50;n/a", "2026-01-03,Lamp,-5.00", "row 172: x"):
        assert row in short
    assert "189 more rows" in short and "Lamp 151" not in short
    mixed = "\n".join(f"{'a,' * (n % 30)}{n}, some more text to be long enough" for n in range(200))
    assert _table_in_short("s.csv", mixed) is None, "a few rows could not show what it is like"
    assert _table_in_short("s.csv", "a,b\n1,2\n") is None


def test_a_table_that_may_be_changed_is_shown_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "date,amount\n" + "\n".join(f"2026-01-01,{n}" for n in range(400))
    programs = [SimpleNamespace(needs=["data/s.csv"])]
    monkeypatch.setattr(
        "app.services.coding_run_service.tree_of",
        lambda *_a: SimpleNamespace(outcome=SimpleNamespace(programs=programs)),
    )
    service = object.__new__(CodingRunService)
    service.db = None
    for paths, whole in (
        (["make.py"], False), (["data/s.csv"], True), (["data/**"], True), (["data/"], True),
    ):  # fmt: skip
        service._seen_whole = {"data/s.csv": text}
        shown = service._tables_cut(None, f"--- data/s.csv ---\n{text}", paths)
        assert (text in shown) is whole
        assert ("data/s.csv" in service._seen_whole) is whole, "half a table is not seen whole"


def test_a_comparison_says_what_it_rests_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from app import cli
    from app.observability.performance import Comparison

    task = SimpleNamespace(parent_task_id=None)
    monkeypatch.setattr(cli, "db", lambda: SimpleNamespace(get=lambda *_a: task))
    monkeypatch.setattr(cli, "_find", lambda *_a: task)

    def said(saved: int, quota: int | None) -> str:
        known = Tokens(turns=1, tokens=1000, quota=2000, quota_turns=1)
        found = Comparison(
            baseline=known, shared=known, source="OBSERVED", saved=saved, saved_quota=quota
        )
        monkeypatch.setattr(cli, "compare", lambda *_a: found)
        return " ".join(CliRunner().invoke(cli.app, ["usage", "compare", "a", "b"]).output.split())

    less = said(350, 420)
    assert "Saved, as the quota counts: 420 (21%), ESTIMATED" in less
    assert "Saved in raw tokens: 350 (35%), OBSERVED" in less
    assert "Cost more, as the quota counts: 520 (26%)" in said(130, -520)
    assert "Saved: 350 tokens (35%), OBSERVED" in said(350, None)


def test_a_key_over_several_lines_never_goes_out_in_pieces(tmp_path: Path) -> None:
    """The text was taken apart first, and no piece of the key looked like one (F-335)."""
    from app.orchestration.tree import Tree

    judge, sent = _judge(tmp_path, [None, None])
    body = ["MIIEvQIBADANBgkqhkiG9w0BAQEFAASC1", "BKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj9"]
    block = "\n".join(["-----BEGIN PRIVATE KEY-----", *body, "-----END PRIVATE KEY-----"])
    judge.step.db = None
    text = {"setup.md": f"Room for 210 guests.\n{block}\nIt is free."}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.services.tree_work.asked_before", lambda *_a: "")
        patch.setattr("app.services.tree_work.notes_about_photos", lambda *_a: {})
        patch.setattr("app.services.tree_work.about_photos", lambda *_a: "")
        asyncio.run(judge._judged(Tree(), text))
    seen = json.dumps(sent)
    assert "It is free." in seen and not any(line in seen for line in body)
