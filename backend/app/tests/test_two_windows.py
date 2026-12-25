# ruff: noqa: F811 - fixtures of other test files are used by name
"""Two real windows on one project: whoever acts has to see what the other one did."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.core.liveness import process_token
from app.database.models import FileOwnership, Provider, ProviderTurn, Task, TaskCheckpoint
from app.database.models import Session as SessionRow
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_ordinary_projects import EDIT
from app.tests.test_workflow_end_to_end import Terminal, agents, git, repo  # noqa: F401
from app.tests.windows import Window

FIX = "Fix the crash in subtraction in calc.py"
BROKEN = {"say": "I changed nothing, because the build tool is not installed here."}


@pytest.fixture
def window(production_db: Session, repo: Path, agents: Path) -> Iterator[Callable[..., Window]]:
    opened: list[Window] = []
    database = Path(str(production_db.get_bind().url.database))  # type: ignore[union-attr]

    def open_one(**more: bool) -> Window:
        opened.append(Window(database, repo, **more))
        return opened[-1]

    yield open_one
    for one in opened:
        one.close()


def step(db: Session, name: str) -> Task:
    db.commit()
    db.expire_all()
    found = db.query(Task).filter(Task.name.contains(f":{name}]")).order_by(Task.created_at)
    return found.all()[-1]


def runs_elsewhere(db: Session, task: Task) -> None:
    """As if a window that lives had this step: here it is the process that started the tests."""
    db.query(Task).filter_by(id=task.id).update({"status": "RUNNING"})
    db.add(
        TaskCheckpoint(
            task_id=task.id,
            checkpoint_type="coding_run_started",
            payload_json={"owner": process_token(os.getppid())},
        )
    )
    db.commit()


def wait_for(path: Path, seconds: float = 20.0) -> None:
    until = time.monotonic() + seconds
    while not path.exists():
        assert time.monotonic() < until, "the agent has not begun"
        time.sleep(0.03)


def test_the_same_step_in_two_windows_gets_one_agent(
    window: Callable[..., Window], agents: Path, production_db: Session
) -> None:
    """Two agents worked in one copy for three seconds, both under the same claim."""
    log = install_fake_agent(agents, "copilot", [BROKEN, *[{**BROKEN, "sleep": 2}] * 9])
    one = window()
    for line in ("/permission AUTO_EDIT", f"/plan {FIX}", "/run copilot --senior --scope src/"):
        one.type(line)
    fix = step(production_db, "fix").id
    other = window()
    other.type("/permission AUTO_EDIT")
    for _round in range(2):
        one.type(f"/resume {fix}")
        before = len(read_log(log, "prompt"))
        for each in (one, other):
            each.send(f"/run copilot {fix} --senior")
        said = [one.read(), other.read()]
        assert len(read_log(log, "prompt")) - before == 1, said
        no = ("RESOURCES_BUSY", "SCOPE_IN_USE", "TASK_NOT_READY", "OWNERSHIP_SESSION_MISMATCH")
        refused = [text for text in said if any(code in text for code in no)]
        assert len(refused) == 1 and "RAISED" not in " ".join(said), said
        assert "CalledProcessError" not in " ".join(said) and "sqlite3" not in " ".join(said)
    states = {row.status for row in production_db.query(SessionRow)}
    assert not states & {"created", "running"}, "nobody counts as busy who never began"


def test_two_windows_begin_a_step_for_the_first_time(
    window: Callable[..., Window], agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [{**EDIT, "sleep": 2}] * 9)
    one, other = window(), window()
    for each in (one, other):
        each.type("/permission AUTO_EDIT")
    one.type(f"/plan {FIX}")
    for each in (one, other):
        each.send("/run copilot --senior --scope src/")
    said = " ".join([one.read(), other.read()])
    assert len(read_log(log, "prompt")) == 1, said
    assert "CalledProcessError" not in said and "IntegrityError" not in said, said


@pytest.mark.parametrize("guided", [False, True])
def test_an_older_window_sees_what_has_happened_since(
    guided: bool, window: Callable[..., Window], agents: Path, production_db: Session
) -> None:
    """It said "try the failed step again" about a step that was long merged, and undid it."""
    install_fake_agent(agents, "copilot", [BROKEN, *[EDIT] * 6])
    old = window(guided=guided)
    old.type("/permission AUTO_EDIT")
    old.type(f"/plan {FIX}")
    old.type("/run copilot --senior --scope src/")
    fix, check = step(production_db, "fix"), step(production_db, "verify")
    assert (fix.status, check.status) == ("FAILED", "BLOCKED")
    old.type("/dag")  # It has seen both, and remembers them.
    new = window()
    new.type("/permission AUTO_EDIT")
    new.type(f"/resume {fix.id}")
    # As if the other window had merged it and begun the next step.
    production_db.commit()
    production_db.query(Task).filter_by(id=fix.id).update({"status": "COMPLETED"})
    runs_elsewhere(production_db, check)
    said = old.type(f"/run copilot {check.id}")
    assert "which failed" not in said and "running now" in said, said
    said = old.type(f"/resume {fix.id}")
    assert "is COMPLETED" in said, said
    states = step(production_db, "fix").status, step(production_db, "verify").status
    assert states == ("COMPLETED", "RUNNING"), "nothing was turned back"


def test_switching_off_stops_the_agent_of_another_window(
    window: Callable[..., Window], agents: Path, production_db: Session
) -> None:
    """The person said yes, read "switched off", and the agent worked on to the end."""
    log = install_fake_agent(agents, "copilot", [{"say": "It adds.", "sleep": 25}] * 3)
    planner = window()
    planner.type("How does calc.py add numbers?")
    planner.type("/dag")
    runner = window()
    runner.send("/run copilot")
    wait_for(Path(f"{log}.sleeping"))
    begun = time.monotonic()
    said = planner.type("/agents off copilot")
    assert "is switched off" in said and "was stopped" in said, said
    after = runner.read()
    assert time.monotonic() - begun < 15, "it did not wait for the end"
    assert "copilot was switched off" in after and "It adds." not in after, after
    production_db.expire_all()
    assert "completed" not in {row.status for row in production_db.query(ProviderTurn)}


def test_a_window_that_dies_before_the_run_keeps_nothing(
    window: Callable[..., Window], agents: Path, repo: Path, production_db: Session
) -> None:
    from app.database.models import Project

    log = install_fake_agent(agents, "copilot", [{**EDIT, "sleep": 20}, EDIT, EDIT])
    one = window()
    one.type("/permission AUTO_EDIT")
    one.type(f"/plan {FIX}")
    one.send("/run copilot --senior --scope src/")
    wait_for(Path(f"{log}.sleeping"))
    one.kill()
    held = production_db.query(FileOwnership).filter_by(status="active").all()
    assert [row.normalized_path for row in held] == ["src/**"]
    # The step never got further than this, as far as the database knows.
    production_db.query(Task).filter_by(id=held[0].task_id).update({"status": "READY"})
    production_db.commit()
    project = production_db.query(Project).one()
    other = Task(project_id=project.id, name="[x:fix] Other", description="d", status="READY",
                 role_required="backend_developer")  # fmt: skip
    production_db.add(other)
    production_db.commit()
    term = Terminal(production_db, repo)
    _progress, service = term.shell._agent_run("copilot", other, False)
    assert service.declare_scope(project, other, ["src/"])
    assert "Freed files that an ended step still held: Apply Minimal Fix" in term.buffer.getvalue()
    production_db.expire_all()
    [row] = production_db.query(FileOwnership).filter_by(status="active")
    assert row.task_id == other.id


@pytest.mark.parametrize("ends", ["paused", "switched off"])
def test_a_step_runs_again_after_its_window_is_gone(
    ends: str, window: Callable[..., Window], agents: Path, production_db: Session
) -> None:
    """Its open session was kept for good. /resume and /run refused every time after that."""
    log = install_fake_agent(agents, "copilot", [{**EDIT, "sleep": 20}, EDIT, EDIT])
    one = window()
    one.type("/permission AUTO_EDIT")
    one.type(f"/plan {FIX}")
    one.send("/run copilot --senior --scope src/")
    wait_for(Path(f"{log}.sleeping"))
    one.kill()  # It cannot tidy up any more.
    fix = step(production_db, "fix")
    production_db.query(Task).filter_by(id=fix.id).update({"status": "PAUSED"})
    production_db.commit()
    other = window()
    other.type("/permission AUTO_EDIT")
    if ends == "switched off":
        assert "is switched off" in other.type("/agents off copilot")
        production_db.query(Provider).update({"enabled": True})
        production_db.commit()
    other.type(f"/resume {fix.id}")
    said = other.type(f"/run copilot {fix.id} --senior")
    assert "OWNERSHIP_SESSION_MISMATCH" not in said and "concurrency" not in said, said
    assert len(read_log(log, "prompt")) == 2, said
    assert step(production_db, "fix").status in {"VERIFYING", "COMPLETED"}, said


def test_an_open_window_brings_back_the_step_of_a_dead_one(
    window: Callable[..., Window], agents: Path, production_db: Session
) -> None:
    """It called the dead step "running now" and advised to cancel it, with all its work."""
    log = install_fake_agent(agents, "copilot", [{**EDIT, "sleep": 20}, EDIT, EDIT])
    one, other = window(), window()
    for each in (one, other):
        each.type("/permission AUTO_EDIT")
    one.type(f"/plan {FIX}")
    one.send("/run copilot --senior --scope src/")
    wait_for(Path(f"{log}.sleeping"))
    fix = step(production_db, "fix")
    assert "running now" in other.type(f"/run copilot {fix.id}"), "as long as it lives"
    one.kill()
    said = other.type(f"/resume {fix.id}")
    assert "was interrupted" in said and "NOTHING_TO_RESUME" not in said, said
    said = other.type(f"/run copilot {fix.id} --senior")
    assert len(read_log(log, "prompt")) == 2, said


def test_a_new_scope_does_not_bring_a_dead_window_back_to_life(
    window: Callable[..., Window], agents: Path, production_db: Session
) -> None:
    """The claim of this window made the open session of the dead one look alive."""
    log = install_fake_agent(agents, "copilot", [{**EDIT, "sleep": 20}, EDIT, EDIT])
    one, other = window(), window()
    for each in (one, other):
        each.type("/permission AUTO_EDIT")
    one.type(f"/plan {FIX}")
    one.send("/run copilot --senior --scope src/")
    wait_for(Path(f"{log}.sleeping"))
    one.kill()
    fix = step(production_db, "fix").id
    for line in (f"/pause {fix}", f"/scope {fix} src/", f"/resume {fix}"):
        other.type(line)
    said = other.type("/run copilot --senior")
    assert "OWNERSHIP_SESSION_MISMATCH" not in said, said
    assert len(read_log(log, "prompt")) == 2, said


def test_two_windows_see_a_provider_for_the_first_time(production_db: Session) -> None:
    import threading

    from app.database.session import create_session_factory
    from app.inference.registry import InferenceModelRegistry
    from app.inference.schemas.model import InferenceHealth

    sessions = create_session_factory(production_db.get_bind())  # type: ignore[arg-type]
    start, wrong = threading.Barrier(4), []

    def look() -> None:
        with sessions() as db:
            health = InferenceHealth(provider_type="ollama", status="OFFLINE", authenticated=False)
            start.wait()
            try:
                InferenceModelRegistry(db).upsert_provider_health(health)
            except Exception as exc:
                wrong.append(repr(exc))

    threads = [threading.Thread(target=look) for _ in range(4)]
    [thread.start() for thread in threads]
    [thread.join(20) for thread in threads]
    assert wrong == [] and production_db.query(Provider).count() == 1



QUESTION = "How does calc.py subtract numbers?"


@pytest.fixture
def projects(production_db: Session, tmp_path: Path) -> Iterator[Callable[[str], Window]]:
    """A window on a project of its own for each name."""
    production_db.commit()
    database = Path(str(production_db.get_bind().url.database))  # type: ignore[union-attr]
    opened: list[Window] = []

    def open_one(name: str) -> Window:
        root = tmp_path / name
        root.mkdir()
        (root / "calc.py").write_text("def sub(a, b):\n    return a + b\n", encoding="utf-8")
        for words in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "start"]):
            git(root, *words)
        opened.append(Window(database, root))
        opened[-1].type(QUESTION)
        return opened[-1]

    yield open_one
    for one in opened:
        one.close()


def test_two_agents_work_at_the_same_time_each_for_its_own_window(
    projects: Callable[[str], Window], agents: Path, production_db: Session
) -> None:
    """The second window was refused for as long as the first agent worked."""
    turn = {"say": "It adds, although it is called sub.", "sleep": 6}
    slow = install_fake_agent(agents, "copilot", [turn] * 2)
    also = install_fake_agent(agents, "agy", [turn] * 2)
    one, other = projects("one"), projects("two")
    one.send("/run copilot")
    wait_for(Path(f"{slow}.sleeping"))
    other.send("/run antigravity")
    wait_for(Path(f"{also}.sleeping"))
    production_db.commit()
    production_db.expire_all()
    running = production_db.query(Task).filter_by(status="RUNNING").count()
    said = [one.read(), other.read()]
    assert running == 2, said
    assert all("RESOURCES_BUSY" not in text for text in said), said


@pytest.mark.parametrize(
    ("others", "just_begun", "free_mb", "refused"),
    [
        (0, 0, 600.0, None),  # The first one may always try, as before.
        (1, 0, 1500.0, None),
        (2, 0, 1500.0, None),
        (3, 0, 9000.0, "at most 3"),
        (1, 0, 900.0, "not enough memory"),
        (1, 0, 1100.0, None),
        (1, 1, 1100.0, "not enough memory"),  # What the other one takes does not show yet.
        (1, 0, None, None),
    ],
)
def test_up_to_three_agents_and_only_while_there_is_memory(
    others: int, just_begun: int, free_mb: float | None, refused: str | None
) -> None:
    from app.core.resources import AdaptiveResourceManager

    said = AdaptiveResourceManager().no_room_beside(others, free_mb=free_mb, just_begun=just_begun)
    assert (said is None) if refused is None else (said is not None and refused in said), said


@pytest.fixture
def busy_elsewhere(production_db: Session) -> Iterator[Callable[..., Task]]:
    """A step that another living process has at work, with the agent named."""
    from app.database.models import Agent, Project

    helpers: list[subprocess.Popen[bytes]] = []

    def one(agent: str) -> Task:
        helpers.append(subprocess.Popen(["/bin/sleep", "60"]))
        project = production_db.query(Project).first()
        assert project is not None
        provider = production_db.query(Provider).filter_by(provider_type=agent).one_or_none()
        if provider is None:
            provider = Provider(provider_type=agent, display_name=agent, enabled=True)
            production_db.add(provider)
        worker = production_db.query(Agent).first()
        if worker is None:
            worker = Agent(logical_role="tester", display_name="Tester")
            production_db.add(worker)
        row = Task(project_id=project.id, name=f"[x:s{len(helpers)}] Other", description="d",
                   status="RUNNING", role_required="code_reviewer")  # fmt: skip
        production_db.add(row)
        production_db.flush()
        session = SessionRow(agent_id=worker.id, provider_id=provider.id, project_id=project.id,
                             task_id=row.id, status="running")  # fmt: skip
        production_db.add(session)
        production_db.flush()
        facts = {"owner": process_token(helpers[-1].pid), "session_id": session.id}
        production_db.add(
            TaskCheckpoint(
                task_id=row.id, checkpoint_type="coding_run_started", payload_json=facts
            )
        )
        production_db.commit()
        return row

    one.helpers = helpers  # type: ignore[attr-defined]
    yield one
    for helper in helpers:
        helper.kill()
        helper.wait(10)


def test_a_step_waits_for_room_and_then_begins_by_itself(
    window: Callable[..., Window], agents: Path, busy_elsewhere: Callable[..., Task],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The third window was refused, and nothing said how to go on."""
    monkeypatch.setenv("PATIENT", "1")
    install_fake_agent(agents, "copilot", [{"say": "It adds."}] * 2)
    one = window()
    one.type("How does calc.py add numbers?")
    for _ in range(3):
        busy_elsewhere("copilot")
    first = busy_elsewhere.helpers[0]  # type: ignore[attr-defined]
    threading.Timer(2.0, lambda: (first.kill(), first.wait(10))).start()
    said = one.type("/run copilot")
    assert "This step begins when there is room" in said and "It adds." in said, said


def test_one_account_can_have_a_session_in_each_window(
    projects: Callable[[str], Window], agents: Path, production_db: Session
) -> None:
    """The cheap agent was busy with three short texts, and a stand-in did the large program."""
    log = install_fake_agent(agents, "copilot", [{"say": "It adds.", "sleep": 5}] * 4)
    one, other = projects("one"), projects("two")
    one.send("/run copilot")
    wait_for(Path(f"{log}.sleeping"))
    other.send("/run")
    said = [one.read(), other.read()]
    assert all("It adds." in text for text in said), said
    assert len(read_log(log, "prompt")) == 2


def test_an_api_model_at_senior_level_takes_no_place_of_a_coding_agent(
    window: Callable[..., Window], agents: Path, busy_elsewhere: Callable[..., Task]
) -> None:
    """It runs no program here, and three of them kept every coding agent out."""
    install_fake_agent(agents, "copilot", [{"say": "It adds."}] * 2)
    one = window()
    one.type("How does calc.py add numbers?")
    for name in ("gemini:a", "gemini:b", "openrouter:c"):
        busy_elsewhere(name)
    assert "It adds." in one.type("/run copilot")


def test_a_free_account_has_its_places_once_for_all_windows(production_db: Session) -> None:
    """Three windows with two places each sent six requests at once to one account."""
    import asyncio
    import sys

    from app.inference.capacity import EACH, Places, places_of

    assert places_of(production_db, "groq") == EACH
    holds = (
        "import sys; from app.inference.capacity import _take_a_place as t;"
        "a = [t('groq', 2), t('groq', 2)]; print(None not in a, t('groq', 2), flush=True);"
        "sys.stdin.read()"
    )
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    other = subprocess.Popen(
        [sys.executable, "-c", holds], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        env=env,
    )  # fmt: skip
    places = Places()

    async def ask() -> tuple[bool, bool, float]:
        full, free = places.is_full(production_db, "groq"), places.is_full(production_db, "gemini")
        begun = time.monotonic()
        asyncio.get_running_loop().call_later(0.6, other.kill)  # However its window ends.
        async with places.turn(production_db, "groq"):
            return full, free, time.monotonic() - begun

    try:
        assert other.stdout is not None and other.stdout.readline().split() == ["True", "None"]
        full, free, waited = asyncio.run(asyncio.wait_for(ask(), 10))
    finally:
        other.kill()
        other.wait(10)
    assert full and not free and waited >= 0.5


def test_the_owner_can_go_back_to_one_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings
    from app.core.resources import AdaptiveResourceManager, ResourceLimits

    monkeypatch.setenv("AGENTOS_CODING_AGENTS", "1")
    get_settings.cache_clear()
    try:
        assert ResourceLimits().max_coding_agents == 1
        said = AdaptiveResourceManager().no_room_beside(1, free_mb=9000.0)
        assert said is not None and "1 coding agent is already running" in said
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_a_fourth_window_hears_which_steps_are_at_work(
    window: Callable[..., Window], agents: Path, production_db: Session
) -> None:
    from app.database.models import Project

    log = install_fake_agent(agents, "copilot", [{"say": "It adds."}] * 3)
    one = window()
    one.type("How does calc.py add numbers?")
    project = production_db.query(Project).first()
    assert project is not None
    helpers = [subprocess.Popen(["/bin/sleep", "60"]) for _ in range(3)]
    try:
        for number, helper in enumerate(helpers):
            row = Task(project_id=project.id, name=f"[x:s{number}] Other", description="d",
                       status="RUNNING", role_required="code_reviewer")  # fmt: skip
            production_db.add(row)
            production_db.flush()
            production_db.add(
                TaskCheckpoint(
                    task_id=row.id,
                    checkpoint_type="coding_run_started",
                    payload_json={"owner": process_token(helper.pid)},
                )
            )
        production_db.commit()
        said = one.type("/run copilot")
        assert "3 coding agents are already running" in said and "at most 3" in said, said
        assert not log.exists() or not read_log(log, "prompt")
        helpers[0].kill()
        helpers[0].wait(10)
        said = one.type("/run copilot")
        assert "It adds." in said, said
    finally:
        for helper in helpers:
            helper.kill()
            helper.wait(10)
