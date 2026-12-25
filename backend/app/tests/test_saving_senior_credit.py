"""The point of AgentOS: free models do what they can, and senior turns are few and well used."""

# ruff: noqa: F811 - fixtures of other test files are used by name
from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import IntegrationProposal, Task, TaskDependency
from app.delegation.quality import Grounding, grounding_issues
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.fake_ollama import FakeOllama, grounded_reply, patch_reply
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401

CAUSE = "In src/calc.py the add function works, but sub is missing, so callers raise NameError."


@pytest.fixture
def ollama(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., FakeOllama]]:
    started: list[FakeOllama] = []

    def start(reply: Callable[[dict], str], **options: str) -> FakeOllama:
        server = FakeOllama(reply, **options)
        started.append(server)
        monkeypatch.setenv("OLLAMA_HOST", server.url)
        return server

    yield start
    for server in started:
        server.close()


def test_free_analysis_then_senior_fix(
    repo: Path,
    agents: Path,
    ollama,
    production_db: Session,
) -> None:
    server = ollama(grounded_reply(CAUSE))
    log = install_fake_agent(agents, "copilot", [{"write": {"src/calc.py": FIXED}}])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    out = term.type("/run")
    assert "gemma3:1b" in out and "No senior credit used" in out, out
    assert "Next: /run --scope" in out
    sent = server.requests[0]["messages"][-1]["content"]
    assert "def add(a, b)" in sent, "the free model must see the file it is asked about"

    out = term.type("/run copilot --scope src/")
    assert "Changed: src/calc.py" in out, out
    prompt = read_log(log, "prompt")
    assert len(prompt) == 1
    assert "small free model" in prompt[0] and "NameError" in prompt[0]


def test_question_costs_no_senior_turn(
    repo: Path,
    agents: Path,
    ollama,
    production_db: Session,
) -> None:
    ollama(grounded_reply("src/calc.py defines add, which returns the sum of both arguments."))
    log = install_fake_agent(agents, "copilot", [])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    assert "returns the sum" in term.type("/run")
    assert not log.exists()
    root = production_db.query(Task).filter_by(role_required="objective").one()
    assert root.status == "COMPLETED"


def test_invented_answer_goes_to_a_senior_instead(
    repo: Path,
    agents: Path,
    ollama,
    production_db: Session,
) -> None:
    ollama(grounded_reply("The add function lives in src/engine/adder.go and sends an email."))
    log = install_fake_agent(agents, "copilot", [{"say": "It returns a + b."}])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    out = term.type("/run copilot")
    assert "senior coding agent does it instead" in out and "It returns a + b." in out, out
    assert len(read_log(log, "prompt")) == 1


def test_one_senior_turn_covers_code_tests_and_docs(
    repo: Path,
    agents: Path,
    production_db: Session,
) -> None:
    everything = {
        "src/calc.py": FIXED,
        "tests/test_calc.py": "from src.calc import sub\n",
        "README.md": "Calculator with sub()\n",
    }
    log = install_fake_agent(
        agents, "copilot", [{"say": "Plan."}, {"write": everything}, {"say": "Looks right."}]
    )
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    out = term.type("/run copilot --scope src/,tests/,README.md")
    assert "This also covers:" in out, out
    assert term.task("tests").status == "PLANNED", "not done before it is merged"
    proposal = production_db.query(IntegrationProposal).one()
    term.type(f"/approve {proposal.id[:8]} --accept-unverified --yes")
    term.type(f"/apply {proposal.id[:8]} --allow-protected --yes")
    assert {term.task(step).status for step in ("impl", "tests", "docs")} == {"COMPLETED"}

    assert "Done in" in term.type("/run copilot")
    prompts = read_log(log, "prompt")
    assert len(prompts) == 3, "a feature takes a plan, one change and one review"
    assert "+def sub(a, b):" in prompts[-1], "the reviewer must see the change itself"
    root = production_db.query(Task).filter_by(role_required="objective").one()
    assert root.status == "COMPLETED"


def test_steps_without_files_are_not_counted_as_done(
    repo: Path,
    agents: Path,
    production_db: Session,
) -> None:
    install_fake_agent(agents, "copilot", [{"say": "Plan."}, {"write": {"src/calc.py": FIXED}}])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    assert "This also covers" not in term.type("/run copilot --scope src/,tests/")


def test_a_free_model_only_reads_ahead_for_a_security_review(
    repo: Path,
    agents: Path,
    ollama,
    production_db: Session,
) -> None:
    server = ollama(grounded_reply(CAUSE))
    log = install_fake_agent(agents, "copilot", [{"say": "Finding one."}] * 6)
    term = Terminal(production_db, repo)
    term.type("Audit the login code in calc.py")
    for _ in range(4):
        term.type("/run copilot")
    asked = [str(body["messages"]) for body in server.requests]
    assert asked and all("Security Surface Scan" in text for text in asked)
    assert "Assess threat model" in read_log(log, "prompt")[-1]
    before = len(server.requests)
    term.type("Fix the SQL injection in calc.py")
    for _ in range(3):
        term.type("/run copilot --scope src/")
    assert len(server.requests) == before, "nor does it draft a security change"


ADD = "def add(a, b):\n    return a + b\n"
UNUSED = f"{ADD}\n\ndef other(first, second):\n    return first * second\n"


@pytest.mark.parametrize(("proposed", "useful"), [(FIXED, True), (UNUSED, False)])
def test_a_proposal_is_applied_and_judged_by_what_the_senior_kept(
    proposed: str, useful: bool, repo: Path, agents: Path, ollama, production_db: Session
) -> None:
    from app.routing.metrics import ModelMetricsCollector

    ollama(patch_reply("src/calc.py", ADD, proposed))
    # The senior only answers if the change is right, and replaces it if not.
    review = {"say": "The change is right."} if useful else {"write": {"src/calc.py": FIXED}}
    log = install_fake_agent(agents, "copilot", [review])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run")
    out = term.type("/run copilot --scope src/")
    assert "changed src/calc.py. copilot reviews it" in out and "Changed: src/calc.py" in out, out
    prompt = read_log(log, "prompt")[-1]
    assert "Your job is to review it" in prompt and f"+{proposed.splitlines()[-1]}" in prompt
    assert "+def sub(a, b):" in production_db.query(IntegrationProposal).one().diff_text
    assert (repo / "src/calc.py").read_text() == ADD, "nothing is merged without a yes"
    stats = ModelMetricsCollector(production_db).stats_for("ollama", "gemma3:1b", "code_generation")
    assert (stats.task_samples, stats.task_pass_rate) == (1, 1.0 if useful else 0.0)
    # The same in what the person sees: a proposal counts once, by its use.
    from app.observability.performance import measure
    from app.services.project_service import ensure_project

    rates = measure(production_db, ensure_project(production_db, repo)).rates
    drafts = [rate for rate in rates if rate.task_type.startswith("code_generation")]
    assert [(rate.judged, rate.accepted) for rate in drafts] == [(1, int(useful))], rates


@pytest.mark.parametrize("scope", ["tests/", "src/other.py"])
def test_a_proposal_outside_the_scope_is_not_applied(
    scope: str, repo: Path, agents: Path, ollama, production_db: Session
) -> None:
    ollama(patch_reply("src/calc.py", ADD, FIXED))
    log = install_fake_agent(agents, "copilot", [{"say": "Nothing to do for me here."}])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run")
    out = term.type(f"/run copilot --scope {scope}")
    assert "copilot reviews it" not in out and "changed no files" in out, out
    assert "Your job is to review it" not in read_log(log, "prompt")[-1]


@pytest.mark.parametrize("yes", [True, False])
def test_in_ask_mode_a_person_decides_about_a_proposal(
    yes: bool, repo: Path, agents: Path, ollama, production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    ollama(patch_reply("src/calc.py", ADD, FIXED))
    log = install_fake_agent(agents, "copilot", [{"say": "The change is right."}])
    term = Terminal(production_db, repo)
    asked: list[str] = []

    def confirm(question: str) -> bool:
        asked.append(question)
        return yes or "proposes to change" not in question

    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", confirm)
    monkeypatch.setattr("app.tui.shell.TerminalPromptDriver.is_interactive", lambda _self: True)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/run")
    out = term.type("/run copilot --scope src/")
    questions = [text for text in asked if "proposes to change" in text]
    assert len(questions) == 1 and "+def sub(a, b):" in questions[0], (out, asked)
    assert ("Your job is to review it" in read_log(log, "prompt")[-1]) is yes
    assert production_db.query(IntegrationProposal).count() == int(yes)


def test_a_model_whose_drafts_are_always_useless_stops_being_asked(
    repo: Path, agents: Path, ollama, production_db: Session
) -> None:
    from app.inference.router import ENOUGH_SAMPLES

    server = ollama(patch_reply("src/calc.py", ADD, UNUSED))
    drafts = []
    install_fake_agent(
        agents, "copilot", [{"write": {"src/calc.py": f"{FIXED}\n# {n}\n"}} for n in range(7)]
    )
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    for number in range(7):
        term.type(f"/plan --new Fix the crash in subtraction number {number} in calc.py")
        term.type("/run")
        before = len(server.requests)
        out = term.type("/run copilot --scope src/")
        assert "Changed: src/calc.py" in out, out
        asked = [str(body["messages"]) for body in server.requests[before:]]
        drafts.append(sum("Make the change yourself, as a patch" in text for text in asked))
        change = production_db.query(IntegrationProposal).order_by(
            IntegrationProposal.created_at.desc()
        )
        term.type(f"/cancel {change.first().task_id[:8]}")
    # A new model gets a fair chance, and no more than that.
    assert drafts == [1] * ENOUGH_SAMPLES + [0, 0, 0]


def test_a_model_whose_drafts_are_thrown_away_is_not_asked_again(production_db: Session) -> None:
    from app.database.models import Artifact, Project
    from app.inference.registry import InferenceModelRegistry
    from app.inference.router import InferenceRouter
    from app.inference.schemas.request import RoutingRequirement
    from app.routing.metrics import ASKING
    from app.tests.test_free_models import allow, hosted

    project = Project(name="p", root_path="/p")
    production_db.add(project)
    production_db.flush()
    for name in ("small-8b", "large-70b"):
        InferenceModelRegistry(production_db).upsert_model(hosted(model=name))
    allow(production_db, "groq", "small-8b", "large-70b")

    def eligible(task_type: str) -> list[str]:
        need = RoutingRequirement(task_type=task_type, max_output_tokens=256)
        plan = InferenceRouter(production_db).route(need, persist=False)
        return [item.model_id for item in plan.ranked_candidates]

    # From seven billion on, size alone rules nobody out. Nor does it protect from bad results.
    assert set(eligible("code_generation")) == {"small-8b", "large-70b"}
    task = Task(project_id=project.id, name="t", description="d", role_required="objective")
    production_db.add(task)
    production_db.flush()
    for _ in range(4):
        facts = {"provider_type": "groq", "model_id": "large-70b", "passed": False}
        production_db.add(
            Artifact(
                project_id=project.id,
                task_id=task.id,
                artifact_type="draft_outcome",
                metadata_json={**facts, "task_type": "code_generation", "asking": ASKING},
            )
        )
    production_db.commit()
    assert eligible("code_generation") == ["small-8b"]
    assert "large-70b" in eligible("code_explanation"), "it may still be good at other work"


def test_large_file_is_shortened_not_dropped(
    repo: Path,
    agents: Path,
    ollama,
    production_db: Session,
) -> None:
    filler = "".join(f"\n\ndef helper_{i}(value):\n    return value + {i}\n" for i in range(400))
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n" + filler)
    git(repo, "commit", "-qam", "bigger")
    server = ollama(grounded_reply("src/calc.py defines add, which returns the sum of both."))
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    assert "returns the sum" in term.type("/run")
    content = server.requests[0]["messages"][-1]["content"]
    packet, _end = json.JSONDecoder().raw_decode(content)
    files = {item["path"]: item for item in packet["relevant_files"]}
    assert len(files["src/calc.py"]["excerpt"]) > 3000


GROUNDING = Grounding(
    names=frozenset({"src/calc.py", "calc.py", "add"}),
    project_files=frozenset({"src/calc.py", "README.md"}),
)


@pytest.mark.parametrize(
    ("text", "accepted"),
    [
        ("calc.py: add returns the difference instead of the total.", True),
        ("The add function receives strings, so Python concatenates them.", True),
        ("The root cause is a problem in the code.", False),
        ("I am not sure, but add may receive strings from the caller.", False),
        ("I cannot see the repository, so add could be anything here.", False),
        ("The bug is in src/engine/subtractor.go where add overflows badly.", False),
        ("Fix the crash in subtraction in calc.py", False),
        ("TODO: fix add", False),
    ],
)
def test_answers_are_compared_with_the_files(text: str, accepted: bool) -> None:
    found = grounding_issues(text, "Fix the crash in subtraction in calc.py", GROUNDING)
    assert (found == []) is accepted, found


def test_run_without_a_usable_repository_says_how_to_make_one(
    tmp_path: Path,
    agents: Path,
    production_db: Session,
) -> None:
    install_fake_agent(agents, "copilot", [])
    plain = tmp_path / "plain"
    plain.mkdir()
    term = Terminal(production_db, plain)
    assert term.shell.run_objective("Add a file", agent="copilot") == 2
    assert "git init" in term.buffer.getvalue()
    git(plain, "init", "-q")
    empty = Terminal(production_db, plain)
    assert empty.shell.run_objective("Add a file", agent="copilot") == 2
    assert "no commits" in empty.buffer.getvalue()


def test_failed_objective_keeps_failing_until_it_is_fixed(
    repo: Path,
    agents: Path,
    production_db: Session,
) -> None:
    install_fake_agent(agents, "copilot", [{"say": "x", "stop": "refusal"}])
    term = Terminal(production_db, repo)
    assert term.shell.run_objective("Add a subtraction function", agent="copilot") == 1
    assert "agentos tasks execute" in term.buffer.getvalue()
    assert term.shell.run_objective("Add a subtraction function", agent="copilot") == 1
    assert "is FAILED" in term.buffer.getvalue()


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ("src/a.py tests/test_a.py README.md docs/x.md", "src/,tests/,README.md,docs/"),
        ("lib/a.rb lib/b.rb spec/a_spec.rb readme.rst", "lib/,spec/,readme.rst"),
        ("main.go util.go main_test.go", "main.go,util.go,main_test.go,README.md"),
        ("app/page.tsx app/page.test.tsx package.json", "app/,README.md"),
        ("notes.txt .github/ci.py", "src/,tests/,README.md"),
        ("my folder/a.py src/b.py", "'my folder/,src/,tests/,README.md'"),
    ],
)
def test_the_suggested_scope_fits_the_project(
    files: str, expected: str, tmp_path: Path, production_db: Session
) -> None:
    from app.database.models import Project
    from app.services.companion_steps import suggested_scope

    names = files.replace("my folder", "my_folder").split()
    quoted = expected
    root = tmp_path / "p"
    for name in names:
        path = root / name.replace("my_folder", "my folder")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
    git(root, "init", "-q")
    git(root, "add", ".")
    project = Project(name="p", root_path=str(root))
    production_db.add(project)
    production_db.flush()
    code, docs = (
        Task(project_id=project.id, name=role, description="d", role_required=role, status=status)
        for role, status in (("backend_developer", "READY"), ("documentation_writer", "PLANNED"))
    )
    production_db.add_all([code, docs])
    production_db.flush()
    production_db.add(TaskDependency(task_id=docs.id, depends_on_task_id=code.id))
    production_db.commit()
    assert suggested_scope(production_db, code, root) == quoted
    only_docs = suggested_scope(production_db, docs, root)
    assert only_docs == ",".join(
        part
        for part in expected.strip("'").split(",")
        if "d" in part.lower() and ("readme" in part.lower() or part == "docs/")
    )


def test_a_file_that_the_code_itself_names_may_be_mentioned() -> None:
    """Found with a real model: it explained a test that writes ``notes.json``."""
    from app.delegation.quality import _unknown_files

    files = [{"path": "tests/test_notes.py", "excerpt": "file = tmp_path / 'notes.json'\n"}]
    seen = Grounding.from_files(files, ["notes.py", "tests/test_notes.py"])
    known = seen.project_files | seen.mentioned_files
    assert _unknown_files("The test writes notes.json and reads notes.py.", known) == []
    assert len(_unknown_files("It also uses secrets.json.", known)) == 1


def test_a_web_answer_may_name_files_outside_of_the_project() -> None:
    """Found with a real search: a good answer named ``Lib/statistics.py`` of Python itself."""
    page = {"path": "https://docs.python.org/3/library/statistics.html",
            "excerpt": "statistics.mean raises StatisticsError if data is empty."}  # fmt: skip
    answer = (
        "The function statistics.mean in Lib/statistics.py computes the average and raises "
        "StatisticsError for an empty list, see https://docs.python.org/3/library/statistics.html"
    )
    asked = "Which function computes an average?"
    web = Grounding.from_files([page], ["calc.py"], outside=True)
    assert grounding_issues(answer, asked, web) == []
    here = Grounding.from_files([page], ["calc.py"])
    assert any("Lib/statistics.py" in issue for issue in grounding_issues(answer, asked, here))


def test_a_reply_that_copies_the_label_of_the_example_is_read() -> None:
    """Found with a real Gemini model: good answers went to a senior for this."""
    from app.delegation.quality import REPLY_LABEL, extract_json_object

    reply = {"answer": "The function add uses len(notes) + 1."}
    wrapped = json.dumps({REPLY_LABEL: reply})
    for text in (wrapped, f"```json\n{wrapped}\n```", json.dumps(reply)):
        assert extract_json_object(text) == reply
    assert extract_json_object("", {REPLY_LABEL: reply}) == reply
    other = {REPLY_LABEL: "text"}
    assert extract_json_object(json.dumps(other)) == other


@pytest.mark.parametrize(
    ("text", "asks_only"),
    [
        ("Can two notes in notes.py ever get the same number? Explain when.", True),
        ("Can the parser fail on empty input? Explain.", True),
        ("Does it lock the file? Tell me where. And is that enough?", True),
        ("Why is it red? Please get it green again.", False),
        ("Can the parser fail on empty input? Handle that case.", False),
        ("Can you fix the crash? Explain what you did.", False),
        ("Explain the flow in the README.", False),
        ("Can we show a hint? Describe the format next to the field.", False),
    ],
)
def test_a_question_with_an_explanation_changes_nothing(text: str, asks_only: bool) -> None:
    from app.orchestration.intent import classify_objective

    assert classify_objective(text).changes_code is not asks_only, text
