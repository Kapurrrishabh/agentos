"""What the second independent review found on ordinary projects and ordinary sentences."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.core.roles import READ_ONLY_ROLES
from app.database.models import IntegrationProposal, Task
from app.delegation.quality import TEXT_CRITERION, Grounding, WorkerOutputValidator
from app.orchestration.intent import classify_objective
from app.services.companion_steps import produced
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.fake_ollama import grounded_reply
from app.tests.test_saving_senior_credit import ollama  # noqa: F401
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401
from app.workforce.workflows import builtin_workflows

# -- the free layer on projects of a normal size ------------------------------------------


@pytest.mark.parametrize("count, size", [(2, 4_000), (4, 1_500), (4, 4_000), (1, 60_000)])
def test_normal_files_do_not_shut_off_the_free_layer(
    count: int,
    size: int,
    repo: Path,  # noqa: F811
    agents: Path,  # noqa: F811
    ollama,  # noqa: F811
    production_db: Session,
) -> None:
    for index in range(count):
        body = f"def import_orders_{index}(rows):\n    return rows\n\n\n"
        helper = "def helper_{0}_{1}(x):\n    return x + {1}\n\n\n"
        filler = "".join(helper.format(index, number) for number in range(2000))
        (repo / "src" / f"import_{index}.py").write_text((body + filler)[:size])
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "more")
    server = ollama(grounded_reply("src/import_0.py defines import_orders_0, which returns rows."))
    log = install_fake_agent(agents, "copilot", [{"say": "senior answer"}])
    term = Terminal(production_db, repo)
    term.type("How does import_0.py import orders, together with the other import files?")
    out = term.type("/run copilot")
    assert "No senior credit used" in out, out
    assert server.requests and not log.exists()
    assert "it can be wrong" in out, "the user must be told who wrote the answer"


# -- workflows ------------------------------------------------------------------------------


def test_every_workflow_that_changes_files_has_a_step_that_may() -> None:
    for template in builtin_workflows():
        if "integration_apply" in template.approval_points:
            roles = {step.role.value for step in template.steps}
            assert roles - READ_ONLY_ROLES, f"{template.id} can never change a file"


def test_refactoring_reaches_a_merge(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    renamed = "def plus(a, b):\n    return a + b\n"
    log = install_fake_agent(agents, "copilot", [{"write": {"src/calc.py": renamed}}])
    term = Terminal(production_db, repo)
    assert "Large Refactoring" in term.type("Rename add to plus in calc.py")
    term.type("/permission AUTO_EDIT")
    assert "That saves a turn" in term.type("/run copilot")
    out = term.type("/run copilot --scope src/")
    assert "Changed: src/calc.py" in out, out
    short = production_db.query(IntegrationProposal).one().id[:8]
    term.type(f"/approve {short} --accept-unverified --yes")
    assert "Merged into main" in term.type(f"/apply {short} --allow-protected --yes")
    assert (repo / "src" / "calc.py").read_text() == renamed
    assert len(read_log(log, "prompt")) == 1


def test_without_a_free_model_a_bug_fix_is_one_senior_turn(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [{"write": {"src/calc.py": FIXED}}])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    assert not log.exists(), "reading alone must not cost a senior turn"
    term.type("/run copilot --scope src/")
    prompts = read_log(log, "prompt")
    assert len(prompts) == 1 and "Do this first, as part of the work" in prompts[0]


# -- which objective /run works on ----------------------------------------------------------


def test_run_never_spends_credit_on_an_older_objective(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [{"say": "It returns a + b."}, {"say": "A plan."}])
    term = Terminal(production_db, repo)
    term.type("Add dark mode")
    out = term.type("How does calc.py add numbers?")
    assert "Next: /run  (Answer" in out, out
    term.type("/run copilot")
    prompts = read_log(log, "prompt")
    assert len(prompts) == 1 and "How does calc.py add" in prompts[0]
    assert "dark mode" not in prompts[0]


def test_older_objective_is_named_and_not_run_by_itself(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [{"say": "A plan."}])
    term = Terminal(production_db, repo)
    term.type("Add dark mode")
    old = term.task("map").id[:8]
    term.type("Fix the crash in calc.py")
    for task in production_db.query(Task).filter(Task.name.contains("bug_investigation")):
        if task.role_required != "objective":
            task.status = "BLOCKED"
    production_db.commit()
    out = term.type("/run copilot")
    assert "No task is ready" in out and "Add dark mode" in out and f"/run {old}" in out, out
    assert not log.exists()
    term.type(f"/run copilot {old}")
    assert len(read_log(log, "prompt")) == 1


def test_asking_for_the_older_objective_again_makes_it_current(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term = Terminal(production_db, repo)
    term.type("Add dark mode")
    term.type("Fix the crash in calc.py")
    out = term.type("Add dark mode")
    assert "already in progress" in out and "Map the Code" in out.split("Next:")[1]


# -- understanding what is asked -------------------------------------------------------------


@pytest.mark.parametrize(
    "text, kind",
    [
        # From the review.
        ("Walk me through the import pipeline", "question"),
        ("Look at my latest commit and tell me what you think", "review"),
        ("Code review for src/api", "review"),
        ("Why does the import fail? Fix it.", "bug"),
        ("When a user signs up, send a welcome email", "feature"),
        ("Do the migration to SQLAlchemy 2", "refactor"),
        ("Anyone can delete any file through the API", "security"),
        ("Make sure guests cannot open the settings page", "security"),
        ("Get ready to ship 2.4", "release"),
        # Not from the review, so the rules are not only fitted to its list.
        ("Who calls load_config?", "question"),
        ("Give me a tour of the scheduler", "question"),
        ("Would you review the payment form?", "review"),
        ("The export button does nothing", "bug"),
        ("Sorting by date gives the wrong order", "bug"),
        ("How do I run this? Also add a make target for it", "feature"),
        ("Let users sort the table", "feature"),
        ("Break up the settings module", "refactor"),
        ("Clean up the helpers", "refactor"),
        ("Everyone can read everyone's messages", "security"),
        ("Write unit tests for the date helpers", "tests"),
        ("Document the export format", "docs"),
        ("Is SQLite or Postgres better, and which should we use?", "research"),
    ],
)
def test_everyday_requests_get_the_right_kind_of_work(text: str, kind: str) -> None:
    assert classify_objective(text).kind.value == kind


def test_the_user_can_choose_the_workflow(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term = Terminal(production_db, repo)
    out = term.type("Add dark mode")
    assert "Workflow: Feature Development" in out and "/plan --workflow" in out
    out = term.type("/plan --workflow code_question Add dark mode")
    assert "Question About the Code" in out and "1 step)" in out
    assert "UNKNOWN_WORKFLOW" in term.type("/plan --workflow nope Add dark mode")
    assert "Unknown option" in term.type("/plan --wrong Add dark mode")


@pytest.mark.parametrize("line", ["y", "n", "Yes", "ok.", "help", "quit"])
def test_a_stray_answer_plans_nothing(
    line: str, repo: Path, production_db: Session  # noqa: F811
) -> None:
    assert "Nothing is waiting" in Terminal(production_db, repo).type(line)
    assert production_db.query(Task).count() == 0


# -- judging a free answer ---------------------------------------------------------------------

FILES = [
    {
        "path": "src/api/client.py",
        "excerpt": "import requests\nclass ApiClient:\n    def fetch_orders(self, page):\n"
        "        r = requests.get(self.url)\n        return r.json()\n",
    },
    {"path": "web/app.js", "excerpt": "const renderCart = () => {}\n"},
]
QUESTION = "Objective: How does the order list get loaded?"
GOOD = "fetch_orders in client.py downloads one page from self.url and decodes the body."


def judge(answer: str, **claims: object) -> tuple[bool, list[str]]:
    result = WorkerOutputValidator().validate(
        json.dumps({"answer": answer, **claims}),
        acceptance_criteria=[TEXT_CRITERION],
        context_provided=True,
        objective=QUESTION,
        grounding=Grounding.from_files(
            FILES, ["src/api/client.py", "web/app.js", "README.md", "tests/test_client.py"]
        ),
    )
    return result.passed, result.issues


@pytest.mark.parametrize(
    "answer",
    [
        GOOD,
        "ApiClient.fetch_orders in src/api/client.py sends a request and returns response.json().",
        "web/app.js runs in Node.js and renderCart draws the basket after fetching.",
        "fetch_orders calls requests.get. There is no package.json, so web/app.js loads directly.",
        GOOD + " I don't know which template shows it.",
        "client.py loops over the pages, and len(orders) decides when fetch_orders stops.",
    ],
)
def test_correct_answers_are_accepted(answer: str) -> None:
    assert judge(answer) == (True, [])


@pytest.mark.parametrize(
    "answer",
    [
        "client.py loads orders via OrderCache.warm_redis() from a nightly snapshot.",
        "fetch_orders deletes stale orders from the MySQL table and emails the administrator.",
        "The orders are loaded by src/orders/loader.py and rendered through client.py.",
        "Unfortunately the supplied context lacks details; client.py might be relevant, "
        "please provide more information.",
        "How does the order list get loaded? client.py",
        "client.py calls refresh_token before every page of orders is downloaded.",
    ],
)
def test_invented_or_empty_answers_are_rejected(answer: str) -> None:
    assert judge(answer)[0] is False


@pytest.mark.parametrize(
    "claims",
    [
        {"criteria_results": [{"criterion": "x", "status": "passed", "evidence_refs": "none"}]},
        {"criteria_results": "all good"},
    ],
)
def test_a_formatting_slip_does_not_reject_a_checked_answer(claims: dict) -> None:
    assert judge(GOOD, **claims)[0] is True


def test_a_worker_that_reports_failure_is_believed() -> None:
    claims = [{"criterion": TEXT_CRITERION, "status": "UNKNOWN", "evidence_refs": []}]
    assert judge(GOOD, criteria_results=claims)[0] is False


def test_own_criteria_still_need_evidence() -> None:
    result = WorkerOutputValidator().validate(
        json.dumps({"answer": GOOD}),
        acceptance_criteria=["Names every endpoint"],
        objective=QUESTION,
        grounding=Grounding.from_files(FILES, ["src/api/client.py"]),
    )
    assert result.passed is False


# -- asking a senior after a free answer ----------------------------------------------------


@pytest.mark.parametrize("name_it", [True, False])
def test_a_senior_can_be_asked_after_a_free_answer(
    name_it: bool,
    repo: Path,  # noqa: F811
    agents: Path,  # noqa: F811
    ollama,  # noqa: F811
    production_db: Session,
) -> None:
    ollama(grounded_reply("src/calc.py defines add, which returns the sum of both arguments."))
    log = install_fake_agent(agents, "copilot", [{"say": "Senior: add returns a + b."}])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    out = term.type("/run")
    row = production_db.query(Task).filter_by(role_required="code_analysis_worker")
    task = row.order_by(Task.created_at).first().id[:8]
    assert f"/run --senior {task}" in out
    out = term.type(f"/run copilot {task} --senior" if name_it else "/run copilot --senior")
    assert "Senior: add returns a + b." in out, out
    assert len(read_log(log, "prompt")) == 1


# -- steps done in the same turn -----------------------------------------------------------------


@pytest.mark.parametrize(
    "path, role, expected",
    [
        ("src/latest.py", "test_engineer", False),
        ("src/contest_entry.py", "test_engineer", False),
        ("src/attestation.go", "test_engineer", False),
        ("tests/helpers.py", "test_engineer", True),
        ("src/test_calc.py", "test_engineer", True),
        ("pkg/calc_test.go", "test_engineer", True),
        ("web/cart.spec.ts", "test_engineer", True),
        ("src/CalcTest.java", "test_engineer", True),
        ("requirements.txt", "documentation_writer", False),
        ("data/words.txt", "documentation_writer", False),
        ("README", "documentation_writer", True),
        ("CHANGELOG.txt", "documentation_writer", True),
        ("docs/api.html", "documentation_writer", True),
        ("USAGE.md", "documentation_writer", True),
    ],
)
def test_only_real_tests_and_docs_count(path: str, role: str, expected: bool) -> None:
    assert produced(Task(role_required=role), [path]) is expected


# -- checks whose program is missing ------------------------------------------------------------


def test_a_missing_check_program_is_named_and_not_a_dead_end(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    config = {"verification": {"lint": "surely-not-installed-tool check ."}}
    (repo / ".agentos.json").write_text(json.dumps(config))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "checks")
    install_fake_agent(agents, "copilot", [{"write": {"src/calc.py": FIXED}}])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    out = term.type("/run copilot --scope src/")
    assert "surely-not-installed-tool" in out and "was not found" in out, out
    proposal = production_db.query(IntegrationProposal).one()
    assert proposal.verification_json["all_passed"] is False
    refused = term.type(f"/approve {proposal.id[:8]} --yes")
    assert "No checks have passed" in refused and "was not found" in refused
    assert "APPROVED" in term.type(f"/approve {proposal.id[:8]} --accept-unverified --yes")


def test_a_missing_program_does_not_hide_a_check_that_failed() -> None:
    from app.workspaces.proposals import _only_missing_programs

    missing = {"status": "BLOCKED", "reason_code": "EXECUTABLE_NOT_FOUND"}
    failed = {"status": "FAILED", "reason_code": None}
    waiting = {"status": "BLOCKED", "reason_code": "APPROVAL_REQUIRED"}
    assert _only_missing_programs({"checks": [missing, {"status": "PASSED"}]}) is True
    assert _only_missing_programs({"checks": [missing, failed]}) is False
    assert _only_missing_programs({"checks": [missing, waiting]}) is False
    assert _only_missing_programs({"checks": []}) is False


# -- imports ------------------------------------------------------------------------------------


def test_each_service_can_be_imported_first() -> None:
    backend = Path(__file__).resolve().parents[2]
    code = "import importlib, sys; importlib.import_module(sys.argv[1])"
    running = [
        subprocess.Popen(
            [sys.executable, "-c", code, name], cwd=backend, stderr=subprocess.PIPE, text=True
        )
        for name in ("app.services.companion_steps", "app.services.coding_run_service")
    ]
    assert [(item.communicate()[1][-300:], item.returncode) for item in running] == [("", 0)] * 2
