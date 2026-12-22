# ruff: noqa: F811 - fixtures of other test files are used by name
"""What `agentos usage` says must come from real turns, and savings only from real comparisons."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session
from typer.testing import CliRunner

import app.cli as cli
from app.database.models import IntegrationProposal, ProviderTurn, Task
from app.observability.performance import compare, measure
from app.services.project_service import ensure_project
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_orchestration import SlowGroq, groq  # noqa: F401
from app.tests.test_ordinary_projects import EDIT
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401

ASK = "Fix the crash in subtraction in calc.py"


def finish(term: Terminal, db: Session) -> Task:
    """Approve and merge the newest change, and do the steps after it."""
    db.expire_all()
    row = db.query(IntegrationProposal).order_by(IntegrationProposal.created_at.desc()).first()
    term.type(f"/approve {row.id[:8]} --accept-unverified --yes")
    term.type(f"/apply {row.id[:8]} --allow-protected --yes")
    db.expire_all()
    change = db.get(Task, row.task_id)
    root = db.get(Task, change.parent_task_id)
    for task in db.query(Task).filter(Task.parent_task_id == root.id, Task.status != "COMPLETED"):
        task.status = "COMPLETED"
    root.status = "COMPLETED"
    db.commit()
    return root


def test_a_baseline_uses_seniors_only_and_no_extra_turn(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    term.shell.orchestrator.permission_guard.mode = type(
        term.shell.orchestrator.permission_guard.mode
    )("AUTO_EDIT")
    term.shell.run_objective(ASK, scope="src/", senior_only=True)
    assert groq.models_asked == [] and len(read_log(log, "prompt")) == 1
    found = measure(production_db, ensure_project(production_db, repo))
    assert found.inference.turns == 0 and found.senior.source == "OBSERVED"
    assert found.senior.tokens == 1000


def test_savings_are_only_claimed_for_two_measured_runs(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.shell.run_objective(ASK, scope="src/", senior_only=True)
    alone = finish(term, production_db)
    git(repo, "revert", "-m", "1", "--no-edit", "HEAD")
    install_fake_agent(agents, "copilot", [{"write": {"src/calc.py": FIXED + "\n"}}])
    again = Terminal(production_db, repo)
    again.type("/permission AUTO_EDIT")
    again.type(f"/plan --new {ASK}")
    again.type("/run")
    again.type("/run copilot --scope src/")
    roots = production_db.query(Task).filter_by(role_required="objective")
    shared = roots.order_by(Task.created_at.desc()).first()
    early = compare(production_db, alone, shared)
    assert early.saved is None and "finished" in early.why_unknown
    shared = finish(again, production_db)
    both = compare(production_db, alone, shared)
    assert both.source == "OBSERVED", both.why_unknown
    assert both.saved == both.baseline.tokens - both.shared.tokens
    assert "--senior-only" in compare(production_db, shared, alone).why_unknown
    turn = production_db.query(ProviderTurn).first()
    turn.usage_json = {}
    production_db.commit()
    silent = compare(production_db, alone, shared)
    assert silent.saved is None and silent.source == "UNKNOWN"


def test_the_usage_command_shows_rates_and_sources(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, monkeypatch
) -> None:
    install_fake_agent(agents, "copilot", [])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    term.type("/run")
    monkeypatch.setattr(cli, "db", lambda: production_db)
    monkeypatch.chdir(repo)
    out = CliRunner().invoke(cli.app, ["usage"]).output
    assert "1 of 1" in out and "code_explanation" in out and "OBSERVED" in out, out
    plain = " ".join(out.replace("│", " ").split())
    assert "ESTIMATED" in plain and "all files each time" in plain
    said = term.type("/usage")
    assert "accepted: 1 of 1" in said and "Senior agents: none" in said
