"""The person merges a change with Git themselves. Nothing may be lost or wrongly called done."""

# ruff: noqa: F811 - fixtures of other test files are used by name
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import IntegrationProposal, Task, Workspace
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_ordinary_projects import EDIT, last_proposal
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401


def change(repo: Path, agents: Path, db: Session, ask: str, *turns: dict) -> Terminal:
    install_fake_agent(agents, "copilot", list(turns))
    term = Terminal(db, repo)
    term.type(ask)
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    return term


@pytest.fixture
def term(repo: Path, agents: Path, production_db: Session) -> Terminal:
    return change(repo, agents, production_db, "Fix the crash in subtraction in calc.py", EDIT)


def merge(repo: Path, db: Session, *options: str) -> IntegrationProposal:
    proposal = db.query(IntegrationProposal).one()
    git(repo, "merge", "-q", *options, proposal.source_branch)
    return proposal


def said(term: Terminal, command: str) -> str:
    return " ".join(term.type(command).split())


def test_unsaved_edits_in_the_workspace_are_kept(
    term: Terminal,
    repo: Path,
    production_db: Session,
) -> None:
    proposal = merge(repo, production_db)
    folder = Path(
        production_db.query(Workspace).filter_by(id=proposal.workspace_id).one().worktree_path
    )
    (folder / "src" / "calc.py").write_text(FIXED + "# an hour of work\n")
    (folder / "src" / "mine.py").write_text("mine\n")
    out = said(term, f"/verify {proposal.id[:8]}")
    assert "saved nowhere else" in out and "src/mine.py" in out, out
    assert (folder / "src" / "calc.py").read_text().endswith("# an hour of work\n")
    assert (folder / "src" / "mine.py").read_text() == "mine\n"
    assert term.task("fix").status == "VERIFYING"
    git(folder, "checkout", "-q", "--", "src/calc.py")
    (folder / "src" / "mine.py").unlink()
    assert "already in 'main'" in said(term, f"/verify {proposal.id[:8]}")
    assert term.task("fix").status == "COMPLETED" and not folder.exists()


def test_no_caller_can_clean_up_unsaved_edits(
    term: Terminal,
    repo: Path,
    production_db: Session,
) -> None:
    from app.services.workspace_service import WorkspaceService

    proposal = merge(repo, production_db)
    workspace = production_db.get(Workspace, proposal.workspace_id)
    mine = Path(workspace.worktree_path) / "mine.txt"
    mine.write_text("mine")
    with pytest.raises(ValueError, match="unsaved"):
        WorkspaceService(production_db).cleanup_after_merge(workspace, "main")
    assert mine.read_text() == "mine"


def test_a_merge_that_was_undone_is_not_done(
    term: Terminal,
    repo: Path,
    production_db: Session,
) -> None:
    proposal = merge(repo, production_db, "--no-ff", "-m", "merge")
    git(repo, "revert", "-m", "1", "--no-edit", "HEAD")
    out = said(term, f"/verify {proposal.id[:8]}")
    assert "undone or changed since" in out and "/cancel" in out, out
    assert term.task("fix").status == "VERIFYING"
    assert proposal.source_branch in git(repo, "branch")


@pytest.mark.parametrize("gone", [0, 5, 11])
def test_a_deletion_that_was_undone_is_noticed(
    gone: int, repo: Path, agents: Path, production_db: Session
) -> None:
    lines = [f"line_{number} = {number}\n" for number in range(12)]
    (repo / "src" / "calc.py").write_text("".join(lines))
    git(repo, "commit", "-qam", "lines")
    edit = {"write": {"src/calc.py": "".join(lines[:gone] + lines[gone + 1 :])}}
    term = change(repo, agents, production_db, "Fix the crash in calc.py", edit)
    proposal = merge(repo, production_db, "--no-ff", "-m", "merge")
    git(repo, "revert", "-m", "1", "--no-edit", "HEAD")
    out = said(term, f"/verify {proposal.id[:8]}")
    assert "undone or changed since" in out, out


def test_a_merge_driver_that_drops_the_change_is_noticed(
    repo: Path,
    agents: Path,
    production_db: Session,
) -> None:
    (repo / ".gitattributes").write_text("*.py merge=ours\n")
    git(repo, "config", "merge.ours.driver", "true")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "attributes")
    term = change(repo, agents, production_db, "Fix the crash in subtraction in calc.py", EDIT)
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return b + a\n")
    git(repo, "commit", "-qam", "other")
    term.type(f"/verify {last_proposal(production_db)}")
    assert "sub" not in (repo / "src" / "calc.py").read_text()
    assert term.task("fix").status == "VERIFYING"


def test_later_edits_of_the_same_file_do_not_matter(
    term: Terminal,
    repo: Path,
    production_db: Session,
) -> None:
    proposal = merge(repo, production_db)
    text = (repo / "src" / "calc.py").read_text()
    (repo / "src" / "calc.py").write_text(text + "\n\n\n\n\ndef later():\n    return 1\n")
    git(repo, "commit", "-qam", "later")
    index = (repo / ".git" / "index").read_bytes()
    out = said(term, f"/verify {proposal.id[:8]}")
    assert "already in 'main'" in out, out
    assert term.task("fix").status == "COMPLETED"
    assert (repo / ".git" / "index").read_bytes() == index and not git(repo, "status", "--short")


def test_apply_after_a_merge_by_hand_names_the_way_out(
    term: Terminal,
    repo: Path,
    production_db: Session,
) -> None:
    short = last_proposal(production_db)
    term.type(f"/approve {short} --accept-unverified --yes")
    merge(repo, production_db)
    out = said(term, f"/apply {short} --allow-protected --yes")
    assert "already in 'main'" in out and f"/verify {short}" in out, out
    term.type(f"/verify {short}")
    assert term.task("fix").status == "COMPLETED"


def test_the_security_review_still_sees_the_change(
    repo: Path,
    agents: Path,
    production_db: Session,
) -> None:
    review = {"say": "Fine.\nSECURITY: none"}
    ask = "Fix the SQL injection in calc.py"
    term = change(repo, agents, production_db, ask, {"say": "Threats."}, EDIT, review)
    proposal = merge(repo, production_db)
    term.type(f"/verify {proposal.id[:8]}")
    step = production_db.query(Task).filter_by(role_required="security_reviewer").all()[-1]
    out = term.type(f"/run copilot {step.id[:8]}")
    prompts = read_log(agents / "copilot-log.jsonl", "prompt")
    assert len(prompts) == 3 and "+def sub" in prompts[-1], out
