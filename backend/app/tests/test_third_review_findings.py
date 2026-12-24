"""What the third review found with fresh requests, answers and sequences of commands."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import Task
from app.delegation.quality import Grounding, grounding_issues
from app.inference.config import OllamaConfig, PaidApiUsageConfig
from app.orchestration.intent import classify_objective
from app.services.project_service import find_relevant_files
from app.services.security_flag import flagged
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.fake_ollama import grounded_reply
from app.tests.test_saving_senior_credit import ollama  # noqa: F401
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, repo  # noqa: F401

ANSWER = "src/calc.py defines add, which returns the sum of both arguments."


def prompts(log: Path) -> list[str]:
    return read_log(log, "prompt") if log.exists() else []


# -- isolation of the tests themselves ------------------------------------------------------


def test_no_test_can_reach_the_users_own_data(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.paths import resolve_app_paths

    monkeypatch.undo()
    real = Path.home() / "Library" / "Application Support" / "AgentOS"
    assert resolve_app_paths().root_dir != real
    monkeypatch.delenv("AGENTOS_HOME")
    monkeypatch.undo()
    assert resolve_app_paths().root_dir != real
    assert os.environ["PYTHON_KEYRING_BACKEND"] == "keyring.backends.null.Keyring"


# -- requests --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, kind",
    [
        ("Anybody with the link can see private notes", "security"),
        ("Our tokens never expire", "security"),
        ("People can guess the reset link", "security"),
        ("Files outside the project folder can be downloaded", "security"),
        ("Do not show the full card number on receipts", "security"),
        ("Get rid of the global state in config.py", "refactor"),
        ("The CSV export drops the last row", "bug"),
        ("Why is the build red? Please get it green again", "bug"),
        ("Update the installation instructions", "docs"),
        ("We have no tests for the importer, please write some", "tests"),
        # Not from the review.
        ("Visitors can open invoices of other companies", "security"),
        ("Someone can upload a script and run it", "security"),
        ("Old backups can be read by every account", "security"),
        ("The footer covers the last line of the page", "bug"),
        ("Scrolling jumps back to the top", "bug"),
        ("Users should be able to rename a board", "feature"),
        ("If the file is missing, create it", "feature"),
        ("Pull the retry code out of the client", "refactor"),
        ("Users can't scroll the list", "bug"),
    ],
)
def test_requests_in_new_words(text: str, kind: str) -> None:
    if text.startswith("Why is"):
        assert classify_objective(text).changes_code
    else:
        assert classify_objective(text).kind.value == kind


# -- the senior agent says when a change is about security --------------------------------------


@pytest.mark.parametrize(
    "output, why",
    [
        ("Done.\nSECURITY: anyone could call it", "anyone could call it"),
        ("**SECURITY:** it reads a path from the request", "it reads a path from the request"),
        ("Done.\nSECURITY: none", None),
        ("SECURITY: No impact.", None),
        ("SECURITY: <why>", None),
        ("This is about security: maybe", None),
    ],
)
def test_reading_the_security_line(output: str, why: str | None) -> None:
    assert flagged(output) == why


def test_a_flagged_change_gets_a_security_review_at_no_extra_turn(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    log = install_fake_agent(
        agents,
        "copilot",
        [
            {"say": "Plan."},
            {"write": {"src/calc.py": FIXED}, "say": "Done.\nSECURITY: strangers can call sub"},
        ],
    )
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    before = production_db.query(Task).count()
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    out = term.type("/run copilot --scope src/")
    assert all("write SECURITY: ACCESS and the reason" in text for text in prompts(log))
    assert "affects security: strangers can call sub" in out, out
    review = production_db.query(Task).filter_by(role_required="security_reviewer").one()
    assert "strangers can call sub" in review.description
    assert production_db.query(Task).count() == before
    assert production_db.query(Task).filter_by(role_required="code_reviewer").count() == 0


def test_a_flagged_fix_without_a_review_step_gets_one(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    turn = {"write": {"src/calc.py": FIXED}, "say": "SECURITY: input is not checked"}
    log = install_fake_agent(agents, "copilot", [turn, {"say": "No problem found."}])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    out = term.type("/run copilot --scope src/")
    short = re.search(r"/diff ([0-9a-f]{8})", out).group(1)
    term.type(f"/approve {short} --accept-unverified --yes")
    term.type(f"/apply {short} --allow-protected --yes")
    review = production_db.query(Task).filter_by(role_required="security_reviewer").one()
    assert "No problem found." in term.type(f"/run copilot {review.id[:8]}")
    assert "+def sub(a, b):" in prompts(log)[-1], "the reviewer must see the change"


def test_every_code_review_looks_for_security_problems(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [{"say": "Looks right."}])
    term = Terminal(production_db, repo)
    term.type("Review my last commit")
    term.type("/run copilot")
    assert "Look for security problems too" in prompts(log)[0]


# -- free answers ----------------------------------------------------------------------------

GO = [
    {
        "path": "internal/store/store.go",
        "excerpt": "package store\nfunc NewStore(path string) *Store { return &Store{path} }\n"
        "func (s *Store) ListNotes(w http.ResponseWriter) {\n\ts.mu.Lock()\n"
        '\trows, err := s.db.Query("SELECT id FROM notes ORDER BY created DESC")\n}\n',
    }
]
TS = [
    {
        "path": "src/cart.ts",
        "excerpt": "export class Cart {\n  addItem(item: Item) { this.items.push(item); }\n"
        "  get total() { return this.items.reduce((s, i) => s + i.price, 0); }\n}\n",
    }
]


@pytest.mark.parametrize(
    "files, answer",
    [
        (GO, "ListNotes holds the lock during the whole query and returns the newest notes first."),
        (GO, "ListNotes is slow with many rows; you could add an index such as notes_by_date."),
        (TS, "addItem only pushes the item; the sum is worked out again on each read."),
        (TS, "The total getter adds the price of every entry with reduce, starting at zero."),
    ],
)
def test_answers_about_other_languages_are_accepted(files: list, answer: str) -> None:
    grounding = Grounding.from_files(files, [files[0]["path"]])
    assert grounding_issues(answer, "How does it work?", grounding) == []


@pytest.mark.parametrize(
    "answer",
    [
        "NotesController in store.go renders the notes with a template on the server.",
        "store.go contains the relevant code for listing the notes in the application.",
        "See store.go for details about how the list is produced and displayed for the user.",
        "store.go: TODO explain this part later",
        "ListNotes calls check_permission before the query runs on the database.",
    ],
)
def test_empty_or_invented_answers_are_rejected(answer: str) -> None:
    grounding = Grounding.from_files(GO, [GO[0]["path"]])
    assert grounding_issues(answer, "How are the notes listed?", grounding)


# -- /run after a free answer ----------------------------------------------------------------------


def test_senior_after_a_free_answer_means_that_answer(
    repo: Path,  # noqa: F811
    agents: Path,  # noqa: F811
    ollama,  # noqa: F811
    production_db: Session,
) -> None:
    ollama(grounded_reply(ANSWER))
    log = install_fake_agent(agents, "copilot", [{"say": "Senior answer."}])
    term = Terminal(production_db, repo)
    term.type("Add dark mode")
    term.type("How does calc.py add numbers?")
    out = term.type("/run")
    assert "No senior credit used" in out and "Next:" not in out, out
    # The question is done. An older plan must not start by itself, only when it is named.
    out = term.type("/run copilot")
    assert "No task is ready" in out and "Add dark mode" in out, out
    assert prompts(log) == []
    term.type("/run copilot --senior")
    assert len(prompts(log)) == 1 and "How does calc.py add numbers" in prompts(log)[0]


@pytest.mark.parametrize("works", [True, False])
def test_asking_a_senior_again_never_blocks_the_objective(
    works: bool,
    repo: Path,  # noqa: F811
    agents: Path,  # noqa: F811
    ollama,  # noqa: F811
    production_db: Session,
) -> None:
    ollama(grounded_reply("src/calc.py defines add; sub is missing, so callers get a NameError."))
    turn = {"say": "Senior cause."} if works else {"say": ""}
    fix = {"write": {"src/calc.py": FIXED}}
    log = install_fake_agent(agents, "copilot", [turn, fix])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    cause, fix_it = (term.task(step).id[:8] for step in ("analyze", "fix"))
    assert "No senior credit used" in term.type("/run")
    term.type(f"/run copilot {cause} --senior")
    out = term.type(f"/run copilot {fix_it} --scope src/")
    assert "Changed: src/calc.py" in out, out
    assert ("Senior cause." in prompts(log)[-1]) is works
    # Other steps of the small model may repeat its words. This is about its answer.
    cause = prompts(log)[-1].split("Root Cause Analysis", 1)[1].split("[Describe the")[0]
    assert ("NameError" in cause) is not works


# -- a step done together with the next one --------------------------------------------------


def test_folding_keeps_the_search_for_files_on_the_objective(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    before = find_relevant_files(repo, term.task("fix").description)
    term.type("/run copilot")
    text = term.task("fix").description
    assert "Do this first" in text and text.index("Do this first") < text.index("Objective:")
    assert find_relevant_files(repo, text) == before


# -- what the program tells the user to type -------------------------------------------------


def test_every_agentos_command_in_a_message_exists() -> None:
    import typer

    from app.cli import app as cli

    root = typer.main.get_command(cli)
    source = Path(__file__).resolve().parents[1]
    unknown = set()
    command = re.compile(r"(?:^|[`\"'(:]\s*)agentos ([a-z][a-z-]+)(?: ([a-z][a-z-]+))?")
    for path in [*source.glob("**/*.py"), *(source.parents[1] / "docs" / "cli").glob("*.md")]:
        if "tests" in path.parts:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            for first, second in command.findall(line):
                group = root.commands.get(first)
                known = group is not None and (
                    not second or not hasattr(group, "commands") or second in group.commands
                )
                if not known:
                    unknown.add(f"{path.name}: agentos {first} {second}".strip())
    assert unknown == set()


def test_ollama_gets_no_more_context_than_a_request_may_use() -> None:
    assert OllamaConfig().max_context_tokens <= PaidApiUsageConfig().per_request_max_tokens
