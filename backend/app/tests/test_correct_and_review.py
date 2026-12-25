"""Build, correct, review: a change that is not accepted goes back to the agent that made it."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import IntegrationProposal, Task, VerificationCommandApproval
from app.delegation.quality import TEXT_CRITERION, Grounding, WorkerOutputValidator
from app.services.security_flag import answered, flagged
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.fake_ollama import grounded_reply
from app.tests.test_saving_senior_credit import ollama  # noqa: F401
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401

WRONG = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return b - a\n"


def prompts(log: Path) -> list[str]:
    return read_log(log, "prompt") if log.exists() else []


def proposal_in(text: str) -> str:
    found = re.search(r"Proposal ([0-9a-f]{8})", text)
    assert found is not None, text
    return found.group(1)


def fix_calc(repo: Path, agents: Path, db: Session, *turns: dict):  # noqa: F811
    log = install_fake_agent(agents, "copilot", list(turns))
    term = Terminal(db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    return term, log


# -- corrections ------------------------------------------------------------------------------


def test_a_rejected_change_is_corrected_for_one_more_turn(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term, log = fix_calc(
        repo,
        agents,
        production_db,
        {"write": {"src/calc.py": WRONG}},
        {"write": {"src/calc.py": FIXED}},
    )
    first = proposal_in(term.type("/run copilot --scope src/"))
    task = term.task("fix").id[:8]
    assert "first say what is wrong" in term.type(f"/resume {task}")

    out = term.type(f"/deny {first} sub returns the wrong sign")
    assert f"/resume {task}" in out
    out = term.type(f"/resume {task}")
    assert "sub returns the wrong sign" in out and f"/run {task}" in out
    out = term.type(f"/run copilot {task}")
    second = proposal_in(out)
    assert second != first
    assert len(prompts(log)) == 2
    assert "person who reviewed it says: sub returns the wrong sign" in prompts(log)[1]
    assert "already in this workspace" in prompts(log)[1]

    term.type(f"/approve {second} --accept-unverified --yes")
    assert "Merged into main" in term.type(f"/apply {second} --allow-protected --yes")
    assert (repo / "src" / "calc.py").read_text() == FIXED
    assert git(repo, "status", "--porcelain") == ""
    old = production_db.query(IntegrationProposal).filter(IntegrationProposal.id.startswith(first))
    assert old.one().status == "CANCELLED"


def test_a_failed_check_is_shown_and_corrected(
    repo: Path, agents: Path, production_db: Session, monkeypatch  # noqa: F811
) -> None:
    from app.workspaces import verification

    check = "import sys; sys.path.insert(0, 'src'); import calc; assert calc.sub(5, 3) == 2, 'SIGN'"
    config = {"verification": {"tests": f'{sys.executable} -c "{check}"'}}
    (repo / ".agentos.json").write_text(json.dumps(config))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "checks")
    term, log = fix_calc(
        repo,
        agents,
        production_db,
        {"write": {"src/calc.py": WRONG}},
        {"write": {"src/calc.py": FIXED}},
    )
    original = verification.VerificationRunner.run_for_proposal

    def approved_by_a_person(self, proposal, **options):
        """Stand in for the person who approves the command at the terminal."""
        from app.tests.test_stage0_2_verification_runner_security import _prompt_with_tty

        options["interactive_tty"] = False
        result = original(self, proposal, **options)
        pending = self.db.query(VerificationCommandApproval).filter_by(status="PENDING")
        for approval in pending.all():
            confirmation = _prompt_with_tty(approval, answer="y")
            self.approval_service.grant_approval(
                approval_id=approval.id,
                approved_by="person",
                confirmation=confirmation,
                actor_type="human_cli",
            )
            result = original(self, proposal, **options)
        return result

    monkeypatch.setattr(verification.VerificationRunner, "run_for_proposal", approved_by_a_person)
    out = term.type("/run copilot --scope src/")
    task = term.task("fix").id[:8]
    assert "AssertionError: SIGN" in out and "exit code 1" in " ".join(out.split()), out
    assert f"/resume {task}" in out
    refused = term.type(f"/approve {proposal_in(out)} --accept-unverified --yes")
    assert "APPROVED" not in refused, "a check that ran and failed cannot be waved through"

    term.type(f"/resume {task}")
    out = term.type(f"/run copilot {task}")
    assert "AssertionError: SIGN" in prompts(log)[1]
    assert "READY_FOR_REVIEW" in out, out
    assert production_db.query(IntegrationProposal).count() == 2


def test_a_correction_works_from_the_command_line(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term, log = fix_calc(
        repo,
        agents,
        production_db,
        {"write": {"src/calc.py": WRONG}},
        {"write": {"src/calc.py": FIXED}},
    )
    first = proposal_in(term.type("/run copilot --scope src/"))
    term.type(f"/deny {first} wrong sign")
    assert term.shell.run_next(agent="copilot", task_text=term.task("fix").id) == 0
    assert "wrong sign" in prompts(log)[1]


def test_a_correction_keeps_the_steps_that_were_already_done(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    turn = {"write": {"src/calc.py": WRONG, "tests/test_calc.py": "def test(): pass\n"}}
    term, _log = fix_calc(
        repo, agents, production_db, turn, {"write": {"src/calc.py": FIXED}}
    )
    out = term.type("/run copilot --scope src/,tests/")
    assert "also covers: Regression Test" in out, out
    term.type(f"/deny {proposal_in(out)} wrong sign")
    task = term.task("fix").id[:8]
    term.type(f"/resume {task}")
    out = term.type(f"/run copilot {task}")
    short = proposal_in(out)
    term.type(f"/approve {short} --accept-unverified --yes")
    term.type(f"/apply {short} --allow-protected --yes")
    assert term.task("verify").status == "COMPLETED"


def test_a_correction_of_the_docs_still_counts_the_tests(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    whole = {"src/calc.py": FIXED, "tests/test_calc.py": "def test(): pass\n", "docs/a.md": "x\n"}
    install_fake_agent(
        agents,
        "copilot",
        [{"say": "Plan."}, {"write": whole}, {"write": {"docs/a.md": "sub(a, b)\n"}}],
    )
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type(f"/deny {proposal_in(term.type('/run copilot --scope src/,tests/,docs/'))} docs")
    task = term.task("impl").id[:8]
    term.type(f"/resume {task}")
    short = proposal_in(term.type(f"/run copilot {task}"))
    term.type(f"/approve {short} --accept-unverified --yes")
    term.type(f"/apply {short} --allow-protected --yes")
    assert {term.task(step).status for step in ("impl", "tests", "docs")} == {"COMPLETED"}


# -- reviews before the merge ------------------------------------------------------------------


def test_a_senior_reviews_the_change_before_it_is_merged(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    log = install_fake_agent(
        agents,
        "copilot",
        [
            {"write": {"src/calc.py": WRONG}, "say": "Done.\nSECURITY: none"},
            {"say": "sub has the wrong sign."},
            {"write": {"src/calc.py": FIXED}, "say": "Corrected.\nSECURITY: none"},
        ],
    )
    term = Terminal(production_db, repo)
    term.type("Rename the helper and tidy up calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    out = term.type("/run copilot --scope src/")
    first = proposal_in(out)
    assert "Or have a senior agent review it first" in out, out
    out = term.type("/run copilot")
    assert "sub has the wrong sign." in out
    assert f"/approve {first}, or /deny {first} <what is wrong>" in " ".join(out.split()), out
    assert "+def sub(a, b):" in prompts(log)[1], "the reviewer must see the waiting change"
    assert "def sub" not in (repo / "src" / "calc.py").read_text()

    term.type(f"/deny {first} see the review: wrong sign")
    task = term.task("refactor").id[:8]
    term.type(f"/resume {task}")
    second = proposal_in(term.type(f"/run copilot {task}"))
    term.type(f"/approve {second} --accept-unverified --yes")
    assert "Merged into main" in term.type(f"/apply {second} --allow-protected --yes")
    assert (repo / "src" / "calc.py").read_text() == FIXED
    root = production_db.query(Task).filter_by(role_required="objective").one()
    assert root.status == "COMPLETED"


def test_approving_warns_about_an_open_security_review(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    turn = {"write": {"src/calc.py": FIXED}, "say": "SECURITY: No check stops visitors."}
    term, _log = fix_calc(repo, agents, production_db, turn, {"say": "Add a check."})
    out = term.type("/run copilot --scope src/")
    review = production_db.query(Task).filter_by(role_required="security_reviewer").one()
    assert f"/run {review.id[:8]}" in out, out
    out = term.type(f"/approve {proposal_in(out)} --accept-unverified --yes")
    assert "security review of this change has not been done" in " ".join(out.split())
    assert "Add a check." in term.type(f"/run copilot {review.id[:8]}")


def test_security_work_is_reviewed_before_the_merge(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    log = install_fake_agent(
        agents,
        "copilot",
        [{"say": "Threats."}, {"write": {"src/calc.py": FIXED}}, {"say": "Safe."}],
    )
    term = Terminal(production_db, repo)
    term.type("Fix the SQL injection in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    assert "Safe." in term.type("/run copilot")
    assert "+def sub(a, b):" in prompts(log)[2]
    assert production_db.query(IntegrationProposal).one().status == "READY_FOR_REVIEW"


# -- the line about security ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "SECURITY: No check stops visitors from reading notes",
        "SECURITY: No authorization check protects /admin",
        "SECURITY: Not validating the path lets a client read any file",
        "SECURITY: Nothing checks who calls this",
        "SECURITY: no risk assessment is done on uploads",
        "SECURITY: None, but the token is now written to the log",
        "Security: anyone can call it",
        "SECURITY - anyone can call it",
        "1. SECURITY: tokens are logged",
        "## Security\n\nTokens are logged now.",
    ],
)
def test_warnings_are_never_dropped(line: str) -> None:
    assert flagged(f"Done.\n{line}")


@pytest.mark.parametrize(
    "line",
    [
        "SECURITY: none",
        "**Security:** None.",
        "SECURITY: None - only documentation changed",
        "SECURITY: This change does not affect security",
        "SECURITY: No security impact.",
        "- SECURITY: `n/a`",
    ],
)
def test_an_all_clear_adds_no_review(line: str) -> None:
    assert flagged(line) is None and answered(line)


def test_quoted_code_is_not_the_agents_own_statement() -> None:
    text = "I kept this:\n```python\n# SECURITY: check the owner here\n```\nSECURITY: none"
    assert flagged(text) is None


def test_a_missing_line_is_pointed_out(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term, _log = fix_calc(repo, agents, production_db, {"write": {"src/calc.py": FIXED}})
    out = " ".join(term.type("/run copilot --scope src/").split())
    assert "did not say whether this affects security" in out


def test_a_flagged_answer_to_a_question_adds_no_step(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    say = "add returns a + b.\nSECURITY: anyone can call it"
    install_fake_agent(agents, "copilot", [{"say": say}])
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    assert "affects security: anyone can call it" in term.type("/run copilot")
    assert production_db.query(Task).filter_by(role_required="security_reviewer").count() == 0


# -- free answers that miss the question -----------------------------------------------------


def test_an_answer_to_another_question_goes_to_a_senior(
    repo: Path,  # noqa: F811
    agents: Path,  # noqa: F811
    ollama,  # noqa: F811
    production_db: Session,
) -> None:
    server = ollama(grounded_reply("src/calc.py defines add, which returns the sum of both."))
    server.on_topic = False
    install_fake_agent(agents, "copilot", [{"say": "Senior answer."}])
    term = Terminal(production_db, repo)
    term.type("What happens when calc.py gets text instead of numbers?")
    out = term.type("/run copilot")
    assert "about something else" in out and "Senior answer." in out, out
    assert server.compared[0]["question"].startswith("What happens when")


# -- finding the way back --------------------------------------------------------------------


def test_run_names_what_stopped_or_waits(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    turns = [{"say": "I changed nothing."}, {"write": {"src/calc.py": FIXED}}]
    term, _log = fix_calc(repo, agents, production_db, *turns)
    term.type("/run copilot --scope src/")
    task = term.task("fix").id[:8]
    said = " ".join(term.type("/run copilot").split())
    assert "is FAILED: The agent changed no files" in said, "with the reason"
    assert f"nothing to review. Continue it with /resume {task}" in said
    term.type(f"/resume {task}")
    short = proposal_in(term.type("/run copilot"))
    assert f"waits for your decision: /diff {short}" in term.type("/run copilot")


def test_senior_with_a_scope_means_the_next_change(
    repo: Path,  # noqa: F811
    agents: Path,  # noqa: F811
    ollama,  # noqa: F811
    production_db: Session,
) -> None:
    ollama(grounded_reply("src/calc.py defines add; sub is missing, so callers get a NameError."))
    term, log = fix_calc(repo, agents, production_db, {"write": {"src/calc.py": FIXED}})
    assert "Changed: src/calc.py" in term.type("/run copilot --senior --scope src/")
    assert len(prompts(log)) == 1


def test_an_objective_without_its_change_is_not_completed(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term, _log = fix_calc(repo, agents, production_db)
    for step in ("fix", "verify"):
        term.type(f"/cancel {term.task(step).id[:8]}")
    term.shell.orchestrator.workflows.sync_objective(term.task("fix"))
    root = production_db.query(Task).filter_by(role_required="objective").one()
    assert root.status == "CANCELLED"


@pytest.mark.parametrize("reply", ['{"result": "%s"}', '{"answer": ["%s"]}', "%s"])
def test_a_reply_in_the_wrong_shape_is_refused(reply: str) -> None:
    text = "src/calc.py defines add, which returns the sum of both arguments."
    result = WorkerOutputValidator().validate(
        reply % text,
        acceptance_criteria=[TEXT_CRITERION],
        objective="How does calc add?",
        grounding=Grounding.from_files(
            [{"path": "src/calc.py", "excerpt": "def add(a, b): return a + b"}], ["src/calc.py"]
        ),
    )
    assert result.passed is False
    assert "The reply has no 'answer', which was asked for." in result.issues


# -- fifth round: what a person needs to know ------------------------------------------------


def test_a_corrected_change_is_named_as_not_reviewed(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    log = install_fake_agent(
        agents,
        "copilot",
        [
            {"say": "Threats."},
            {"write": {"src/calc.py": WRONG}},
            {"say": "The sign is wrong, and nothing checks the type."},
            {"write": {"src/calc.py": FIXED}},
            {"say": "Good now."},
        ],
    )
    term = Terminal(production_db, repo)
    term.type("Fix the SQL injection in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    first = proposal_in(term.type("/run copilot --scope src/"))
    term.type("/run copilot")
    review = production_db.query(Task).filter_by(role_required="security_reviewer").one()
    term.type(f"/deny {first}")
    task = term.task("impl").id[:8]
    term.type(f"/resume {task}")
    second = proposal_in(term.type(f"/run copilot {task}"))
    assert "nothing checks the type" in prompts(log)[3], "the agent must see what the review found"

    out = " ".join(term.type(f"/approve {second} --accept-unverified --yes").split())
    assert "not the version that the security review saw" in out
    assert f"For a new review: /run --senior {review.id[:8]}" in out
    assert "Good now." in term.type(f"/run copilot --senior {review.id[:8]}")
    assert "+    return a - b" in prompts(log)[4]
    from app.services.review_state import review_notice

    proposal = production_db.query(IntegrationProposal).filter_by(status="APPROVED").one()
    assert review_notice(production_db, proposal) is None


def test_a_review_can_start_before_tests_and_docs_are_written(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    turn = {"write": {"src/calc.py": FIXED}, "say": "SECURITY: strangers can call it"}
    install_fake_agent(agents, "copilot", [{"say": "Plan."}, turn, {"say": "Reviewed."}])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    short = proposal_in(term.type("/run copilot --scope src/"))
    out = " ".join(term.type(f"/approve {short} --accept-unverified --yes").split())
    command = re.search(r"before the merge: (/run [0-9a-f]{8})", out)
    assert command is not None, out
    assert "Reviewed." in term.type(command.group(1).replace("/run", "/run copilot"))


def test_an_id_without_a_digit_is_no_agent(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    """A task was called acecdfdf, and /run took that for the name of an agent."""
    term, _log = fix_calc(repo, agents, production_db, {"write": {"src/calc.py": FIXED}})
    old, new = term.task("fix"), "acecdfdf-0000-4000-8000-000000000000"
    twin = Task(id=new, project_id=old.project_id, name="Another", role_required="maker",
                description="d", status="COMPLETED")  # fmt: skip
    production_db.add(twin)
    production_db.commit()
    assert "Unknown coding agent" not in term.type("/run copilot acecdfdf")
    assert "Unknown coding agent 'cafe'" in term.type("/run copilot cafe")
    assert "Unknown coding agent 'cursor'" in term.type("/run cursor")


def test_a_check_that_waits_for_a_person_costs_no_turn(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    config = {"verification": {"tests": f"{sys.executable} -c pass"}}
    (repo / ".agentos.json").write_text(json.dumps(config))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "checks")
    term, log = fix_calc(repo, agents, production_db, {"write": {"src/calc.py": FIXED}})
    task = term.task("fix")
    code = term.shell.run_next(agent="copilot", task_text=task.id, scope="src/")
    assert code == 1, "a script must see that the change is not ready"
    out = " ".join(term.type(f"/resume {task.id[:8]}").split())
    assert "CHECKS_NOT_RUN" in out and "/verify" in out, out
    assert len(prompts(log)) == 1
    assert term.task("fix").status == "VERIFYING"


def test_a_change_that_waits_for_review_is_a_success_for_scripts(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term, _log = fix_calc(repo, agents, production_db, {"write": {"src/calc.py": FIXED}})
    assert term.shell.run_next(agent="copilot", task_text=term.task("fix").id, scope="src/") == 0


def test_a_correction_without_a_change_is_named(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term, _log = fix_calc(
        repo, agents, production_db, {"write": {"src/calc.py": WRONG}}, {"say": "It is fine."}
    )
    term.type(f"/deny {proposal_in(term.type('/run copilot --scope src/'))} wrong sign")
    task = term.task("fix").id[:8]
    assert f"was not accepted. To have it corrected: /resume {task}" in term.type("/run copilot")
    term.type(f"/resume {task}")
    assert "The agent corrected nothing" in term.type(f"/run copilot {task}")


@pytest.mark.parametrize("both", [True, False])
def test_a_change_that_conflicts_with_main_can_be_corrected(
    both: bool, repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    mine = "def add(a, b):\n    return int(a) + int(b)\n"
    theirs = "def add(a, b):\n    return float(a) + float(b)\n"
    merged = "def add(a, b):\n    return float(a) + float(b)  # also int\n"
    turns = [{"write": {"src/calc.py": mine, "src/new.py": "x = 1\n"}}]
    turns.append({"write": {"src/calc.py": merged}} if both else {"say": "Nothing to do."})
    term, log = fix_calc(repo, agents, production_db, *turns)
    first = proposal_in(term.type("/run copilot --scope src/"))
    (repo / "src" / "calc.py").write_text(theirs)
    git(repo, "commit", "-qam", "theirs")
    assert "conflict" in term.type(f"/verify {first}")
    task = term.task("fix").id[:8]
    term.type(f"/resume {task}")
    out = term.type(f"/run copilot {task}")
    assert "between <<<<<<< and >>>>>>>: src/calc.py" in prompts(log)[1]
    if not both:
        assert "conflict marks" in out and term.task("fix").status == "FAILED", out
        return
    second = proposal_in(out)
    term.type(f"/approve {second} --accept-unverified --yes")
    assert "Merged into main" in term.type(f"/apply {second} --allow-protected --yes")
    assert (repo / "src" / "calc.py").read_text() == merged
    assert (repo / "src" / "new.py").read_text() == "x = 1\n"
    assert git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize(
    "verdict, accepted", [(True, True), ("yes", True), ("no", False), (None, False)]
)
def test_only_a_clear_yes_accepts_a_free_answer(
    verdict: object,
    accepted: bool,
    repo: Path,  # noqa: F811
    agents: Path,  # noqa: F811
    ollama,  # noqa: F811
    production_db: Session,
) -> None:
    server = ollama(grounded_reply("src/calc.py defines add, which returns the sum of both."))
    server.on_topic = verdict
    install_fake_agent(agents, "copilot", [{"say": "Senior answer."}])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    assert ("No senior credit used" in term.type("/run copilot")) is accepted


@pytest.mark.parametrize(
    "line, warns",
    [
        ("SECURITY (high): tokens are logged", True),
        ("Security considerations: tokens are logged", True),
        ("SECURITY: none. The admin password check was removed", True),
        ("SECURITY: none. Only a comment changed.", False),
        ("SECURITY: unaffected", False),
    ],
)
def test_more_ways_to_write_the_security_line(line: str, warns: bool) -> None:
    assert bool(flagged(line)) is warns and answered(line)


# -- sixth round: following only what is printed ---------------------------------------------------


def test_a_conflict_after_the_approval_leads_back_to_a_merge(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    merged = "def add(a, b):\n    return float(int(a) + int(b))\n"
    term, _log = fix_calc(
        repo,
        agents,
        production_db,
        {"write": {"src/calc.py": "def add(a, b):\n    return int(a) + int(b)\n"}},
        {"write": {"src/calc.py": merged}},
    )
    first = proposal_in(term.type("/run copilot --scope src/"))
    term.type(f"/approve {first} --accept-unverified --yes")
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return float(a) + float(b)\n")
    git(repo, "commit", "-qam", "theirs")
    out = " ".join(term.type(f"/apply {first} --allow-protected --yes").split())
    assert "main changed in the same places (src/calc.py)" in out and "graft" not in out, out
    old = production_db.query(IntegrationProposal).one()
    assert old.approved_diff_hash is None, "an approval must not survive the conflict"
    resume = re.search(r"/resume [0-9a-f]{8}", out)
    assert resume is not None
    run = re.search(r"/run [0-9a-f]{8}", term.type(resume.group()))
    assert run is not None
    second = proposal_in(term.type(run.group().replace("/run", "/run copilot")))
    term.type(f"/approve {second} --accept-unverified --yes")
    assert "Merged into main" in term.type(f"/apply {second} --allow-protected --yes")
    assert (repo / "src" / "calc.py").read_text() == merged


def test_verify_offers_the_way_out_of_a_conflict(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term, _log = fix_calc(repo, agents, production_db, {"write": {"src/calc.py": FIXED}})
    short = proposal_in(term.type("/run copilot --scope src/"))
    git(repo, "rm", "-q", "src/calc.py")
    git(repo, "commit", "-qm", "gone")
    out = " ".join(term.type(f"/verify {short}").split())
    assert "merge conflicts: ['src/calc.py']" in out and "/resume" in out, out


def test_the_command_line_explains_a_waiting_change(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term, log = fix_calc(repo, agents, production_db, {"write": {"src/calc.py": FIXED}})
    short = proposal_in(term.type("/run copilot --scope src/"))
    term.buffer.truncate(0)
    assert term.shell.run_next(agent="copilot", task_text=term.task("fix").id) == 2
    out = " ".join(term.buffer.getvalue().split())
    assert "WAITS_FOR_REVIEW" in out and f"agentos integration reject {short}" in out, out
    assert len(prompts(log)) == 1


def test_tests_written_after_the_review_are_named_as_not_covered(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    install_fake_agent(
        agents,
        "copilot",
        [
            {"say": "Plan."},
            {"write": {"src/calc.py": FIXED}},
            {"say": "Fine."},
            {"write": {"tests/test_calc.py": "def test(): pass\n"}},
            {"say": "The test checks nothing."},
        ],
    )
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    first = proposal_in(term.type("/run copilot --scope src/"))
    assert "Fine." in term.type("/run copilot")
    term.type(f"/approve {first} --accept-unverified --yes")
    term.type(f"/apply {first} --allow-protected --yes")
    tests = term.task("tests").id[:8]
    second = proposal_in(term.type(f"/run copilot {tests} --scope tests/"))
    out = " ".join(term.type(f"/approve {second} --accept-unverified --yes").split())
    again = re.search(r"did not cover this change. For a review of it: (/run --senior \w{8})", out)
    assert again is not None, out
    assert "checks nothing" in term.type(again.group(1).replace("/run", "/run copilot"))


def test_none_followed_by_a_confession_is_a_warning() -> None:
    assert flagged("SECURITY: none. The admin check was removed")
    assert flagged("SECURITY: none. Only a comment was removed.") is None


def test_a_code_review_does_not_silence_an_open_security_review(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    from app.services.security_flag import require_security_review

    install_fake_agent(
        agents,
        "copilot",
        [{"write": {"src/calc.py": FIXED}}, {"say": "Fine."}, {"say": "Safe."}],
    )
    term = Terminal(production_db, repo)
    term.type("Rename the helper and tidy up calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    short = proposal_in(term.type("/run copilot --scope src/"))
    assert "Fine." in term.type("/run copilot")
    review = require_security_review(production_db, term.task("refactor"), "strangers can call it")
    assert review is not None
    out = " ".join(term.type(f"/approve {short} --accept-unverified --yes").split())
    assert "security review of this change has not been done" in out and review.id[:8] in out


def test_a_binary_file_in_conflict_is_described_truthfully() -> None:
    from app.services.coding_run_service import _correction_text

    text = _correction_text({"said_by": "checks", "reason": "x", "replaced": ["a.png"]}, None)
    assert "without your change: a.png" in text and "<<<<<<<" not in text


def test_a_failed_security_review_is_still_missing(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    turn = {"write": {"src/calc.py": FIXED}, "say": "SECURITY: strangers can call it"}
    term, _log = fix_calc(repo, agents, production_db, turn, {"say": ""})
    short = proposal_in(term.type("/run copilot --scope src/"))
    review = production_db.query(Task).filter_by(role_required="security_reviewer").one()
    term.type(f"/run copilot {review.id[:8]}")
    production_db.refresh(review)
    assert review.status == "FAILED"
    out = " ".join(term.type(f"/approve {short} --accept-unverified --yes").split())
    assert f"has not been done. To do it before the merge: /resume {review.id[:8]}" in out, out
