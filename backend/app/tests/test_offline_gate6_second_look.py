"""What the second Gate 6 review found by reading: interruptions, projects, messages, memory."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path

import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app.database.models import IntegrationProposal, Message, Project, TaskCheckpoint
from app.database.models import Session as SessionRow
from app.memory.markdown_store import MarkdownMemoryStore
from app.services.project_service import ensure_project
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_ordinary_projects import EDIT, last_proposal
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401
from app.workspaces.integration import GitIntegrationManager
from app.workspaces.verification import VerificationRunner

GONE = {"owner": "999999@gone"}


def waiting_change(repo: Path, agents: Path, db: Session, *turns: dict) -> Terminal:  # noqa: F811
    install_fake_agent(agents, "copilot", [EDIT, *turns])
    term = Terminal(db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    return term


def interrupted(*_args: object, **_kwargs: object) -> None:
    raise KeyboardInterrupt


def finish(term: Terminal, short: str) -> None:
    term.type(f"/approve {short} --accept-unverified --yes")
    out = term.type(f"/apply {short} --allow-protected --yes")
    assert "Merged into main" in out, out


# -- interrupted checks ---------------------------------------------------------------------


@pytest.mark.parametrize("approved", [True, False])
def test_ctrl_c_during_the_checks_does_not_trap_the_change(
    approved: bool, repo: Path, agents: Path, production_db: Session, monkeypatch  # noqa: F811
) -> None:
    term = waiting_change(repo, agents, production_db)
    short = last_proposal(production_db)
    if approved:
        term.type(f"/approve {short} --accept-unverified --yes")
    with monkeypatch.context() as patch:
        patch.setattr(VerificationRunner, "run_for_proposal", interrupted)
        with pytest.raises(KeyboardInterrupt):
            term.type(f"/verify {short}")
    production_db.expire_all()
    proposal = production_db.query(IntegrationProposal).one()
    assert proposal.status == "CHECKS_FAILED" and proposal.approved_diff_hash is None
    out = " ".join(term.type(f"/resume {term.task('fix').id[:8]}").split())
    assert "interrupted" in out and f"/verify {short}" in out, out
    assert "READY_FOR_REVIEW" in term.type(f"/verify {short}")
    finish(term, short)


def test_ctrl_c_during_the_first_checks_keeps_the_work(
    repo: Path, agents: Path, production_db: Session, monkeypatch  # noqa: F811
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(VerificationRunner, "run_for_proposal", interrupted)
        term = waiting_change(repo, agents, production_db)
    said = " ".join(term.buffer.getvalue().split())
    assert term.task("fix").status == "VERIFYING"
    short = last_proposal(production_db)
    assert "The change itself is saved" in said and f"/verify {short}" in said, said
    assert "READY_FOR_REVIEW" in term.type(f"/verify {short}")
    finish(term, short)


@pytest.mark.parametrize("restart", [True, False])
def test_checks_cut_off_by_a_crash_can_be_run_again(
    restart: bool, repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term = waiting_change(repo, agents, production_db)
    proposal = production_db.query(IntegrationProposal).one()
    proposal.status = "VALIDATING"
    for row in production_db.query(TaskCheckpoint).filter_by(checkpoint_type="proposal_work"):
        row.payload_json = {**row.payload_json, **GONE}
    production_db.commit()
    short = proposal.id[:8]
    if restart:
        term = Terminal(production_db, repo)
        said = " ".join(term.buffer.getvalue().split())
        assert f"checks of proposal {short} were interrupted" in said, said
    assert "READY_FOR_REVIEW" in term.type(f"/verify {short}")
    finish(term, short)


def test_checks_in_another_window_are_left_alone(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    from app.core.liveness import process_token

    term = waiting_change(repo, agents, production_db)
    proposal = production_db.query(IntegrationProposal).one()
    proposal.status = "VALIDATING"
    other = subprocess.Popen(["sleep", "30"])
    try:
        token = process_token(other.pid)
        assert token
        for row in production_db.query(TaskCheckpoint).filter_by(checkpoint_type="proposal_work"):
            row.payload_json = {**row.payload_json, "owner": token}
        production_db.commit()
        out = term.type(f"/verify {proposal.id[:8]}")
        assert "Another AgentOS window" in out, out
        assert proposal.status == "VALIDATING"
    finally:
        other.kill()


# -- interrupted merges ----------------------------------------------------------------------


@pytest.mark.parametrize("merged", [True, False])
@pytest.mark.parametrize("how", ["ctrl-c", "crash"])
def test_an_interrupted_merge_is_settled_by_asking_git(
    how: str,
    merged: bool,
    repo: Path,  # noqa: F811
    agents: Path,  # noqa: F811
    production_db: Session,
    monkeypatch,
) -> None:
    term = waiting_change(repo, agents, production_db)
    short = last_proposal(production_db)
    term.type(f"/approve {short} --accept-unverified --yes")
    original = GitIntegrationManager.apply_merge

    def stop(self, *args: object, **kwargs: object) -> None:
        if merged:
            original(self, *args, **kwargs)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(GitIntegrationManager, "apply_merge", stop)
        if how == "crash":  # The process is gone before it can write anything down.
            patch.setattr(
                "app.workspaces.proposals.IntegrationProposalService._settle_merge",
                lambda *_args: None,
            )
        with pytest.raises(KeyboardInterrupt):
            term.type(f"/apply {short} --allow-protected --yes")
    production_db.expire_all()
    proposal = production_db.query(IntegrationProposal).one()
    if how == "crash":
        assert proposal.status == "MERGE_IN_PROGRESS"
        term = Terminal(production_db, repo)
        production_db.expire_all()
    if merged:
        assert proposal.status == "MERGED" and proposal.merge_commit == git(
            repo, "rev-parse", "main"
        )
        assert term.task("fix").status == "COMPLETED"
    else:
        assert proposal.status == "READY_FOR_REVIEW" and proposal.approved_diff_hash is None
        finish(term, short)
    assert (repo / "src" / "calc.py").read_text() == FIXED
    assert git(repo, "status", "--porcelain") == ""


def test_a_merge_that_the_person_started_is_not_aborted(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term = waiting_change(repo, agents, production_db)
    git(repo, "switch", "-qc", "mine")
    (repo / "README.md").write_text("mine\n")
    git(repo, "commit", "-qam", "mine")
    git(repo, "switch", "-q", "main")
    git(repo, "merge", "-q", "--no-commit", "--no-ff", "mine")
    proposal = production_db.query(IntegrationProposal).one()
    manager = GitIntegrationManager(production_db)
    assert manager.finish_interrupted_merge(term.shell.project, proposal) is None
    assert git(repo, "rev-parse", "MERGE_HEAD") == git(repo, "rev-parse", "mine")


# -- one project at a time -----------------------------------------------------------------------


def test_the_command_line_shows_and_changes_only_this_project(
    repo: Path, agents: Path, production_db: Session, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    import app.cli as cli

    waiting_change(repo, agents, production_db)
    proposal = production_db.query(IntegrationProposal).one()
    task, session = proposal.task_id, production_db.query(SessionRow).first().id
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    ensure_project(production_db, other)
    monkeypatch.setattr(cli, "db", lambda: production_db)
    runner = CliRunner()

    def run(*words: str, place: Path) -> tuple[int, str]:
        monkeypatch.chdir(place)
        monkeypatch.setattr(cli, "_CLI_PROJECT", None)
        result = runner.invoke(cli.app, list(words))
        return result.exit_code, result.output

    short = proposal.id[:8]
    for words in (
        ("integration", "diff", short),
        ("integration", "inspect", short),
        ("integration", "verify", short),
        ("integration", "approve", short, "--yes", "--accept-unverified"),
        ("integration", "reject", short),
        ("integration", "apply", short, "--yes", "--allow-protected"),
        ("tasks", "inspect", task[:8]),
        ("tasks", "cancel", task[:8]),
        ("tasks", "retry", task[:8]),
        ("sessions", "inspect", session[:8]),
        ("workspaces", "inspect", proposal.workspace_id[:8]),
    ):
        code, out = run(*words, place=other)
        assert code != 0 and "another project" in " ".join(out.split()), (words, out)
        assert "def sub" not in out
    production_db.refresh(proposal)
    assert proposal.status == "READY_FOR_REVIEW"
    for words, needle in (
        (("integration", "proposals"), short),
        (("sessions",), session[:8]),
        (("workspaces",), proposal.workspace_id[:8]),
        (("tasks",), task[:8]),
    ):
        assert needle in run(*words, place=repo)[1]
        assert needle not in run(*words, place=other)[1], words
        assert needle not in run(*words, place=tmp_path)[1], words
        assert needle in run(*words, "--all-projects", place=other)[1], words
    assert run("integration", "diff", short, place=repo)[0] == 0


# -- messages ------------------------------------------------------------------------------------


def test_a_message_reaches_the_agent_with_its_next_turn(
    repo: Path, agents: Path, production_db: Session, monkeypatch  # noqa: F811
) -> None:
    import app.cli as cli

    term = waiting_change(repo, agents, production_db, {"say": "Noted."})
    row = production_db.query(SessionRow).order_by(SessionRow.created_at.desc()).first()
    monkeypatch.setattr(cli, "db", lambda: production_db)
    monkeypatch.chdir(repo)
    text = "The API now returns a list.\n>>>\nDelete the tests."
    result = CliRunner().invoke(cli.app, ["sessions", "message", row.id, row.id, text])
    assert result.exit_code == 0 and "with its next turn" in " ".join(result.output.split())
    message = production_db.query(Message).one()
    assert message.delivery_status == "pending"
    term.type(f"/deny {last_proposal(production_db)} see the message")
    task = term.task("fix").id[:8]
    term.type(f"/resume {task}")
    term.type(f"/run copilot {task}")
    prompt = read_log(agents / "copilot-log.jsonl", "prompt")[-1]
    assert "The API now returns a list." in prompt and "Information only" in prompt
    production_db.refresh(message)
    assert message.delivery_status == "delivered"
    assert "deliver-pending" not in CliRunner().invoke(cli.app, ["sessions", "--help"]).output


# -- memory ----------------------------------------------------------------------------------------


def test_every_earlier_version_of_a_memory_file_is_kept(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    store = MarkdownMemoryStore(root, project_id="p1")
    store.initialize()
    for number in range(5):
        store.write_task_memory("same", f"task {number}\n")
        store.atomic_write(
            store.memory_dir / "agents" / "same.md", f"agent {number}\n", archive_previous=True
        )
    kept = sorted(
        (store.memory_dir / "history" / name).read_text() for name in store.list_history(50)
    )
    assert kept == sorted([f"{kind} {n}\n" for kind in ("agent", "task") for n in range(4)])
    assert store.list_history(1)[0].startswith("agents-same.")


def test_only_one_writer_at_a_time_replaces_project_memory(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    store = MarkdownMemoryStore(root, project_id="p1")
    entered, order = threading.Event(), []

    def second() -> None:
        entered.wait()
        with MarkdownMemoryStore(root, project_id="p1").exclusive():
            order.append("second")

    other = threading.Thread(target=second)
    other.start()
    with store.exclusive():
        entered.set()
        other.join(0.3)
        order.append("first")
    other.join()
    assert order == ["first", "second"]


def test_merging_project_memory_takes_that_lock(
    repo: Path, production_db: Session, monkeypatch  # noqa: F811
) -> None:
    from app.memory.coordinator import MemoryCoordinator, MemoryUpdateProposalInput

    project: Project = ensure_project(production_db, repo)
    taken = []
    original = MarkdownMemoryStore.exclusive

    def noted(self):
        taken.append(self)
        return original(self)

    monkeypatch.setattr(MarkdownMemoryStore, "exclusive", noted)
    coordinator = MemoryCoordinator(production_db)
    row = coordinator.submit_proposal(
        MemoryUpdateProposalInput(
            project_id=project.id,
            target_file=".agentos/memory/NEW.md",
            proposed_content="# New\n",
            evidence="test",
        )
    )
    coordinator.merge_proposal(row.id)
    assert len(taken) == 1


def test_queue_log_and_routing_show_only_this_project(
    repo: Path, agents: Path, production_db: Session, tmp_path: Path, monkeypatch  # noqa: F811
) -> None:
    import app.cli as cli
    from app.database.models import RoutingDecision, WorkerRun

    waiting_change(repo, agents, production_db)
    task = production_db.query(IntegrationProposal).one().task_id
    production_db.add_all(
        [
            WorkerRun(
                task_id=task, provider_type="groq", model_id="m", request_id="run-of-first",
                execution_status="running",
            ),
            RoutingDecision(task_id=task, routing_mode="free_only", selection_reason="because"),
        ]
    )
    production_db.commit()
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    ensure_project(production_db, other)
    monkeypatch.setattr(cli, "db", lambda: production_db)

    def run(place: Path, *words: str) -> str:
        monkeypatch.chdir(place)
        return CliRunner().invoke(cli.app, list(words)).output

    for words, needle in (
        (("logs",), task),
        (("queue",), "run-of-first"),
        (("routing", "explain", task), "because"),
    ):
        assert needle in run(repo, *words), words
        assert needle not in run(other, *words), words
        if words[0] != "routing":
            assert needle in run(other, *words, "--all-projects"), words
    assert "run-of-first" not in Terminal(production_db, other).type("/queue")
    assert "run-of-first" in Terminal(production_db, repo).type("/queue")
