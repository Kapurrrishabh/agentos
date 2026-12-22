"""Tests for Milestone 10 interactive terminal shell and slash commands."""

from __future__ import annotations

import io
from pathlib import Path

from rich.console import Console
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from typer.testing import CliRunner

from app import cli
from app.database.models import Base
from app.tui.shell import SLASH_COMMANDS, AgentOSTerminal


def test_interactive_terminal_slash_commands_and_multiline(tmp_path: Path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'tui.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    buf = io.StringIO()
    console = Console(file=buf, force_terminal=False, width=120)
    term = AgentOSTerminal(db, console=console, project_root=tmp_path)

    inputs = iter(
        [
            "/help",
            "/status",
            "/providers",
            "/models",
            "/agents",
            "/sessions",
            "/tasks",
            "/queue",
            "/usage",
            "/cost",
            "/routing",
            "/mode economy",
            "/plan Build small auth module",
            "/run",
            "/diff",
            "/verify",
            "/compact",
            '"""',
            "Add token helper",
            "and unit tests",
            '"""',
            "/exit",
        ]
    )
    term.run_loop(input_fn=lambda _prompt: next(inputs))

    out = buf.getvalue()
    assert "AgentOS Interactive Engineering Terminal" in out
    assert "Routing mode updated to economy" in out
    assert "Context compacted" in out
    assert "Plan (" in out
    # Every listed command has a handler, and every handler is listed.
    handlers = {
        name.replace("_cmd_", "/") for name in dir(AgentOSTerminal) if name.startswith("_cmd_")
    }
    assert handlers | {"/exit"} == set(SLASH_COMMANDS)
    db.close()
    engine.dispose()


def test_bare_agentos_and_mcp_cli_commands(monkeypatch, tmp_path: Path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'bare.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(cli, "SessionLocal", SessionFactory)

    runner = CliRunner()
    res = runner.invoke(cli.app, [], input="/status\n/exit\n")
    assert res.exit_code == 0, res.output
    assert "AgentOS Interactive Engineering Terminal" in res.output

    cfg_res = runner.invoke(cli.app, ["mcp", "config", "copilot"])
    assert cfg_res.exit_code == 0, cfg_res.output
    assert "copilot" in cfg_res.output
    engine.dispose()
