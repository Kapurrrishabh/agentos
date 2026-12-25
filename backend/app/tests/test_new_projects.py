# ruff: noqa: F811 - fixtures of other test files are used by name
"""A new program from a description: found by its own tests, repaired below, and cheap above."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.database.models import (
    Agent,
    IntegrationProposal,
    Project,
    Provider,
    ProviderTurn,
    ProviderUsage,
    RateLimitEvent,
)
from app.database.models import Session as SessionRow
from app.orchestration.subject import is_code_work
from app.routing.quota import ASKED, cost_of_a_turn, turns_a_day, turns_between
from app.security.sandbox import has_sandbox
from app.services.outcomes import _asks_for_nothing_there, can_be_installed, lets_tests_find_src
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_better_and_cheaper import GOOD, _with_checks
from app.tests.test_free_team import FIXED, build, job, plan, team  # noqa: F401
from app.tests.test_k_tree import (  # noqa: F401
    ReadingLead,
    Writers,
    dictates,
    edits,
    lead_with,
    part,
    texts,
    tree,
    with_a_person,
    writers,
)
from app.tests.test_orchestration import groq, keychain  # noqa: F401
from app.tests.test_workflow_end_to_end import Terminal, agents, git, repo  # noqa: F401
from app.workforce.orchestrator import _select_workflow_id

KITES = (
    "Make the announcement of our Kite Day from facts.md: index.html (one page that looks good on "
    "a phone, needs no external files and shows the date), post.md (at most 80 words) and "
    "helpers.csv with the columns time,what: set-up begins, workshop ends."
)


@pytest.fixture
def empty(tmp_path: Path) -> Path:
    root = tmp_path / "new"
    root.mkdir()
    (root / "facts.md").write_text("# Kite Day\n", encoding="utf-8")
    for words in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "start"]):
        git(root, *words)
    return root


# -- which way it goes ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("wish", "is_code"),
    [
        (KITES, False),
        ("Create index.html and about.md for our club, with the facts from facts.md", False),
        ("Build a REST API in app.py and describe it in api.md", True),
        ("Build an app with a database; the page is index.html, the notes go to notes.md", True),
        ("Add a button to index.html that calls the login endpoint, and note it in log.md", True),
    ],
)
def test_a_page_beside_texts_is_no_program(wish: str, is_code: bool, empty: Path) -> None:
    """Three short files were planned as a feature, with tests and a security review."""
    assert is_code_work(wish, empty) is is_code


def test_a_page_in_a_project_of_code_is_code(empty: Path) -> None:
    for name in ("a.py", "b.py", "c.py"):
        (empty / name).write_text("x = 1\n", encoding="utf-8")
    git(empty, "add", "-A")
    assert is_code_work(KITES, empty)


def test_a_new_program_needs_no_map_of_code_that_is_not_there(empty: Path) -> None:
    wish = "Build quizdeck, a flashcard trainer for the command line, with tests and a README."
    assert _select_workflow_id(wish, empty) == "general_task"
    (empty / "deck.py").write_text("x = 1\n", encoding="utf-8")
    git(empty, "add", "-A")
    assert _select_workflow_id(wish, empty) == "feature_development"
    assert _select_workflow_id("Fix the crash in deck.py", empty) == "bug_investigation_repair"
    safe = "Build a login with passwords for our members"
    assert _select_workflow_id(safe, empty) == "security_remediation", "as strict as before"


# -- a package in src/ ----------------------------------------------------------------------

PROJECT = '[project]\nname = "deck"\nversion = "0.1.0"\n'


def _new_package(root: Path, project: str = PROJECT) -> None:
    (root / "src/deck").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src/deck/__init__.py").write_text("", encoding="utf-8")
    (root / "src/deck/app.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    test = "from deck.app import f\n\n\ndef test_f():\n    assert f() == 1\n"
    (root / "tests/test_app.py").write_text(test, encoding="utf-8")
    (root / "pyproject.toml").write_text(project, encoding="utf-8")


@pytest.mark.parametrize(
    "project",
    [
        PROJECT,
        PROJECT + '\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        PROJECT + '\n[tool.pytest.ini_options]  # ours\ntestpaths = ["tests"]\n\n[tool.x]\ny = 1\n',
    ],
)
def test_the_line_that_new_projects_forget_is_added(empty: Path, project: str) -> None:
    import tomllib

    _new_package(empty, project)
    found = lets_tests_find_src(empty, "HEAD")
    assert found is not None and found[0] == project
    settings, before = tomllib.loads(found[1]), tomllib.loads(project)
    assert settings["tool"]["pytest"]["ini_options"].pop("pythonpath") == ["src"]
    if "tool" not in before:
        settings.pop("tool")
    assert settings == before, "and nothing else"


@pytest.mark.parametrize("why", ["set", "conftest", "ini", "old package", "no use", "broken"])
def test_it_is_left_alone_if_it_is_not_that_simple(empty: Path, why: str) -> None:
    _new_package(empty)
    if why == "set":
        (empty / "pyproject.toml").write_text(
            PROJECT + '\n[tool.pytest.ini_options]\npythonpath = ["lib"]\n', encoding="utf-8"
        )
    elif why == "conftest":
        (empty / "conftest.py").write_text("import sys\nsys.path.insert(0, 'src')\n", "utf-8")
    elif why == "ini":
        (empty / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    elif why == "no use":
        (empty / "tests/test_app.py").write_text("def test_f():\n    pass\n", encoding="utf-8")
    elif why == "broken":
        (empty / "pyproject.toml").write_text("[project\n", encoding="utf-8")
    since = "HEAD"
    if why == "old package":
        git(empty, "add", "-A")
        git(empty, "commit", "-q", "-m", "there before")
        (empty / "tests/test_app.py").write_text("from deck.app import f\n", encoding="utf-8")
    assert lets_tests_find_src(empty, since) is None


def test_a_package_of_the_change_that_no_test_finds_is_a_fault_of_the_change(empty: Path) -> None:
    """It was taken for a limit of the closed copy, and the senior heard "this says nothing"."""
    _new_package(empty)
    said = "E   ModuleNotFoundError: No module named 'deck'"
    assert _asks_for_nothing_there(said, empty, "HEAD") is True
    git(empty, "add", "-A")
    git(empty, "commit", "-q", "-m", "there before")
    (empty / "tests/test_app.py").write_text("from deck.app import f\nX = 1\n", encoding="utf-8")
    assert _asks_for_nothing_there(said, empty, "HEAD") is False, "installed for the person only"


# -- what a turn really costs ---------------------------------------------------------------


@pytest.fixture
def account(production_db: Session):  # type: ignore[no-untyped-def]
    db, now = production_db, datetime.now(UTC)
    project = Project(name="p", root_path="/nowhere/p", default_branch="main")
    worker = Agent(logical_role="tester", display_name="Tester")
    db.add_all([project, worker])
    db.flush()

    def one(name: str, shares: list[float], turns: list[float], days: float = 5.0) -> None:
        """``shares`` were told every hour, and ``turns`` began so many hours ago."""
        provider = Provider(provider_type=name, display_name=name, enabled=True)
        db.add(provider)
        db.flush()
        ends = (now + timedelta(days=days)).isoformat()
        for number, share in enumerate(shares):
            at = now - timedelta(hours=len(shares) - 1 - number)
            value = json.dumps({"share": share, "renewed": ends})
            db.add(ProviderUsage(provider_id=provider.id, usage_source=ASKED, usage_value=value,
                                 quota_confidence="REPORTED", quota_status="KNOWN",
                                 observed_at=at))  # fmt: skip
        session = SessionRow(agent_id=worker.id, provider_id=provider.id, project_id=project.id,
                             status="completed")  # fmt: skip
        db.add(session)
        db.flush()
        for hours in turns:
            db.add(ProviderTurn(session_id=session.id, status="completed",
                                started_at=now - timedelta(hours=hours)))  # fmt: skip
        db.commit()

    return one


def test_a_turn_is_measured_by_what_it_took_from_the_quota(account, production_db: Session) -> None:
    """Three turns of one agent took 12%, eight turns of another one took 1%."""
    account("antigravity", [0.72, 0.60], [0.9, 0.6, 0.3])
    account("codex", [0.83, 0.82], [0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2], days=28)
    assert cost_of_a_turn(production_db, "antigravity") == pytest.approx(0.04)
    assert cost_of_a_turn(production_db, "codex") == pytest.approx(0.00125)
    slow, fast = (turns_a_day(production_db, name) for name in ("antigravity", "codex"))
    assert slow is not None and fast is not None and fast > 5 * slow
    assert turns_between(production_db, "codex", datetime.now(UTC) - timedelta(minutes=20)) == 2


@pytest.mark.parametrize(
    ("shares", "turns", "known"),
    [
        ([0.7], [0.5], False),  # One answer says nothing.
        ([0.7, 0.6], [0.5, 0.4], False),  # Two turns say more about one task.
        ([0.2, 1.0], [0.5, 0.4, 0.3], False),  # It was renewed in between.
        ([0.7, 0.7], [0.5, 0.4, 0.3], True),  # Told in whole percent, so it is not nothing.
    ],
)
def test_nothing_is_made_up_about_a_quota(
    account, production_db: Session, shares: list[float], turns: list[float], known: bool
) -> None:
    from app.routing.quota import LEAST_COST, STARTS_WITH

    account("codex", shares, turns)
    account("copilot", shares, turns)
    cost = cost_of_a_turn(production_db, "codex")
    assert cost == (LEAST_COST if known else STARTS_WITH["codex"])
    assert (cost_of_a_turn(production_db, "copilot") is not None) is known, "never measured"


def test_the_next_step_goes_to_whom_it_costs_least(account, production_db: Session) -> None:
    from app.database.models import Task
    from app.routing.coding_agent_router import CodingAgentRouter

    account("antigravity", [0.72, 0.60], [0.9, 0.6, 0.3])
    account("codex", [0.83, 0.82], [0.9, 0.8, 0.7, 0.6, 0.5, 0.4], days=28)
    project = production_db.query(Project).first()
    assert project is not None
    task = Task(project_id=project.id, name="[x:impl] Build", description="d", status="READY",
                role_required="backend_developer")  # fmt: skip
    production_db.add(task)
    production_db.commit()
    route = CodingAgentRouter(production_db).route
    chosen = route(task)
    assert chosen.selected is not None and chosen.selected.provider_type == "codex"
    # Whoever made a change corrects it. Anybody else would read everything again.
    again = route(task, made_by="antigravity")
    assert again.selected is not None and again.selected.provider_type == "antigravity"
    # A third one that nobody has measured: then the number of turns has to do, as before.
    account("copilot", [], [])
    fresh = route(task)
    assert fresh.selected is not None and fresh.selected.provider_type == "copilot"


# -- who is asked -----------------------------------------------------------------------------


def test_who_refuses_at_once_does_not_use_up_a_try(production_db: Session) -> None:
    """Groq was at its limit, Cloudflare had nothing left, the Mac no memory. Gemini was free."""
    import asyncio

    from app.inference.base import InferenceError
    from app.inference.schemas.request import ChatMessage, RoutingRequirement
    from app.inference.schemas.response import InferenceErrorInfo
    from app.inference.worker_pool import InferenceWorkerPool

    line = [("groq", "g"), ("cloudflare", "c1"), ("cloudflare", "c2"), ("ollama", "o"),
            ("gemini", "f")]  # fmt: skip
    trouble = {
        "groq": ("rate_limited", "tokens per minute (TPM): Limit 8000"),
        "cloudflare": ("rate_limited", "you have used up your daily free allocation of neurons"),
        "ollama": ("insufficient_memory", "Not loading o: 2600 MB available, 3072 MB needed."),
    }
    pool, asked, rests = object.__new__(InferenceWorkerPool), [], []
    can = SimpleNamespace(tool_calling=None, structured_output=None)
    models = [
        SimpleNamespace(provider_type=p, model_id=m, capabilities=can, max_output=None)
        for p, m in line
    ]

    def route(_need, _models, _request, tried):  # type: ignore[no-untyped-def]
        left = next((pair for pair in line if pair not in tried), None)
        chosen = SimpleNamespace(provider_type=left[0], model_id=left[1]) if left else None
        return SimpleNamespace(selected=chosen, decision_id="d", reason="none",
                               mode=SimpleNamespace(value="x"))  # fmt: skip

    async def execute(*, adapter, request, **_more):  # type: ignore[no-untyped-def]
        asked.append((adapter, request.model_id))
        if adapter in trouble:
            code, message = trouble[adapter]
            raise InferenceError(InferenceErrorInfo(
                provider_type=adapter, code=code, message=message,
                rate_limited=code == "rate_limited"))  # fmt: skip
        return SimpleNamespace(usage=SimpleNamespace(total_tokens=1), duration_seconds=1.0)

    pool.db, pool.tokens_per_byte = production_db, 0.4
    pool.adapters = {name: name for name, _ in line}
    pool.registry = SimpleNamespace(list_models=lambda **_k: models)
    pool._route, pool._execute_single = route, execute
    pool.rate_limiter = SimpleNamespace(record_rate_limit=lambda **facts: rests.append(facts))
    pool.note_outcome = lambda *_a, **_k: None
    need = RoutingRequirement(task_type="general_reasoning")
    ask = [ChatMessage(role="user", content="x")]
    _reply, plan = asyncio.run(
        pool.execute_routed(requirement=need, messages=ask, models=models, max_fallbacks=3)
    )
    assert plan.selected.provider_type == "gemini"
    assert asked == [("groq", "g"), ("cloudflare", "c1"), ("ollama", "o"), ("gemini", "f")]
    resting = {(facts["provider_type"], facts["model_id"]) for facts in rests}
    assert {("cloudflare", "c1"), ("cloudflare", "c2")} <= resting, "one allocation for both"

    line.pop()  # Without Gemini: whoever is free again in a minute is named, not the memory.
    with pytest.raises(InferenceError) as failed:
        asyncio.run(pool.execute_routed(requirement=need, messages=ask, models=models))
    assert failed.value.info.provider_type == "groq"


# -- the tests run while the senior is still there -------------------------------------------


@pytest.mark.skipif(not has_sandbox(), reason="needs the sandbox of macOS")
@pytest.mark.parametrize("repairs", [True, False])
def test_a_failed_test_goes_back_to_the_same_senior_in_the_same_session(
    repairs: bool, repo: Path, agents: Path, team, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """It broke what worked. The next turn, of another agent, read everything again for that."""
    _with_checks(repo)
    team(src__calc=FIXED, tests__test_sub=GOOD)
    parts = (job("Subtraction", "src/calc.py"), job("Tests", "tests/test_sub.py"))
    broken = FIXED.replace("return a - b", "return a - c")
    turns = [
        plan(*parts),
        {"say": "I made it clearer.\n\nSECURITY: none", "write": {"src/calc.py": broken}},
        {"say": "c was a slip of mine.\n\nSECURITY: none",
         "write": {"src/calc.py": FIXED if repairs else broken + "\n"}},
        {"say": "I am sure that it is right.\n\nSECURITY: none"},
    ]  # fmt: skip
    log = install_fake_agent(agents, "copilot", turns)
    term = Terminal(production_db, repo)
    asked = with_a_person(term, monkeypatch, [True] * 6)
    build(term)
    prompts = read_log(log, "prompt")
    assert "AgentOS ran the tests of the project on your version, and they fail" in prompts[2]
    assert "'c' is not defined" in prompts[2]
    sessions = production_db.query(SessionRow).filter(SessionRow.task_id.is_not(None)).count()
    assert sessions == 2, "one for the plan and one for all of the rest"
    change = production_db.query(IntegrationProposal).one()
    if repairs:
        assert len(prompts) == 3 and change.status == "READY_FOR_REVIEW"
        # The version of the free models, the broken one, and the check of the change itself. The
        # repaired one is the first one again, and the yes for that still holds.
        assert len(asked) == 3
    else:
        assert len(prompts) == 4 and change.status == "CHECKS_FAILED", "it ends, and says so"


@pytest.mark.skipif(not has_sandbox(), reason="needs the sandbox of macOS")
def test_nobody_is_asked_again_about_a_version_that_was_tested(
    repo: Path, agents: Path, team, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    _with_checks(repo)
    team(src__calc=FIXED, tests__test_sub=GOOD)
    parts = (job("Subtraction", "src/calc.py"), job("Tests", "tests/test_sub.py"))
    log = install_fake_agent(agents, "copilot", [plan(*parts), {"say": "All of it is right."}])
    term = Terminal(production_db, repo)
    asked = with_a_person(term, monkeypatch, [True] * 3)
    build(term)
    assert len(read_log(log, "prompt")) == 2 and len(asked) == 2


# -- one test for each rule -----------------------------------------------------------------

DECK = """Build deck, a flashcard trainer. Include tests and a README.

Commands:
- add --front TEXT
  Prints only the id of the new card.
- import FILE.csv
  Import all rows or none. If any row is invalid, name the line number.

API:
- POST /cards with a front. Returns 201 with the id. A front that is there returns 409.

Rules:
- Front is 1 to 200 characters.
- Do not add dependencies.
- Ids are never used again.

The work is complete when all tests pass. Finish with a short summary."""


def test_the_rules_of_a_request_are_found_one_by_one() -> None:
    from app.orchestration.rule_tests import rules_of

    assert rules_of(DECK) == [
        "add --front TEXT: Prints only the id of the new card.",
        "import FILE.csv: Import all rows or none.",
        "import FILE.csv: If any row is invalid, name the line number.",
        "POST /cards with a front: Returns 201 with the id.",
        "A front that is there returns 409.",
        "Front is 1 to 200 characters.",
        "Ids are never used again.",
    ]
    assert rules_of("Write a post about our shop. It is friendly.") == []
    page = "Rules:\n- Names are unique.\n\nWeb page at /:\n- Show all of the rooms.\n"
    assert rules_of(page) == ["Names are unique.", "Web page at /", "Show all of the rooms."]


def _tree(*parts: tuple[str, list[str]], checks: tuple[str, ...] = ()):  # type: ignore[no-untyped-def]
    from app.orchestration.outcome import Condition, Outcome
    from app.orchestration.parts import Part
    from app.orchestration.tree import Tree

    made = [Part(title=title, files=files, job="Write this part of it.") for title, files in parts]
    made[-1].after = [parts[0][0]]
    there = [Condition(file=name, rule="exists") for name in checks]
    return Tree(parts=made, outcome=Outcome(conditions=there))


def test_each_rule_gets_a_test_by_somebody_who_did_not_write_the_code() -> None:
    """Eight tests stood for twenty-six rules, all passed, and a damaged file ended in a crash."""
    from app.orchestration.outcome import measure
    from app.orchestration.rule_tests import add_rule_tests

    tree = _tree(("Code", ["src/deck/app.py"]), ("Tests", ["tests/test_app.py", "README.md"]),
                 checks=("tests/test_app.py", "README.md"))  # fmt: skip
    add_rule_tests(tree, DECK)
    assert [part.files for part in tree.parts] == [
        ["src/deck/app.py"], ["README.md"], ["tests/test_rules_1.py"],
    ]  # fmt: skip
    asked = tree.parts[-1]
    assert asked.after == ["Code"] and "R7: Ids are never used again." in asked.job
    # What is easily overlooked has a number of its own, so that it is counted.
    assert "b: " in asked.job and "Test here: count the lines of the file" in asked.job
    code = tree.parts[0].job
    assert "Easily overlooked" in code and "count the lines" in code, "before it is written"
    marks = next(c.value for c in tree.outcome.conditions if c.file == asked.files[0])
    assert isinstance(marks, list) and any(str(mark).endswith("b:") for mark in marks)
    assert {item.file for item in tree.outcome.conditions} == {"README.md", asked.files[0]}
    rule, enough = (item for item in tree.outcome.conditions if item.file == asked.files[0])
    text = "\n".join(f"# R{n}: x\ndef test_{n}(): ..." for n in (1, 2, 3, "3b", 4, 6, 7))
    [found] = measure([rule], {asked.files[0]: text}.get)
    assert not found.met and "R5" in found.found and "R1:" not in found.found
    labels = "\n".join(f"# R{n}: a label and no test" for n in [*range(1, 8), "3b", "5b", "6b"])
    [there, counted] = measure([rule, enough], {asked.files[0]: labels}.get)
    assert there.met and not counted.met, "labels alone are no tests"


@pytest.mark.parametrize("why", ["no test", "no code", "named", "few rules"])
def test_other_work_gets_no_tests_of_rules(why: str) -> None:
    from app.orchestration.rule_tests import add_rule_tests

    tree = _tree(("Code", ["notes.md" if why == "no code" else "app.py"]),
                 ("Tests", ["b.md" if why == "no test" else "tests/test_app.py"]))  # fmt: skip
    before = tree.model_copy(deep=True)
    wish = DECK + (" Put the tests into test_app.py." if why == "named" else "")
    add_rule_tests(tree, "Build an app that must start. Add tests." if why == "few rules" else wish)
    assert tree == before


# -- what goes back first -------------------------------------------------------------------


def test_the_code_goes_back_before_the_test_that_found_the_fault(tmp_path: Path) -> None:
    from app.services.coding_run_service import _first_failure, _to_mend

    (tmp_path / "tests").mkdir()
    (tmp_path / "app.py").write_text("x = 1\n" * 5, encoding="utf-8")
    (tmp_path / "util.py").write_text("y = 1\n" * 50, encoding="utf-8")
    (tmp_path / "tests/test_app.py").write_text("from app import x\n", encoding="utf-8")
    names = ["util.py", "app.py", "tests/test_app.py", "README.md"]
    said = "tests/test_app.py:3: AssertionError\nE   assert 1 == 2\nFAILED tests/test_app.py::a"
    assert _to_mend(said, names, tmp_path, []) == ["app.py", "tests/test_app.py"]
    # Nothing has changed with that repair, so now it is the turn of the test.
    tried = [("app.py", _first_failure(said))]
    assert _to_mend(said, names, tmp_path, tried)[0] == "tests/test_app.py"
    other = said.replace("1 == 2", "3 == 4")
    assert _to_mend(other, names, tmp_path, tried)[0] == "app.py", "this is another fault"
    trace = f"util.py:7: in f\n{said}"
    assert _to_mend(trace, names, tmp_path, [])[0] == "util.py", "the traceback names it"
    broken = said + "\nE   fixture 'client' not found"
    assert _to_mend(broken, names, tmp_path, [])[0] == "tests/test_app.py"


# -- which free model writes ----------------------------------------------------------------


def test_what_was_measured_counts_for_more_than_size() -> None:
    """The largest model wrote a program that did not start, and was asked first every time."""
    from app.inference.router import InferenceRouter

    guess = object.__new__(InferenceRouter)._quality_score

    def score(name: str, stats: object = None, size: str | None = None) -> float:
        model = SimpleNamespace(model_id=name, quality_score=None, parameter_size=size,
                                execution_location="hosted")  # fmt: skip
        return guess(model, "medium", stats)  # type: ignore[arg-type]

    assert score("qwen/qwen3.8-27b") > score("gemini-3.5-flash-lite") > score("openai/gpt-oss-120b")
    assert score("some/model-70b") == pytest.approx(88, abs=1), "nobody has measured it"
    # It fails in this project again and again, whatever was measured elsewhere.
    bad = SimpleNamespace(quality_pass_rate=0.1, quality_samples=30, task_samples=0)
    assert score("qwen/qwen3.8-27b", bad) < score("openai/gpt-oss-120b")


def test_the_tests_of_the_rules_are_handed_out_beside_each_other(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict
) -> None:
    """They stood in the plan and in the released files, and nobody was asked to write them."""
    code = "def add(front):\n    return 1\n"
    marks = "".join(f"# R{n}: rule\ndef test_{n}():\n    pass\n\n\n" for n in range(1, 8))
    writers.texts = {
        "src/deck/app.py": [code],
        "README.md": ["# Deck\n\nRun it.\n"],
        "tests/test_rules_1.py": [marks],
    }
    plan_ = tree([part("Code", "src/deck/app.py"), part("Tests", "tests/test_app.py", "README.md")])
    log = install_fake_agent(agents, "copilot", [plan_, {"say": "It is right.\n\nSECURITY: none"}])
    term = Terminal(production_db, texts)
    term.type("/permission AUTO_EDIT")
    term.shell.run_objective(DECK, agent="copilot", workflow_id="general_task")
    asked = [job for job in writers.jobs if "Write only: tests/test_rules_1.py" in job]
    assert asked and "R7: Ids are never used again." in asked[0]
    assert not any("tests/test_app.py" in job.split("Others write")[0] for job in writers.jobs)
    assert "tests/test_rules_1.py" in read_log(log, "prompt")[1], "and the senior sees them"


@pytest.mark.parametrize(
    ("missing", "lacks"),
    [
        ([], False),
        ([".gitignore"], False),
        (["Docs (failed: no usable answer)"], False),
        (["Code (failed: no usable answer)"], True),
        (["src/deck/app.py"], True),
    ],
)
def test_a_program_without_its_readme_is_tested_all_the_same(
    missing: list[str], lacks: bool, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A line for .gitignore was not released. So no test ran, and a senior read broken code."""
    from app.services.coding_run_service import CodingRunService

    plan_ = _tree(("Code", ["src/deck/app.py"]), ("Docs", ["README.md"]))
    monkeypatch.setattr("app.services.coding_run_service.tree_of", lambda *_a: plan_)
    service = SimpleNamespace(db=production_db, _not_done=missing)
    assert CodingRunService._lacks_code(service, None) is lacks  # type: ignore[arg-type]


# -- what a repair is told, and what of it is used -------------------------------------------

PYTEST = """F.F                                                       [100%]
=================================== FAILURES ===================================
____________________________ test_limits[too long] _____________________________

    def test_limits(name):
        # a comment
>       assert add(name) == 2
E       assert 0 == 2
E        +  where 0 = add('xxx')

tests/test_rules_1.py:9: AssertionError
__________________________________ test_file ___________________________________

>       load(path)

tests/test_rules_2.py:30:
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _
>       return json.loads(text)
E       json.decoder.JSONDecodeError: Expecting value

src/deck/store.py:12: JSONDecodeError
=========================== short test summary info ============================
FAILED tests/test_rules_1.py::test_limits[too long] - assert 0 == 2
FAILED tests/test_rules_2.py::test_file - json.decoder.JSONDecodeError
2 failed, 1 passed in 0.05s"""


def test_every_failure_is_told_and_not_only_the_last_one() -> None:
    from app.services.outcomes import MAX_FAILURES, MAX_SAID, failures_in_short

    said = failures_in_short(PYTEST)
    assert "test_limits[too long] (tests/test_rules_1.py:9)" in said
    assert "assert add(name) == 2" in said and "where 0 = add('xxx')" in said
    assert "tests/test_rules_2.py:30 > src/deck/store.py:12" in said
    assert "JSONDecodeError: Expecting value" in said and said.endswith("in 0.05s")
    assert "a comment" not in said and len(said) < len(PYTEST) / 2
    many = PYTEST.replace("test_file", "test_file_" + "x" * 700)
    head, rest = many.split("=\n", 1)[0], many.split("=\n", 1)[1]
    long = failures_in_short(head + "=\n" + rest.split("====")[0] * 30 + "\n60 failed")
    assert len(long) < MAX_FAILURES + 200 and " more" in long and "60 failed" in long
    other = "x" * 9000 + " FAIL: test_a"
    assert failures_in_short(other) == other[-MAX_SAID:], "another tool: the end, as before"


@pytest.mark.usefixtures("dictates")
def test_edits_that_fit_stay_and_only_the_others_are_asked_for_again(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """One line copied wrong refused twelve edits. The next senior began anew."""
    writers.texts = {"a.md": ["One is here.\n"], "b.md": ["Two is here.\n"]}
    first = edits(("a.md", "One is", "Number one is"), ("b.md", "Too is", "Number two is"))
    second = edits(("b.md", "Two is", "Number two is"))
    lead = ReadingLead(tree([part("A", "a.md"), part("B", "b.md")])["say"], first, second)
    lead_with(monkeypatch, texts, production_db, lead, "Write a.md and b.md for the launch")
    again = lead.prompts[-1]
    assert "What you gave for a.md is in the files" in again and "of b.md only" in again
    assert "--- b.md ---" in again and "--- a.md ---" not in again
    diff = production_db.query(IntegrationProposal).one().diff_text
    assert "+Number one is here." in diff and "+Number two is here." in diff


def test_the_weakest_model_writes_no_code() -> None:
    from app.inference.router import WRITES_CODE, _measured, _too_weak_for

    tiny, usual = (
        SimpleNamespace(model_id=f"gemma3:{size}", parameter_size=size) for size in ("1b", "12B")
    )
    assert _too_weak_for("test_generation", tiny), "one billion wrote tests for a server"  # type: ignore[arg-type]
    assert not _too_weak_for("test_generation", tiny, False), "nobody else is there"  # type: ignore[arg-type]
    assert not _too_weak_for("making", tiny)  # type: ignore[arg-type]
    assert not _too_weak_for("code_generation", usual)  # type: ignore[arg-type]

    small, large = _measured("openai/gpt-oss-20b"), _measured("openai/gpt-oss-120b")
    assert small is not None and large is not None
    assert small < WRITES_CODE["test_generation"] <= large < WRITES_CODE["code_generation"]
    assert "making" not in WRITES_CODE, "texts are for all of them"


def test_a_model_that_says_at_once_that_it_is_busy_is_asked_again_soon(
    production_db: Session,
) -> None:
    """It answered in one of two tries, and was left out for a whole hour."""
    from app.inference.rate_limiter import LONGEST_PAUSE, QUICK_PAUSE, RateLimiter

    limiter = RateLimiter(production_db)

    def pause(model: str, code: int | None) -> float:
        until = limiter.record_rate_limit(
            provider_type="gemini", model_id=model, limit_type="overloaded", response_code=code,
            retry_after_seconds=30.0,
        )  # fmt: skip
        left = (until - datetime.now(UTC)).total_seconds()
        # As if all of that was a day's work ago: the next one is a new try.
        for row in production_db.query(RateLimitEvent).filter_by(model_id=model):
            row.observed_at = row.observed_at - timedelta(hours=1, minutes=5)
        production_db.commit()
        return left

    quick = [pause("lite", 503) for _ in range(5)]
    hangs = [pause("slow", None) for _ in range(5)]
    assert max(quick) <= QUICK_PAUSE and max(hangs) > LONGEST_PAUSE - 5, (quick, hangs)


# -- findings of the two reviews of 25 December ----------------------------------------------


def test_an_answer_of_whole_files_is_understood(tmp_path: Path) -> None:
    """In JSON, the same model made a slip in every second program."""
    from app.delegation.patch import files_reply

    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    page = "# Hi\n```bash\nrun\n```"
    four = f"FILE: a.py\n````python\nx = 2\n````\n\nFILE: `README.md`\n````\n{page}\n````\n"
    made = files_reply(four, tmp_path, ["a.py", "README.md"])
    assert made is not None and made["edits"] == [
        {"path": "a.py", "old_text": "x = 1\n", "new_text": "x = 2\n"},
        {"path": "README.md", "old_text": "", "new_text": f"{page}\n"},
    ]
    one = files_reply("Here it is:\n```python\ny = 1\n```\nDone.", tmp_path, ["b.py"])
    assert one is not None and one["edits"][0]["new_text"] == "y = 1\n"
    for other in ('{"edits": []}', 'Here is the patch:\n```json\n{"edits": []}\n```',
                  "FILE: b.py\n````\ncut off"):  # fmt: skip
        assert files_reply(other, tmp_path, ["b.py"]) is None
    # What stands in a block belongs to the file, and what is said after it does not.
    inside = files_reply("```python\n# File: src/b.py\ny = 1\n```\nRun:\n```\nb\n```",
                         tmp_path, ["b.py"])  # fmt: skip
    assert inside is not None and inside["edits"][0]["new_text"] == "# File: src/b.py\ny = 1\n"
    marked = files_reply(
        "Sure.\nFILE: b.py\n`` x\n# FILE: c.py\nz = 1\nEND FILE\nThat is all.", tmp_path, ["b.py"]
    )
    assert marked is not None and marked["edits"][0]["path"] == "b.py", "whatever stands around it"
    assert "# FILE: c.py\nz = 1\n" in marked["edits"][0]["new_text"]
    # One end for all of them, or none for the last.
    three = [f"FILE: {n}\n```\n{n} text\n```\n" for n in ("a.html", "b.css", "c.js")]
    ends = "END FILE\n"
    for answer in ("".join(three) + ends, ends.join(three), three[0] + three[1] + ends + three[2]):
        got = files_reply(answer, tmp_path, ["a.html", "b.css", "c.js"])
        assert got is not None
        assert {e["path"]: e["new_text"] for e in got["edits"]} == {
            n: f"{n} text\n" for n in ("a.html", "b.css", "c.js")
        }, answer
    lost = "FILE: R.md\n```\n# Hi\n```\nrun\n```\nBye\n```\n"
    assert files_reply(lost, tmp_path, ["R.md"]) is None, "half a guide is none"
    readme = files_reply("FILE: R.md\n```\n# Hi\n```bash\nrun\n```\nBye\n```", tmp_path, ["R.md"])
    assert readme is not None
    assert readme["edits"][0]["new_text"] == "# Hi\n```bash\nrun\n```\nBye\n"
    (tmp_path / "out").symlink_to("/etc/hosts")
    linked = files_reply("```\nx\n```", tmp_path, ["out"])
    assert linked is not None and linked["edits"][0]["old_text"] == "", "nothing from outside"


@pytest.mark.usefixtures("dictates")
def test_a_correction_that_never_came_is_not_counted_as_done(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Two of three did not fit. Only one came again, and the change counted as reviewed."""
    writers.texts = {f"{n}.md": [f"{n} is here.\n"] for n in "abc"}
    plan_ = tree([part(n.upper(), f"{n}.md") for n in "abc"])["say"]
    first = edits(("a.md", "a is", "A is"), ("b.md", "no", "B is"), ("c.md", "no", "C is"))
    second, third = edits(("b.md", "b is", "B is")), edits(("c.md", "c is", "C is"))
    lead = ReadingLead(plan_, first, second, third)
    lead_with(monkeypatch, texts, production_db, lead, "Write a.md, b.md and c.md for the launch")
    assert "Nothing came for c.md" in lead.prompts[-1] and "of c.md only" in lead.prompts[-1]
    diff = production_db.query(IntegrationProposal).one().diff_text
    assert all(f"+{n} is here." in diff for n in "ABC")


def test_the_senior_is_told_the_rules_whose_tests_are_missing(production_db: Session) -> None:
    from app.orchestration.rule_tests import add_rule_tests
    from app.services.coding_run_service import CodingRunService

    plan_ = _tree(("Code", ["src/deck/app.py"]), ("Tests", ["tests/test_app.py"]))
    add_rule_tests(plan_, DECK)
    task = SimpleNamespace(role_required="maker")
    where = "app.services.coding_run_service"

    def said(proposed: object) -> str:
        service = SimpleNamespace(db=production_db, _proposed=proposed)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(f"{where}.tree_of", lambda *_a: plan_)
            patch.setattr(f"{where}.requested_correction", lambda *_a: None)
            return CodingRunService._rules_without_tests(service, task)  # type: ignore[arg-type]

    nobody = said(None)  # All free accounts were used up, so there is no change at all.
    assert "tests/test_rules_1.py:" in nobody and "R7: Ids are never used again." in nobody
    assert said(("model", ["src/deck/app.py"], "")) == nobody
    assert said(("model", ["src/deck/app.py", "tests/test_rules_1.py"], "")) == ""


def test_a_very_long_example_in_a_request_breaks_nothing() -> None:
    from app.orchestration.rule_tests import LONGEST, add_rule_tests, rules_of

    wish = DECK + "\n- Read files like this one\n  " + "a,b,c;" * 2000
    assert max(map(len, rules_of(wish))) <= LONGEST + 4
    plan_ = _tree(("Code", ["src/deck/app.py"]), ("Tests", ["tests/test_app.py"]))
    add_rule_tests(plan_, wish)
    assert [part.files for part in plan_.parts[1:]] == [
        ["tests/test_rules_1.py"], ["tests/test_rules_2.py"]
    ], "ten items for each"  # fmt: skip


def test_the_tests_of_the_plan_stay_if_not_every_rule_was_read() -> None:
    from app.orchestration.rule_tests import add_rule_tests

    german = (
        "Baue ein Programm.\nJede Karte hat eine Nummer und einen Namen. Doppelte Namen werden "
        "abgelehnt. Die Liste ist nach Namen sortiert.\n"
        + "".join(f"- Regel Nummer {n} gilt immer\n" for n in range(6))
    )
    plan_ = _tree(("Code", ["src/deck/app.py"]), ("Tests", ["tests/test_app.py"]))
    add_rule_tests(plan_, german)
    assert [part.files for part in plan_.parts][1:] == [
        ["tests/test_app.py"], ["tests/test_rules_1.py"]
    ]  # fmt: skip


def test_what_the_person_used_directly_is_no_cost_of_a_turn(
    account, production_db: Session
) -> None:
    """From 83% to 50% without a turn here. Then three turns seemed to take 11% each."""
    account("codex", [0.83, 0.50, 0.49], [0.9, 0.6, 0.3], days=28)
    assert cost_of_a_turn(production_db, "codex") == pytest.approx(0.01 / 3)


@pytest.mark.parametrize(
    ("wish", "files", "way"),
    [
        ("Create members.html where our members sign in with a password, and rules.md with the "
         "house rules", ["facts.md"], "security_remediation"),
        ("Add a dark mode button to the shop page", ["index.html", "style.css"],
         "feature_development"),
        ("Add a withdraw function", ["contracts/Bank.sol"], "feature_development"),
        ("Build a flashcard trainer for the command line", ["notes.md", ".gitignore"],
         "general_task"),
    ],
)  # fmt: skip
def test_what_is_there_already_decides_the_way(
    wish: str, files: list[str], way: str, tmp_path: Path
) -> None:
    root = tmp_path / "p"
    for name in files:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x\n", encoding="utf-8")
    git(root, "init", "-q")
    assert _select_workflow_id(wish, root) == way


@pytest.mark.parametrize("text", [b"x = '''\n[tool.pytest.ini_options]\n'''\n", b"\xff\xfe[tool]"])
def test_a_strange_pyproject_ends_nothing(empty: Path, text: bytes) -> None:
    _new_package(empty)
    (empty / "pyproject.toml").write_bytes(text)
    assert lets_tests_find_src(empty, "HEAD") is None


@pytest.mark.parametrize(
    ("problem", "soon"),
    [
        ("[groq:rate_limited] tokens per minute (TPM): Limit 8000", True),
        ("[groq:rate_limited] requests per day (RPD): Limit 100", False),
        ("you have used up your daily free allocation", False),
        ("no eligible model (cooldown_until:{hour})", False),
        ("no eligible model (cooldown_until:{hour}, cooldown_until:{minute})", True),
        ("the answer could not be used", False),
    ],
)
def test_nobody_waits_minutes_for_a_limit_of_the_day(problem: str, soon: bool) -> None:
    from app.services.delegated_step_service import _is_busy

    now = datetime.now(UTC)
    times = {"hour": now + timedelta(hours=1), "minute": now + timedelta(minutes=1)}
    assert _is_busy(problem.format(**{key: at.isoformat() for key, at in times.items()})) is soon


def test_a_private_value_in_the_output_of_a_test_goes_to_no_free_model(
    repo: Path, agents: Path, team, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """ "assert 4250 == 4300" can be somebody's pay, and three rounds of it went out."""
    _with_checks(repo)
    (repo / "salaries.xlsx").write_bytes(b"PK\x03\x04 no text")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "pay")
    wrong = GOOD.replace("sub(3, 1) == 2", "sub(4300, 50) == 4300")
    team(src__calc=FIXED, tests__test_sub=wrong)
    parts = (job("Subtraction", "src/calc.py"), job("Tests", "tests/test_sub.py"))
    install_fake_agent(agents, "copilot", [plan(*parts), {"say": "I leave it."}])
    term = Terminal(production_db, repo)

    async def mend(*_args: object) -> str:
        raise AssertionError("it must not leave this Mac")

    monkeypatch.setattr(term.shell, "_mend", mend)
    with_a_person(term, monkeypatch, [True] * 5)
    build(term)


def test_a_new_program_without_settings_is_tested_with_its_own_tests(
    empty: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In an empty folder nothing says how to test. A dozen tests were written and never ran."""
    import sys

    from app.services import outcomes
    from app.workspaces.verification import VerificationRunner

    runner = VerificationRunner(production_db)
    assert outcomes.checks_for(runner, empty, empty, "HEAD") == [], "there is no test"
    _new_package(empty)
    monkeypatch.setattr(outcomes, "python_with_pytest", lambda _root: Path(sys.executable))
    [check] = outcomes.checks_for(runner, empty, empty, "HEAD")
    assert check.argv == [sys.executable, "-m", "pytest", "-q", "tests/test_app.py"], "its own"
    (empty / ".agentos.json").write_text('{"verification": {"tests": "python3 -m unittest"}}')
    [own] = outcomes.checks_for(runner, empty, empty, "HEAD")
    assert own.argv != check.argv, "what the person has set up comes first"
    (empty / ".agentos.json").unlink()
    monkeypatch.setattr(outcomes, "python_with_pytest", lambda _root: None)
    assert outcomes.checks_for(runner, empty, empty, "HEAD") == []


FITS = (
    '<!doctype html><html lang="en"><head><meta name="viewport" content="width=device-width">'
    "<title>Rooms</title><style>{style}</style></head><body><h1>Rooms</h1>"
    '<label>Room<select id="room"></select></label></body></html>'
)


@pytest.mark.parametrize(
    ("style", "phone", "sticks_out"),
    [
        ("select{width:100%;box-sizing:border-box}", True, False),
        ("body{width:100%;padding:16px;margin:0}", True, True),
        ("", True, True),  # Only the long name of a room shows it.
        ("body{width:900px}", False, False),  # It does not say that it is for phones.
    ],
)
def test_a_page_for_phones_has_to_fit_on_one(
    style: str, phone: bool, sticks_out: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It passed every look with an empty list, and stuck out as soon as a room had a name."""
    from app.core import page_view
    from app.services.pages import open_pages
    from app.tests.test_pages import REAL

    if REAL is None:
        pytest.skip("no Chrome on this Mac")
    monkeypatch.setattr(page_view, "installed", lambda: REAL)
    page = FITS.format(style=style)
    if not phone:
        page = page.replace('<meta name="viewport" content="width=device-width">', "")
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    found = open_pages(["index.html"], {}, tmp_path, lambda _name: False)
    said = [item for item in found.doubts if "made for phones" in item]
    assert bool(said) is sticks_out, found.doubts



def test_a_python_that_has_pytest_is_found_on_the_disk(tmp_path: Path) -> None:
    """The list of packages never named pytest, so no Python ever had it."""
    import sys

    from app.services.outcomes import python_with_pytest

    mine = tmp_path / ".venv/bin/python"
    mine.parent.mkdir(parents=True)
    mine.symlink_to(sys.executable)
    (tmp_path / ".venv/pyvenv.cfg").write_text("home = /x\n")
    assert python_with_pytest(tmp_path) != mine, "it does not see what the Python behind it has"
    (tmp_path / ".venv/lib/python3.13/site-packages/pytest").mkdir(parents=True)
    assert python_with_pytest(tmp_path) == mine


def test_a_warning_in_an_answer_without_a_change_is_not_lost(
    repo: Path, agents: Path, team, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from app.services.security_flag import flagged

    said = "All is well.\n\nSECURITY: none"
    assert flagged(said) is None and flagged("x\n\nSECURITY: ACCESS \u2014 a key") is not None


@pytest.mark.usefixtures("dictates")
def test_a_forgotten_file_is_not_hidden_by_another_remark(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """ "The logo is missing" says nothing about the correction of b.md that never came."""
    writers.texts = {f"{n}.md": [f"{n} is here.\n"] for n in "ab"}
    plan_ = tree([part(n.upper(), f"{n}.md") for n in "ab"])["say"]
    first = edits(("a.md", "a is", "A is"), ("b.md", "no", "B is"))
    remark = 'Done.\n\nEDITS:\n{"edits": [], "still_wrong": ["The logo is missing."]}'
    lead = ReadingLead(plan_, first, remark, edits(("b.md", "b is", "B is")))
    lead_with(monkeypatch, texts, production_db, lead, "Write a.md and b.md for the launch")
    assert "Nothing came for b.md" in lead.prompts[-1]
    assert "+B is here." in production_db.query(IntegrationProposal).one().diff_text


async def test_the_files_that_were_done_are_kept_if_an_answer_is_cut_off(
    repo: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page, its style and its script did not fit into one answer. All three were asked for five
    times, and a senior wrote them in the end."""
    from app.delegation.service import DelegationRequest, DelegationService

    project = Project(name="p", root_path=str(repo), default_branch="main")
    production_db.add(project)
    production_db.commit()
    asked: list[str] = []
    page = "FILE: w/index.html\n```html\n<p>Hi</p>\n```\nEND FILE\n"
    answers = [
        (f"{page}FILE: w/app.js\n```js\nlet a = ", "length"),
        ("FILE: w/app.js\n```js\nlet a = 1;\n```\nEND FILE\n", "stop"),
    ]
    service = DelegationService(production_db, worker_pool=SimpleNamespace(tokens_per_byte=0.4))
    kept: dict[str, str] = {}
    only = ["w/index.html", "w/app.js"]
    packet = SimpleNamespace(content='{"relevant_files": []}')

    def judge(text: str, reason: str):  # type: ignore[no-untyped-def]
        reply = SimpleNamespace(content=text, structured_output=None, finish_reason=reason)
        return service._check_patch(project, reply, only, [packet, packet], True, kept)

    assert judge(*answers[0]) is None and list(kept) == ["w/index.html"], asked
    done = judge(*answers[1])
    assert done is not None and done.passed, done
    made = {edit["path"]: edit["new_text"] for edit in done.structured_output["edits"]}
    assert made == {"w/index.html": "<p>Hi</p>\n", "w/app.js": "let a = 1;\n"}
    # The same if the rest comes as JSON.
    other = '{"edits": [{"path": "w/app.js", "old_text": "", "new_text": "let b = 2;"}]}'
    as_json = judge(other, "stop")
    assert as_json is not None and as_json.passed
    assert {e["path"] for e in as_json.structured_output["edits"]} == set(only)
    kept.clear()
    only[0] = "w/a.py"
    guide = "FILE: a.md\n```\nx\n```\nEND FILE\nFILE: b.md\n```\n# Deck\nInstall:\n```"
    from app.delegation.patch import whole_files

    assert [name for name, _said in whole_files(guide, ["a.md", "b.md"], cut=True)] == ["a.md"]
    broken = "FILE: w/a.py\n```\nx = (\n```\nEND FILE\nFILE: w/app.js\n```\nlet"
    assert judge(broken, "length") is None
    assert not kept, "a broken file would never be written again"
    words = judge("I would write the page like this.", "stop")
    assert words is None or not words.passed, "words about a file are no file"
    assert DelegationRequest.model_fields["as_files"].default is False


COMMANDS = """Build deck, a trainer for the command line, with a README.

Commands:
- add --front TEXT [--tag TAG]
  Prints only the id.
- list [--json]
  Sorts by id.
- import FILE.csv
  Imports all rows or none.

Rules:
- After an answer a card is due again 2 or 4 days later, for the new box 2 or 3.
- Ids are never used again."""


def test_a_readme_has_to_explain_each_command() -> None:
    """It explained five of six, and nobody noticed."""
    from app.orchestration.outcome import measure
    from app.orchestration.rule_tests import add_rule_tests, commands_of
    from app.orchestration.tree import Tree

    assert commands_of(COMMANDS) == ["add", "list", "import"]
    assert commands_of("- Write a post\n- Add a picture\n- a-b is new") == []
    assert commands_of("- parse CSV files\n- print JSON") == []
    assert commands_of("- print JSON\n- read CSV") == []
    plan_ = Tree(parts=[part("Code", "src/deck/app.py"), part("Guide", "README.md"),
                        part("Tests", "tests/test_app.py")])  # fmt: skip
    add_rule_tests(plan_, COMMANDS)
    [said] = [c for c in plan_.outcome.conditions if c.file == "README.md"]
    texts = {"README.md": "Use add and import."}
    [found] = measure([said], texts.get)
    assert found.met is False and "list" in str(found)


def test_a_failed_test_comes_with_the_rule_in_the_words_of_the_person() -> None:
    """The date in the test was wrong. A senior bent the program to fit it, and back again."""
    from app.orchestration.rule_tests import add_rule_tests, rules_that_failed
    from app.orchestration.tree import Tree
    from app.services.outcomes import failures_in_short

    plan_ = Tree(parts=[part("Code", "src/deck/app.py"), part("Tests", "tests/test_app.py")])
    add_rule_tests(plan_, COMMANDS)
    name = "tests/test_rules_1.py"
    rule = next(line for line in plan_.parts[-1].job.splitlines() if "due again" in line)
    number = rule.partition(":")[0]
    written = {name: f"# {number}: something else\ndef test_due(tmp_path):\n    assert 1 == 2\n"}
    said = failures_in_short(
        f"=== FAILURES ===\n______ test_due ______\n\n>   assert 1 == 2\nE   assert 1 == 2\n\n"
        f"{name}:3: AssertionError\n=== short test summary info ===\nFAILED {name}::test_due\n"
        "1 failed"
    )
    told = rules_that_failed(plan_, said, written.get)
    assert "2 or 4 days later" in told and "something else" not in told
    assert rules_that_failed(plan_, "FAILED tests/other.py::test_x - no", written.get) == ""


@pytest.mark.parametrize(
    ("written", "has"),
    [
        ('requires = ["setuptools"]\nbuild-backend = "setuptools.build_meta"\n[project]\n'
         'name = "deck"\n', ['version = "0.1.0"', 'deck = ["static/*"]']),
        ('requires = ["hatchling"]\n[project]\nname = "deck"\nversion = "dev"\n',
         ['version = "0.1.0"', 'build-backend = "hatchling.build"']),
        ('requires = ["setuptools>=68"]\nbuild-backend = "setuptools.backends._legacy:_Backend"\n'
         '[project]\nname = "deck"\nversion = "1.2"\n', ['"setuptools.build_meta"', '"1.2"']),
    ],
)  # fmt: skip
def test_a_new_program_can_be_installed(empty: Path, written: str, has: list[str]) -> None:
    """Five of eleven programs passed every test, and `pip install .` refused them."""
    import tomllib

    (empty / "src/deck/static").mkdir(parents=True)
    (empty / "src/deck/app.py").write_text("x = 1\n")
    (empty / "src/deck/static/page.html").write_text("<p>Hi</p>\n")
    (empty / "pyproject.toml").write_text(f"[build-system]\n{written}")
    found = can_be_installed(empty, "HEAD")
    assert found is not None
    assert tomllib.loads(found[1])["project"]["version"], found[1]
    assert all(item in found[1] for item in has), found[1]
    (empty / "pyproject.toml").write_text(found[1])
    assert can_be_installed(empty, "HEAD") is None, "once is enough"
    plain = '[project]\nname = "deck"\n[tool.setuptools]\ninclude-package-data = true\n'
    (empty / "pyproject.toml").write_text(plain)
    made = can_be_installed(empty, "HEAD")
    assert made is not None and 'version = "0.1.0"' in made[1] and '"static/*"' in made[1]
    for version in ("1.0.0-beta.1", "1.0+local", "2!3.4.post5"):
        full = f'[project]\nname = "deck"\nversion = "{version}"\n'
        (empty / "pyproject.toml").write_text(full)
        made = can_be_installed(empty, "HEAD")
        assert made is None or f'version = "{version}"' in made[1], "that is a version as well"
    git(empty, "add", "-A")
    git(empty, "commit", "-qm", "there")
    (empty / "pyproject.toml").write_text(f"[build-system]\n{written}")
    assert can_be_installed(empty, "HEAD") is None, "what the person had is left alone"


def test_what_is_easily_overlooked_is_an_item_of_its_own() -> None:
    from app.orchestration.rule_tests import _marked

    assert _marked("R1", "Titles are sorted by date.") == [("R1", "Titles are sorted by date.")]
    assert "exactly at each limit" in _marked("R1", "Titles are at most 80 characters.")[1][1]
    [_rule, (number, more)] = _marked("R2", "An unknown room returns 404.")
    assert number == "R2b" and "only filters a list" in more
    [_rule, (_number, more)] = _marked("R6", "Invalid input exits with 2.")
    assert "2027-02-30" in more and "empty" in more
    several = _marked("R5", "A duplicate name, ignoring case, returns 409.")
    assert [number for number, _rule in several] == ["R5", "R5b", "R5c"], "each one is counted"
    assert len(_marked("R3", "Prints only the id, a whole number.")) == 1, "nobody types it"
    assert len(_marked("R4", "Capacity is a whole number from 1 to 9.")) == 3


def test_the_server_hears_of_the_page_that_somebody_else_writes() -> None:
    """It had an empty page of its own. Not measured: a server can deliver a whole folder."""
    from app.orchestration.rule_tests import add_rule_tests
    from app.orchestration.tree import Tree

    def told(code: str, page: str) -> tuple[str, bool]:
        plan_ = Tree(parts=[part("Code", code), part("Page", page, "src/room/app.js"),
                            part("Tests", "tests/test_app.py")])  # fmt: skip
        add_rule_tests(plan_, DECK)
        measured = any(c.file in {code, page} for c in plan_.outcome.conditions)
        return plan_.parts[0].job, measured

    job, measured = told("src/room/app.py", "src/room/static/index.html")
    assert "Somebody else writes src/room/static/index.html" in job and not measured
    job, measured = told("src/server.js", "src/public/index.html")
    assert "Somebody else" not in job and not measured, "no rule tests for other languages"


def test_a_hint_does_not_contradict_the_rule_itself() -> None:
    from app.orchestration.rule_tests import _easily_overlooked

    assert not _easily_overlooked("Deleting a room that has bookings returns 409.")
    assert "exactly one succeeds" in " ".join(
        _easily_overlooked("A name that is already taken returns 409.")
    )
    assert "stands in the files" not in " ".join(_easily_overlooked("Page size is at most 100."))


def test_old_code_does_not_stay_below_the_new_one(tmp_path: Path) -> None:
    """The later one counts, so eighteen tests failed on a version that was right."""
    from app.delegation.patch import Edit, PatchError, PatchProposal, new_contents

    old = "def load():\n    return 1\n\n\ndef save():\n    return 2\n"
    (tmp_path / "a.py").write_text(old, encoding="utf-8")

    def after(before: str, text: str) -> str:
        edit = Edit(path="a.py", old_text=before, new_text=text)
        return new_contents(tmp_path, PatchProposal(edits=[edit]))["a.py"][1]

    anew = "def load():\n    return 3\n\n\ndef save():\n    return 4\n"
    with pytest.raises(PatchError, match="save twice, in lines 5 and 9"):
        after("def load():\n    return 1\n", anew)
    assert after(old, anew) == anew
    shapes = "from typing import overload\n\n\n@overload\ndef f(): ...\n\n\ndef f(): ...\n"
    assert after(old, shapes) == shapes
    (tmp_path / "a.py").write_text(f"{old}\n\n{old}", encoding="utf-8")
    there = "return 2\n\n\ndef load"
    assert after(there, there.replace("2", "5")), "that was there before this change"


def test_a_free_plan_with_much_room_may_answer_at_length() -> None:
    """A page with its script did not fit into 5,000 tokens, and a senior wrote it in the end."""
    from app.inference.schemas.capability import CostClassification
    from app.inference.schemas.request import RoutingRequirement
    from app.inference.worker_pool import _room_for

    def room(provider: str, cost: CostClassification, files: bool = True, most: int = 0) -> int:
        model = SimpleNamespace(provider_type=provider, cost_classification=cost, max_output=most)
        wish = RoutingRequirement(max_output_tokens=5000, whole_files=files)
        return _room_for(wish, model)  # type: ignore[arg-type]

    free = CostClassification.FREE_TIER_VERIFIED
    assert room("gemini", free, most=65_536) == 12_000
    assert room("gemini", free, most=8_000) == 8_000
    assert room("groq", free) == 5000, "it counts what is asked for, minute by minute"
    assert room("gemini", free, files=False) == 5000
    assert room("gemini", CostClassification.PAID) == 5000, "never where it could cost money"


def test_the_rule_of_a_test_is_found_above_it_and_inside_of_it() -> None:
    from app.orchestration.rule_tests import numbers_of

    text = (
        "# R1: a\ndef test_a(): ...\n\ndef test_more_of_a(): ...\n\n# R2: b\n\ndef test_b():\n"
        "    x = 1\n"
        "\ndef test_c():\n    # R3: c\n    assert 1\n\ndef test_d():\n    # R4: d\n    assert 1\n"
    )
    assert numbers_of(text) == [
        ("test_a", "R1"), ("test_more_of_a", "R1"), ("test_b", "R2"), ("test_c", "R3"),
        ("test_d", "R4"),
    ]  # fmt: skip
    inside = "".join(f"    # R{n}: x\n    def test_{n}(self): ...\n\n" for n in (1, 2))
    assert numbers_of(f"class T:\n{inside}") == [("test_1", "R1"), ("test_2", "R2")]


def test_code_that_is_nested_too_deeply_is_refused_and_ends_nothing() -> None:
    from app.delegation.patch import syntax_problem

    deep = "if x:\n    pass\n" + "elif x:\n    pass\n" * 6000
    assert syntax_problem("a.py", deep) is None or "deep" in str(syntax_problem("a.py", deep))
