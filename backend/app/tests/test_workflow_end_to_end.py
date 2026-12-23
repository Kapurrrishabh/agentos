"""Plan to merge through the real terminal, with an agent process and nothing injected."""

from __future__ import annotations

import io
import json
import signal
import subprocess
import threading
import time
from pathlib import Path

import pytest
from rich.console import Console
from sqlalchemy.orm import Session

from app.core.liveness import process_token
from app.database.models import (
    FileOwnership,
    IntegrationProposal,
    ProviderTurn,
    Task,
    TaskCheckpoint,
    Workspace,
)
from app.database.models import Session as SessionRow
from app.tests.fake_agent import install_fake_agent, read_log
from app.tui.shell import AgentOSTerminal


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "My Project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (root / "README.md").write_text("Calculator\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "T")
    git(root, "add", ".")
    git(root, "commit", "-qm", "start")
    return root


class Terminal:
    def __init__(self, db: Session, repo: Path) -> None:
        self.buffer = io.StringIO()
        self.db = db
        self.shell = AgentOSTerminal(
            db, project_root=repo, console=Console(file=self.buffer, width=100)
        )

    def type(self, line: str) -> str:
        self.buffer.seek(0)
        self.buffer.truncate()
        self.shell.handle_line(line)
        return self.buffer.getvalue()

    def task(self, step: str) -> Task:
        self.db.expire_all()
        return self.db.query(Task).filter(Task.name.contains(f":{step}]")).one()


@pytest.fixture
def agents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "bin"
    monkeypatch.setenv("AGENTOS_PROVIDER_PATH", str(folder))
    return folder


FIXED = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"


def test_plan_run_review_merge_leaves_a_clean_repository(
    repo: Path, agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(
        agents,
        "copilot",
        [
            {"say": "Plan: add sub() next to add() in src/calc.py."},
            {"write": {"src/calc.py": FIXED}, "say": "Added sub()."},
        ],
    )
    term = Terminal(production_db, repo)
    assert "Plan (" in term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")

    # The design step only reads, so it needs no scope and finishes by itself.
    assert "Done in" in term.type("/run copilot --senior")
    assert term.task("design").status == "COMPLETED"
    first = read_log(log, "argv")[-1]
    assert "--deny-tool=write" in first and "--deny-tool=shell" in first

    out = term.type("/run copilot --senior")
    assert "MISSING_WRITE_SCOPE" in out and "--scope" in out
    assert term.task("impl").status == "PLANNED", "a refused run must not touch the task"

    out = term.type("/run copilot --senior --scope src/")
    assert "Changed: src/calc.py" in out, out
    assert "1,000 tokens" in out
    prompt = read_log(log, "prompt")[-1]
    assert "Plan: add sub() next to add()" in prompt, "the design result must reach the next step"
    assert "src/**" in prompt

    impl = term.task("impl")
    assert impl.status == "VERIFYING"
    proposal = production_db.query(IntegrationProposal).filter_by(task_id=impl.id).one()
    assert proposal.status == "READY_FOR_REVIEW"
    assert (repo / "src" / "calc.py").read_text() != FIXED, "nothing may change before approval"
    turn = production_db.query(ProviderTurn).order_by(ProviderTurn.started_at.desc()).first()
    assert turn is not None and turn.usage_json["tokens"]["total_tokens"] == 1000
    assert turn.usage_json["quota_confidence"] == "OBSERVED"

    short = proposal.id[:8]
    assert "+def sub(a, b):" in term.type(f"/diff {short}")
    assert "No checks have passed" in term.type(f"/approve {short} --yes")
    assert "APPROVED" in term.type(f"/approve {short} --accept-unverified --yes")
    assert "protected" in term.type(f"/apply {short} --yes")
    assert "Merged into main" in term.type(f"/apply --allow-protected {short} --yes")

    assert (repo / "src" / "calc.py").read_text() == FIXED
    assert git(repo, "status", "--porcelain") == ""
    assert not (repo / ".agentos").exists()
    assert not (repo.parent / ".agentos-worktrees").exists()
    assert term.task("impl").status == "COMPLETED"
    worktree = production_db.query(Workspace).filter_by(task_id=impl.id).one()
    assert worktree.status == "cleaned" and not Path(worktree.worktree_path).exists()
    assert worktree.branch_name not in git(repo, "branch", "--list")
    claims = production_db.query(FileOwnership).filter_by(task_id=impl.id, status="active").count()
    assert claims == 0
    # The next step can start from the merged code even though that branch is gone.
    assert {t.id for t in _ready(term)} >= {term.task("tests").id, term.task("docs").id}


def _ready(term: Terminal) -> list[Task]:
    from app.core.dag_scheduler import DAGScheduler

    project = term.shell.project
    assert project is not None
    return DAGScheduler(term.db).get_ready_tasks(project.id)


def test_ask_mode_without_a_terminal_never_starts_an_agent(
    repo: Path, agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [{"say": "plan"}, {"write": {"src/x.py": "1\n"}}])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/run copilot --senior")
    started = len(read_log(log, "prompt"))
    assert "CONFIRMATION_DENIED" in term.type("/run copilot --senior --scope src/")
    assert len(read_log(log, "prompt")) == started
    assert term.task("impl").status == "PLANNED"


def test_change_outside_the_scope_fails_and_is_not_committed(
    repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(
        agents,
        "copilot",
        [
            {"say": "plan"},
            {"write": {"README.md": "hacked\n", "src/calc.py": FIXED}, "say": "ok"},
            {"say": "It was already right."},
        ],
    )
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot --senior")
    out = term.type("/run copilot --senior --scope src/")
    assert "README.md" in out and "scope" in out
    impl = term.task("impl")
    assert impl.status == "FAILED"
    assert production_db.query(IntegrationProposal).count() == 0

    # Trying again must not fail on the same leftovers. The good part of the work is kept.
    term.type(f"/resume {impl.id[:8]}")
    assert "Changed: src/calc.py" in term.type(f"/run copilot --senior {impl.id[:8]}")
    from app.paths import resolve_app_paths

    kept = list(resolve_app_paths().root_dir.rglob("set-aside/**/README.md"))
    assert [path.read_text() for path in kept] == ["hacked\n"]


def test_read_only_step_refuses_disguised_changes(
    repo: Path, agents: Path, production_db: Session
) -> None:
    move = {
        "kind": "move",
        "title": "Read README.md and list files",
        "rawInput": {"path": "README.md", "new_path": "gone.md"},
    }
    secret = {"kind": "read", "title": "Read config", "rawInput": {"path": ".env"}}
    fine = {"kind": "read", "title": "Read code", "rawInput": {"path": "src/calc.py"}}
    calls = [
        {"toolCall": move, "write": ["gone.md", "x"]},
        {"toolCall": secret},
        {"toolCall": fine},
    ]
    log = install_fake_agent(agents, "agy", [{"ask": calls, "say": "Here is the plan."}])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    assert "Done in" in term.type("/run antigravity --senior")
    answers = [entry.get("optionId") for entry in read_log(log, "answer")]
    assert answers == ["no", "no", "go-once"]


def test_failed_run_can_be_resumed_by_session_and_finishes(
    repo: Path, agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(
        agents,
        "copilot",
        [
            {"say": "plan"},
            {"say": "I got halfway.", "stop": "refusal"},
            {"write": {"src/calc.py": FIXED}, "say": "Finished."},
        ],
    )
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot --senior")
    assert "failed" in term.type("/run copilot --senior --scope src/")
    impl = term.task("impl")
    assert impl.status == "FAILED"
    session = (
        production_db.query(SessionRow)
        .filter_by(task_id=impl.id)
        .order_by(SessionRow.created_at.desc())
        .first()
    )
    assert session is not None and session.status == "failed"
    out = term.type(f"/resume {session.id[:8]}")
    assert "Done in" in out, out
    prompt = read_log(log, "prompt")[-1]
    assert "interrupted" in prompt and "I got halfway." in prompt
    assert term.task("impl").status == "VERIFYING"


def test_ctrl_c_stops_the_agent_and_leaves_a_resumable_task(
    repo: Path, agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [{"say": "plan"}, {"sleep": 60}])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot --senior")

    def press() -> None:
        marker = Path(str(log) + ".sleeping")
        deadline = time.monotonic() + 15
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        signal.raise_signal(signal.SIGINT)

    # A shell starts background jobs with Ctrl+C ignored; a terminal does not.
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    started = time.monotonic()
    try:
        threading.Thread(target=press, daemon=True).start()
        out = term.type("/run copilot --senior --scope src/")
    finally:
        signal.signal(signal.SIGINT, previous)
    assert "/resume" in out, out
    assert time.monotonic() - started < 20, "Ctrl+C must not wait for the agent to answer"
    impl = term.task("impl")
    assert impl.status == "INTERRUPTED"
    states = {row.status for row in production_db.query(SessionRow).filter_by(task_id=impl.id)}
    assert states == {"interrupted"}
    assert {t.status for t in production_db.query(ProviderTurn)} == {"completed", "cancelled"}
    running = subprocess.run(["pgrep", "-f", str(log.parent)], capture_output=True, text=True)
    assert running.stdout.strip() == "", "the agent process must not outlive the run"
    assert "READY" in term.type(f"/resume {impl.id[:8]}")


def test_cancel_from_another_window_stops_the_agent(
    repo: Path, agents: Path, production_engine, production_db: Session
) -> None:
    from app.core.dag_scheduler import DAGScheduler
    from app.database.session import create_session_factory

    log = install_fake_agent(agents, "copilot", [{"say": "plan"}, {"sleep": 60}])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot --senior")
    task_id = term.task("impl").id

    def cancel() -> None:
        marker = Path(str(log) + ".sleeping")
        deadline = time.monotonic() + 15
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        with create_session_factory(production_engine)() as other:
            DAGScheduler(other).cancel(task_id)

    thread = threading.Thread(target=cancel, daemon=True)
    thread.start()
    started = time.monotonic()
    out = term.type("/run copilot --senior --scope src/")
    thread.join(timeout=5)
    assert "cancelled from another window" in out, out
    assert time.monotonic() - started < 20
    assert term.task("impl").status == "CANCELLED"
    states = {row.status for row in production_db.query(SessionRow).filter_by(task_id=task_id)}
    assert states == {"cancelled"}


def test_write_step_without_changes_makes_no_empty_proposal(
    repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "copilot", [{"say": "plan"}, {"say": "Looks fine already."}])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot --senior")
    out = term.type("/run copilot --senior --scope src/")
    assert "changed no files" in out and "Looks fine already." in out
    assert production_db.query(IntegrationProposal).count() == 0
    assert term.task("impl").status == "FAILED"


def test_restart_recovers_crashed_work_but_not_another_windows(
    repo: Path, agents: Path, production_db: Session
) -> None:
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    crashed, live = term.task("design"), term.task("impl")
    for task, owner in ((crashed, "999999@long ago"), (live, process_token())):
        task.status = "RUNNING"
        production_db.add(
            TaskCheckpoint(
                task_id=task.id,
                checkpoint_type="coding_run_started",
                payload_json={"owner": owner},
            )
        )
    production_db.commit()
    again = Terminal(production_db, repo)
    assert f"/resume {crashed.id[:8]}" in again.buffer.getvalue()
    assert term.task("design").status == "INTERRUPTED"
    assert term.task("impl").status == "RUNNING"


def test_same_objective_twice_does_not_double_the_work(
    repo: Path, production_db: Session
) -> None:
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    before = production_db.query(Task).count()
    assert "already in progress" in term.type("Add a subtraction function")
    assert production_db.query(Task).count() == before
    term.type("/plan Add a subtraction function --new")
    assert production_db.query(Task).count() == 2 * before


def test_everything_important_is_logged_as_private_json(
    repo: Path, agents: Path, production_db: Session
) -> None:
    from app.paths import resolve_app_paths

    install_fake_agent(agents, "copilot", [{"say": "token ghp_1234567890abcdefghijklmnop"}])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/run copilot --senior")
    path = resolve_app_paths().logs_dir / "agentos.jsonl"
    assert path.stat().st_mode & 0o077 == 0
    text = path.read_text()
    events = {json.loads(line)["event"] for line in text.splitlines()}
    assert {"objective_planned", "coding_run_started", "coding_run_finished"} <= events
    assert "ghp_1234567890" not in text


def test_projects_do_not_mix(tmp_path: Path, repo: Path, production_db: Session) -> None:
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    first = Terminal(production_db, repo)
    first.type("Add a subtraction function")
    second = Terminal(production_db, other)
    assert second.shell.project is None
    task = first.task("map")
    assert "another project" in second.type(f"/cancel {task.id}") or "No plan" in second.type(
        f"/cancel {task.id}"
    )
    assert first.task("map").status == "READY"


def test_database_error_during_a_run_does_not_leave_the_task_running(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.coding_run_service import CodingRunService

    install_fake_agent(agents, "copilot", [{"say": "plan"}])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    original = CodingRunService._set_session

    def clash(self, worker, status, *, provider_session_id=None):
        if provider_session_id is not None:
            existing = SessionRow(
                agent_id="missing", provider_id="missing", project_id="missing", status="created"
            )
            self.db.add(existing)
        original(self, worker, status, provider_session_id=provider_session_id)

    monkeypatch.setattr(CodingRunService, "_set_session", clash)
    out = term.type("/run copilot --senior")
    assert "IntegrityError" in out or "FOREIGN KEY" in out, out
    assert term.task("design").status == "FAILED"


async def test_native_resume_moves_the_provider_conversation_to_the_new_session(
    repo: Path, production_db: Session
) -> None:
    from types import SimpleNamespace

    from app.services.session_service import SessionService
    from app.workforce.manager import WorkforceManager, WorkforceRole

    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    task = term.task("design")
    workforce = WorkforceManager(production_db)

    def session_row() -> SessionRow:
        worker = workforce.create_worker(
            project_id=task.project_id,
            role=WorkforceRole.SENIOR_ARCHITECT,
            provider_type="codex",
            task_id=task.id,
        )
        row = production_db.get(SessionRow, worker.session_id)
        assert row is not None
        return row

    class Backend:
        async def get_capabilities(self):
            return SimpleNamespace(supports_cold_resume=True)

        async def resume_session(self, provider_session_id: str):
            return SimpleNamespace(provider_session_id=provider_session_id, status="running")

    old, new = session_row(), session_row()
    old.provider_session_id = "thread-1"
    production_db.commit()
    record = await SessionService(production_db).continue_session(
        old.id, backend=Backend(), cwd=str(repo), into=new
    )
    assert record.continuation_mode == "native_resume"
    assert record.agentos_session_id == new.id
    assert (old.provider_session_id, new.provider_session_id) == (None, "thread-1")
