# ruff: noqa: F811 - fixtures of other test files are used by name
"""The person switches a provider off, and everybody respects it at once (F-322)."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.core.liveness import process_token
from app.core.switched_off import is_off, switched_off
from app.database.models import Agent, AuditLog, Provider, Task, TaskCheckpoint
from app.database.models import Session as SessionRow
from app.database.session import create_session_factory
from app.routing.switches import UnknownProviderError, at_work, switch
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_api_seniors import no_free_steps, senior  # noqa: F401
from app.tests.test_ordinary_projects import EDIT
from app.tests.test_senior_handover import ANSWER, said, used
from app.tests.test_two_windows import runs_elsewhere
from app.tests.test_workflow_end_to_end import Terminal, agents, git, repo  # noqa: F401

QUESTION = "How does calc.py add numbers?"


def provider(db: Session, name: str, category: str = "coding_agent") -> Provider:
    row = db.query(Provider).filter_by(provider_type=name).one_or_none()
    if row is None:
        row = Provider(provider_type=name, display_name=name.title(), enabled=True,
                       health_status="HEALTHY", authentication_status="AUTHENTICATED",
                       capabilities_json={"category": category}, concurrency_limit=1)  # fmt: skip
        db.add(row)
        db.commit()
    return row


def test_it_is_not_chosen_and_the_others_do_the_work(
    repo: Path, agents: Path, production_db: Session
) -> None:
    off = install_fake_agent(agents, "agy", [ANSWER])
    install_fake_agent(agents, "copilot", [ANSWER])
    provider(production_db, "antigravity")
    term = Terminal(production_db, repo)
    assert "antigravity is switched off" in said(term, "/agents off antigravity")
    assert "switched off by you" in said(term, "/agents")
    term.type(QUESTION)
    assert "It adds both numbers." in said(term, "/run")
    assert used(production_db) == ["copilot"] and not off.exists(), "its program never started"
    kept = production_db.query(AuditLog).filter_by(action="provider_disabled").one()
    assert kept.actor_type == "cli", "nobody sits at this terminal"
    assert kept.metadata_json == {"provider": "antigravity", "at_terminal": False}


def test_naming_it_does_not_get_around_that(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = install_fake_agent(agents, "agy", [ANSWER])
    provider(production_db, "antigravity")
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    switch(production_db, "antigravity", on=False)
    out = said(term, "/run antigravity")
    assert "AGENT_SWITCHED_OFF" in out and "/agents on antigravity" in out
    out = said(term, "/run")
    assert "You have switched off every agent that could do this: antigravity" in out
    assert not log.exists()
    assert "Only a person at a terminal" in said(term, "/agents on antigravity")
    assert is_off(production_db, "antigravity"), "a script that an agent wrote cannot do that"
    with monkeypatch.context() as at_the_keyboard:
        at_the_keyboard.setattr(
            "app.tui.shell.TerminalPromptDriver.is_interactive", lambda _self: True
        )
        assert "is switched on" in said(term, "/agents on antigravity")
    assert "It adds both numbers." in said(term, "/run")


@pytest.mark.parametrize("command", ["/run", "/run antigravity"])
def test_it_can_be_switched_off_after_it_was_chosen(
    command: str,
    repo: Path,
    agents: Path,
    production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The last gate stands right before the agent starts."""
    log = install_fake_agent(agents, "agy", [ANSWER])
    install_fake_agent(agents, "copilot", [ANSWER])
    provider(production_db, "antigravity")
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    choose = term.shell._choose_agent

    def and_then(task: Task, named: str | None) -> tuple:
        chosen = choose(task, named)
        if chosen[0] == "antigravity":
            switch(production_db, "antigravity", on=False)
        return chosen

    monkeypatch.setattr(term.shell, "_choose_agent", and_then)
    out = said(term, command)
    assert not log.exists() or read_log(log, "prompt") == [], "it gets no task"
    if command == "/run":
        assert "It adds both numbers." in out, "another one is chosen"
        return
    assert "AGENT_SWITCHED_OFF" in out, "whoever names it is told, and nobody else is asked"
    assert "It adds both numbers." in said(term, "/run"), "nothing is left locked"


def test_what_it_is_doing_ends_safely_and_another_agent_goes_on(
    repo: Path, agents: Path, production_db: Session
) -> None:
    from app.tests.test_free_team import FIX

    slow = install_fake_agent(agents, "agy", [{**EDIT, "sleep": 30}])
    install_fake_agent(agents, "copilot", [EDIT] * 3)
    provider(production_db, "antigravity")
    term = Terminal(production_db, repo)
    for line in (FIX, "/permission AUTO_EDIT"):
        term.type(line)
    sessions = create_session_factory(production_db.get_bind())  # type: ignore[arg-type]
    stopped: list[str] = []

    def other_window() -> None:
        for _ in range(600):
            if Path(f"{slow}.sleeping").exists():
                break
            time.sleep(0.05)
        with sessions() as db:
            assert [task.status for task in at_work(db, "antigravity")] == ["RUNNING"]
            stopped.extend(task.name for task in switch(db, "antigravity", on=False))

    window = threading.Thread(target=other_window)
    window.start()
    begun = time.monotonic()
    out = said(term, "/run antigravity --scope src/")
    window.join(30)
    assert len(stopped) == 1 and time.monotonic() - begun < 25, "it did not wait for the end"
    assert "antigravity was switched off. What it had done so far is kept." in out, out
    assert "copilot takes over" in out
    assert "is left out until" not in out, "nothing is wrong with its quota"
    states = {row.status for row in production_db.query(SessionRow)}
    assert "running" not in states
    assert used(production_db)[:2] == ["antigravity", "copilot"]


def test_unknown_names_and_repeats(production_db: Session) -> None:
    provider(production_db, "groq", "inference")
    with pytest.raises(UnknownProviderError, match="Known: antigravity, .*groq"):
        switch(production_db, "codx", on=False)
    for _ in range(2):
        assert switch(production_db, "Codex", on=False) == []
    assert is_off(production_db, "codex") and switched_off(production_db) == {"codex"}
    assert production_db.query(AuditLog).filter_by(action="provider_disabled").count() == 1
    row = production_db.query(Provider).filter_by(provider_type="codex").one()
    from app.core.provider_registry import register_installed_agents

    register_installed_agents(production_db, ["codex"])
    production_db.refresh(row)
    assert row.enabled is False, "looking for programs again switches nothing on"


def test_its_quota_is_not_asked_for(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    async def left(self: object) -> None:
        asked.append(type(self).__name__)

    monkeypatch.setattr("app.providers.codex.adapter.CodexSDKProvider.quota_left", left)
    monkeypatch.setattr(
        "app.providers.antigravity.adapter.AntigravityACPProvider.quota_left", left
    )
    provider(production_db, "codex")
    switch(production_db, "codex", on=False)
    term = Terminal(production_db, repo)
    monkeypatch.setattr(term.shell, "_installed", lambda _agent: True)
    term.shell._look_at_quota()
    assert asked == ["AntigravityACPProvider"]


def test_the_command_line_asks_before_it_stops_work(
    production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from app import cli
    from app.database.models import Project

    row = provider(production_db, "codex")
    project = Project(name="p", root_path="/nowhere/p", default_branch="main")
    production_db.add(project)
    production_db.flush()
    task = Task(project_id=project.id, name="[w:x] Repair It", description="d", status="RUNNING",
                role_required="backend_developer")  # fmt: skip
    worker = Agent(logical_role="backend_developer", display_name="Developer")
    production_db.add_all([task, worker])
    production_db.flush()
    production_db.add(
        SessionRow(
            project_id=project.id,
            task_id=task.id,
            provider_id=row.id,
            agent_id=worker.id,
            status="running",
        )
    )
    production_db.commit()
    monkeypatch.setattr(cli, "db", lambda: production_db)

    def run(*words: str, code: int = 0) -> str:
        done = CliRunner().invoke(cli.app, ["providers", *words])
        assert done.exit_code == code, done.output
        return " ".join(done.output.split())

    assert "codex stays on" in run("disable", "codex", code=2)
    assert not is_off(production_db, "codex") and task.status == "RUNNING"
    out = run("disable", "codex", "--yes")
    production_db.refresh(task)
    assert "Stopped: Repair It" in out and task.status == "PAUSED"
    assert "Only a person at a terminal" in run("enable", "codex", code=2)
    assert is_off(production_db, "codex")
    monkeypatch.setattr(
        "app.workspaces.verification_approval._has_interactive_terminal", lambda: True
    )
    assert "can be chosen again" in run("enable", "codex")
    kept = production_db.query(AuditLog).filter_by(action="provider_enabled").one()
    assert kept.actor_type == "human"
    assert "no provider 'codx'" in run("disable", "codx", code=1)


def test_an_api_senior_is_off_with_its_provider(
    senior, repo: Path, agents: Path, production_db: Session
) -> None:
    """``groq:big-70b`` runs on the key of groq. Whoever switches groq off means both."""
    client = senior(ANSWER["say"])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type(QUESTION)
    switch(production_db, "groq", on=False)
    out = said(term, "/run groq:big-70b")
    assert "AGENT_SWITCHED_OFF" in out and "/agents on groq" in out, out
    assert "You have switched off every agent" in said(term, "/run")
    assert client.sent == []


def test_a_free_model_is_passed_over_even_in_the_last_moment(
    senior, production_db: Session
) -> None:
    from app.inference.discovery import build_default_inference_providers
    from app.inference.registry import InferenceModelRegistry
    from app.inference.schemas.request import ChatMessage, RoutingRequirement
    from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError

    client = senior("fine", level=False)
    pool = InferenceWorkerPool(production_db, build_default_inference_providers())
    listed = InferenceModelRegistry(production_db).list_models(provider_type="groq")
    assert [model.model_id for model in listed] == ["big-70b"]
    switch(production_db, "groq", on=False)
    assert InferenceModelRegistry(production_db).list_models(provider_type="groq") == []
    need = RoutingRequirement(task_type="summarization", max_output_tokens=100)
    with pytest.raises(NoEligibleModelError):
        asyncio.run(
            pool.execute_routed(
                requirement=need,
                messages=[ChatMessage(role="user", content="Say something")],
                models=listed,  # Listed before it was switched off.
            )
        )
    assert client.sent == []


@pytest.mark.parametrize("moment", ["while the person is asked", "before the step is running"])
def test_it_gets_nothing_if_it_is_switched_off_on_the_way(
    moment: str,
    repo: Path,
    agents: Path,
    production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gate stood at the beginning only. After an hour at a question, the prompt went out."""
    from app.services.coding_run_service import CodingRunService

    log = install_fake_agent(agents, "agy", [ANSWER])
    install_fake_agent(agents, "copilot", [ANSWER])
    provider(production_db, "antigravity")
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    name = "_waiting_messages" if moment.startswith("while") else "_create_worker"
    real = getattr(CodingRunService, name)

    def and_then(self: CodingRunService, *args: object) -> object:
        found = real(self, *args)
        if self._agent == "antigravity" and not is_off(production_db, "antigravity"):
            switch(production_db, "antigravity", on=False)
        return found

    monkeypatch.setattr(CodingRunService, name, and_then)
    out = said(term, "/run")
    assert not log.exists() or read_log(log, "prompt") == [], out
    assert "antigravity was switched off" in out and "It adds both numbers." in out, out
    assert "running" not in {row.status for row in production_db.query(SessionRow)}


def test_a_request_that_waits_for_its_place_is_not_sent_any_more(
    senior, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three requests ran, three waited, and those went out after "it gets nothing new"."""
    from app.inference.base import InferenceError
    from app.inference.discovery import build_default_inference_providers
    from app.inference.schemas.request import ChatMessage, InferenceRequest
    from app.inference.worker_pool import InferenceWorkerPool

    client = senior("fine", level=False)
    adapters = build_default_inference_providers()
    pool = InferenceWorkerPool(production_db, adapters)
    real = pool.resources.lease_when_free

    async def slowly(*args: object, **more: object) -> object:
        given = await real(*args, **more)
        switch(production_db, "groq", on=False)
        return given

    monkeypatch.setattr(pool.resources, "lease_when_free", slowly)
    request = InferenceRequest(
        model_id="big-70b", messages=[ChatMessage(role="user", content="Say something")]
    )
    with pytest.raises(InferenceError, match="groq was switched off"):
        asyncio.run(
            pool._execute_single(
                adapter=adapters["groq"], request=request, routing_mode="free_only"
            )
        )
    assert client.sent == []
    assert pool._active_counts.get("groq") == 0


def test_nobody_goes_on_while_the_other_window_still_saves(
    repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "copilot", [ANSWER, ANSWER])
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    task = term.shell._next_task(term.shell.project, None)
    provider(production_db, "copilot")
    worker = Agent(logical_role="x", display_name="X")
    production_db.add(worker)
    production_db.flush()
    row = SessionRow(
        project_id=task.project_id,
        task_id=task.id,
        provider_id=provider(production_db, "copilot").id,
        agent_id=worker.id,
        status="running",
    )
    started = TaskCheckpoint(
        task_id=task.id,
        checkpoint_type="coding_run_started",
        payload_json={"owner": process_token(os.getppid())},  # It lives, and it is not this one.
    )
    production_db.add_all([row, started])
    production_db.commit()
    assert "Another window is still busy with this step" in said(term, "/run copilot")
    row.status = "cancelled"
    production_db.commit()
    assert "It adds both numbers." in said(term, "/run copilot")


def test_the_advice_names_what_is_really_off(
    senior, repo: Path, agents: Path, production_db: Session
) -> None:
    """"/agents on groq" reported success and changed nothing: the model itself was off."""
    senior(ANSWER["say"])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type(QUESTION)
    assert "is switched off" in said(term, "/agents off groq:big-70b"), "also before its first use"
    out = said(term, "/run groq:big-70b")
    assert "/agents on groq:big-70b" in out, out
    assert not is_off(production_db, "groq"), "its free models go on"


@pytest.mark.parametrize("name", ["groq", "ollama", "tavily", "copilot"])
def test_a_provider_can_be_off_before_its_first_use(name: str, production_db: Session) -> None:
    assert switch(production_db, name, on=False) == []
    assert is_off(production_db, name)


def test_nobody_asks_a_provider_that_is_off(
    senior, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from app import cli
    from app.inference.discovery import discover_inference_ecosystem
    from app.inference.registry import InferenceModelRegistry
    from app.research.access import SEARCH, ResearchAccess

    client = senior("fine", level=False)
    switch(production_db, "groq", on=False)
    monkeypatch.setattr(cli, "db", lambda: production_db)
    done = CliRunner().invoke(cli.app, ["models", "probe", "big-70b", "--confirm"])
    assert done.exit_code == 2 and "groq is switched off" in " ".join(done.output.split())

    class Never:
        async def health_check(self) -> None:
            raise AssertionError("it was asked")

        async def close(self) -> None:
            return None

    found = asyncio.run(
        discover_inference_ecosystem(
            registry=InferenceModelRegistry(production_db),
            providers={"groq": Never()},  # type: ignore[dict-item]
        )
    )
    assert found["errors"] == {"groq": "switched off by you"} and client.sent == []
    monkeypatch.setattr("app.research.access.approved_models", lambda _db: {("tavily", SEARCH): 1})
    access = ResearchAccess(production_db, credentials=object())  # type: ignore[arg-type]
    assert access.allowed_searches() == ["tavily"]
    switch(production_db, "tavily", on=False)
    assert access.allowed_searches() == []


def test_a_stop_that_does_not_reach_the_step_is_said(
    repo: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.dag_scheduler import DAGScheduler
    from app.database.models import Project

    row = provider(production_db, "codex")
    term = Terminal(production_db, repo)
    term.type("/plan How does calc.py add numbers?")
    project = production_db.query(Project).one()
    task = production_db.query(Task).filter(Task.role_required != "objective").first()
    worker = Agent(logical_role="x", display_name="X")
    production_db.add(worker)
    production_db.flush()
    production_db.add(SessionRow(project_id=project.id, task_id=task.id, provider_id=row.id,
                                 agent_id=worker.id, status="running"))  # fmt: skip
    runs_elsewhere(production_db, task)

    def cannot(_self: object, _key: str) -> None:
        raise ValueError("no")

    monkeypatch.setattr(DAGScheduler, "pause", cannot)
    monkeypatch.setattr("app.tui.shell.TerminalPromptDriver.confirm_ask", lambda *_a: True)
    out = said(term, "/agents off codex")
    assert "is still running and could not be stopped" in out and "/cancel" in out


@pytest.mark.parametrize("becomes", ["READY", "CANCELLED", "PAUSED"])
def test_a_run_that_lost_its_step_sends_nothing(
    becomes: str,
    repo: Path,
    agents: Path,
    production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Paused and made ready again in another window: the old run went on beside the new one."""
    from app.services.coding_run_service import CodingRunService

    log = install_fake_agent(agents, "copilot", [ANSWER, ANSWER])
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    real = CodingRunService._waiting_messages

    def and_then(self: CodingRunService, task: Task) -> object:
        production_db.query(Task).filter_by(id=task.id).update({"status": becomes})
        production_db.commit()
        return real(self, task)

    monkeypatch.setattr(CodingRunService, "_waiting_messages", and_then)
    out = said(term, "/run copilot")
    assert not log.exists() or read_log(log, "prompt") == [], out
    production_db.expire_all()
    task = production_db.query(Task).filter(Task.role_required != "objective").first()
    assert task.status == becomes, "what the other window decided stands"
    assert "running" not in {row.status for row in production_db.query(SessionRow)}


def test_with_the_only_agent_off_nobody_is_told_to_name_it(
    repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "copilot", [ANSWER])
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    switch(production_db, "copilot", on=False)
    plan = term.shell.orchestrator.choose_senior(
        term.shell._next_task(term.shell.project, None), []
    )
    out = term.shell._when_available([], plan)
    assert "You have switched off every agent" in out and "To try one anyway" not in out


def test_switched_off_while_it_saves_its_work_passes_it_on(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.coding_run_service import CodingRunService

    install_fake_agent(agents, "agy", [ANSWER])
    install_fake_agent(agents, "copilot", [ANSWER])
    provider(production_db, "antigravity")
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    real = CodingRunService._finish_read_only

    def just_then(self: CodingRunService, *args: object) -> object:
        if self._agent == "antigravity":
            switch(production_db, "antigravity", on=False)
        return real(self, *args)

    monkeypatch.setattr(CodingRunService, "_finish_read_only", just_then)
    out = said(term, "/run")
    assert "antigravity was switched off" in out and "copilot takes over" in out, out

