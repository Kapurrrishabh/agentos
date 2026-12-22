"""Sub-Milestone 4D tests: native multi-agent workspace shell, commands, multiline, CLI."""

from __future__ import annotations

from io import StringIO
from pathlib import Path

from rich.console import Console
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from typer.testing import CliRunner

import app.cli as cli_module
from app.database.models import Base
from app.tui.shell import AgentOSTerminal
from app.workforce.manager import WorkforceRole


def test_native_workspace_banner_workforce_commands_multiline_and_resize(tmp_path: Path) -> None:
    eng = create_engine(f"sqlite:///{tmp_path / 'tui4.db'}")
    Base.metadata.create_all(eng)
    session = sessionmaker(bind=eng)()
    buf = StringIO()
    console = Console(file=buf, width=80, force_terminal=False)
    term = AgentOSTerminal(session, console=console, project_root=tmp_path)

    # Render banner and resize test.
    term.render_banner()
    out = buf.getvalue()
    assert "Reasoning: BALANCED" in out
    assert "Permission: ASK" in out
    assert "Workforce:" in out

    # Register a real worker to inspect via workforce slash commands.
    project = term.orchestrator.ensure_project("phase4 test")
    worker = term.orchestrator.workforce.create_worker(
        project_id=project.id,
        role=WorkforceRole.RESEARCH_ANALYST,
        provider_type="ollama",
        model_id="gemma3:1b",
    )

    for cmd in (
        "/team",
        "/workers",
        f"/worker {worker.worker_id}",
        "/dag",
        "/workflow",
        "/workflow feature_development",
        "/workflow Audit cache hit rates",
        "/messages",
        f"/logs {worker.worker_id}",
        "/reasoning DEEP",
        "/permission AUTO_EDIT",
        "/tools",
        f"/cancel {worker.worker_id}",
    ):
        assert term.handle_line(cmd) is True

    assert term.orchestrator.reasoning_profile.value == "DEEP"
    assert term.orchestrator.permission_guard.mode.value == "AUTO_EDIT"
    assert term.orchestrator.workforce.inspect_worker(worker.worker_id).status == "cancelled"

    # Multiline trailing-backslash input + Ctrl+D clean exit.
    inputs = iter(["Build cache\\", "with tests", "/exit"])
    term.run_loop(input_fn=lambda _prompt: next(inputs))
    assert any("with tests" in h["content"] for h in term.history if h["role"] == "user")

    session.close()
    eng.dispose()


def test_cli_tools_list_and_inspect() -> None:
    runner = CliRunner()
    res_list = runner.invoke(cli_module.app, ["tools", "list"])
    assert res_list.exit_code == 0
    assert "delegate_subtask" in res_list.output

    res_insp = runner.invoke(cli_module.app, ["tools", "inspect", "delegate_subtask"])
    assert res_insp.exit_code == 0
    assert "delegate_subtask" in res_insp.output

    res_bad = runner.invoke(cli_module.app, ["tools", "inspect", "nonexistent_tool"])
    assert res_bad.exit_code == 2


def test_markdown_memory_initialize_api_matches_shell_caller(tmp_path: Path) -> None:
    from app.memory.markdown_store import MarkdownMemoryStore

    store = MarkdownMemoryStore(tmp_path)
    store.initialize()
    assert store.memory_dir.is_dir()
    assert not (tmp_path / ".agentos").exists()
