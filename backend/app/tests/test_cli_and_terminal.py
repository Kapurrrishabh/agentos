"""The CLI and terminal as a user meets them: separate processes, real terminal, real files."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.pty_terminal import BACKEND, PtyTerminal
from app.tui.commands import SLASH_COMMANDS

FIXED = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def agentos(cwd: Path, *args: str, stdin: str = "", **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "app", *args],
        cwd=cwd,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "PYTHONPATH": str(BACKEND), "COLUMNS": "80", **env},
    )


@pytest.fixture(scope="module")
def prepared_home(tmp_path_factory: pytest.TempPathFactory) -> Path:
    home = tmp_path_factory.mktemp("template") / "home"
    result = agentos(home.parent, "db", "upgrade", AGENTOS_HOME=str(home))
    assert result.returncode == 0, result.stdout + result.stderr
    return home


@pytest.fixture
def home(prepared_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "home"
    shutil.copytree(prepared_home, target)
    monkeypatch.setenv("AGENTOS_HOME", str(target))
    return target


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "calc"
    (root / "src").mkdir(parents=True)
    (root / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "T")
    git(root, "add", ".")
    git(root, "commit", "-qm", "start")
    return root


@pytest.fixture
def agents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENTOS_PROVIDER_PATH", str(tmp_path / "bin"))
    return tmp_path / "bin"


@pytest.fixture
def open_terminal() -> Iterator[Callable[..., PtyTerminal]]:
    opened: list[PtyTerminal] = []

    def start(cwd: Path, *args: str, **options) -> PtyTerminal:
        opened.append(PtyTerminal(cwd, *args, **options))
        return opened[-1]

    yield start
    for terminal in opened:
        terminal.close()


# -- first run -------------------------------------------------------------------------------


def test_first_run_on_a_clean_mac(tmp_path: Path) -> None:
    before = agentos(tmp_path, "status")
    assert before.returncode == 2 and "agentos setup" in before.stdout
    setup = agentos(tmp_path, "setup", "--non-interactive")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    assert agentos(tmp_path, "status").returncode == 0
    report = json.loads(agentos(tmp_path, "doctor", "--json").stdout)
    checks = {item["name"]: item for item in report}
    assert checks["Database"]["status"] == "ok"
    assert checks["App data"]["status"] == "ok"
    assert checks["Coding agents"]["status"] == "problem", "none is installed in this test"
    assert all(item["fix"] for item in report if item["status"] == "problem")


def test_setup_never_imports_an_old_database_by_itself(
    tmp_path: Path, prepared_home: Path
) -> None:
    folder = tmp_path / "old install"
    folder.mkdir()
    shutil.copy(prepared_home / "agentos.db", folder / "agentos.db")
    original = (folder / "agentos.db").read_bytes()
    first = agentos(folder, "setup", "--non-interactive")
    assert first.returncode == 0
    command = next(line for line in first.stdout.splitlines() if "db import --source" in line)
    assert (folder / "agentos.db").read_bytes() == original
    assert agentos(folder, "status").returncode == 2, "nothing may have been created"

    # The printed command works exactly as printed, although the path contains a space.
    import shlex

    words = shlex.split(command.split("agentos", 1)[1])
    assert agentos(folder, *words).returncode == 0
    assert agentos(folder, "setup", "--non-interactive").returncode == 0
    assert agentos(folder, "status").returncode == 0


def test_old_schema_says_what_to_do_and_upgrades_with_a_way_back(tmp_path: Path) -> None:
    from alembic.config import Config

    from alembic import command

    custom = tmp_path / "custom.db"
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    config.attributes["agentos_database_url"] = f"sqlite:///{custom}"
    command.upgrade(config, "a7b5c2d4e608")

    options = ("--database", str(custom))
    refused = agentos(tmp_path, *options, "status")
    assert refused.returncode == 2
    assert "agentos db upgrade" in refused.stdout and "Traceback" not in refused.stderr
    upgraded = agentos(tmp_path, *options, "db", "upgrade")
    assert upgraded.returncode == 0, upgraded.stdout + upgraded.stderr
    assert "Pre-upgrade backup" in upgraded.stdout
    assert agentos(tmp_path, *options, "status").returncode == 0
    assert not (Path(os.environ["AGENTOS_HOME"]) / "agentos.db").exists()


def test_failed_upgrade_puts_the_database_back(
    tmp_path: Path, prepared_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database.schema import DatabaseUpgradeError, current_revision, upgrade_database

    path = tmp_path / "agentos.db"
    shutil.copy(prepared_home / "agentos.db", path)
    revision = current_revision(path)

    def broken(_config, _target) -> None:
        connection = sqlite3.connect(path)
        connection.execute("DROP TABLE tasks")
        connection.commit()
        connection.close()
        raise RuntimeError("half way")

    monkeypatch.setattr("alembic.command.upgrade", broken)
    with pytest.raises(DatabaseUpgradeError, match="as it was before"):
        upgrade_database(f"sqlite:///{path}", path)
    connection = sqlite3.connect(path)
    assert connection.execute("SELECT count(*) FROM tasks").fetchone() == (0,)
    connection.close()
    assert current_revision(path) == revision


def test_schema_constant_matches_the_newest_migration() -> None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from app.database.schema import SCHEMA_REVISION

    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    assert ScriptDirectory.from_config(config).get_heads() == [SCHEMA_REVISION]


# -- the command line -------------------------------------------------------------------------


def test_mock_marks_every_line_and_saves_nothing(home: Path, repo: Path) -> None:
    result = agentos(repo, "run", "Add a subtraction function", "--mock")
    assert result.returncode == 0
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) > 4 and all(line.startswith("[MOCK]") for line in lines)
    assert "No task" in agentos(repo, "tasks", "graph").stdout


def test_run_without_an_agent_explains_and_does_not_pretend(
    home: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTOS_PROVIDER_PATH", "")
    result = agentos(repo, "run", "Add a subtraction function")
    assert result.returncode == 2
    assert "NO_CODING_AGENT" in result.stdout and "--mock" in result.stdout


def test_run_from_a_script_stops_at_the_change_to_review(
    home: Path, repo: Path, agents: Path
) -> None:
    install_fake_agent(
        agents, "copilot", [{"say": "Plan: add sub()."}, {"write": {"src/calc.py": FIXED}}]
    )
    mode = agentos(repo, "policy", "set", "--permission-mode", "AUTO_EDIT", "--confirm")
    assert mode.returncode == 0
    arguments = ("--agent", "copilot", "--scope", "src/")
    result = agentos(
        repo, "run", "Add a subtraction function", *arguments, OLLAMA_HOST="127.0.0.1:9"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    proposal = re.search(r"Proposal ([0-9a-f]{8}): READY_FOR_REVIEW", result.stdout)
    assert proposal is not None, result.stdout
    identifier = proposal.group(1)
    assert identifier in agentos(repo, "integration", "proposals").stdout

    # Silence is not consent: without a terminal, nothing is approved unless --yes says so.
    silent = agentos(repo, "integration", "approve", identifier, "--accept-unverified")
    assert silent.returncode == 2 and "--yes" in silent.stdout
    options = ("--yes", "--accept-unverified")
    assert agentos(repo, "integration", "approve", identifier, *options).returncode == 0
    merged = agentos(repo, "integration", "apply", identifier, "--yes", "--allow-protected")
    assert merged.returncode == 0, merged.stdout
    assert (repo / "src" / "calc.py").read_text() == FIXED
    assert git(repo, "status", "--porcelain") == ""


def test_a_merge_from_the_command_line_ends_the_objective(
    home: Path, repo: Path, agents: Path
) -> None:
    """Found in the benchmark: every step was done, but the objective stayed planned."""
    files = {"src/calc.py": FIXED, "tests/test_calc.py": "from src.calc import sub\n"}
    install_fake_agent(agents, "copilot", [{"write": files}])
    agentos(repo, "policy", "set", "--permission-mode", "AUTO_EDIT", "--confirm")
    goal = ("run", "Fix the crash in subtraction in calc.py", "--agent", "copilot")
    result = agentos(repo, *goal, "--scope", "src/,tests/", OLLAMA_HOST="127.0.0.1:9")
    proposal = re.search(r"Proposal ([0-9a-f]{8}): READY_FOR_REVIEW", result.stdout)
    assert proposal is not None, result.stdout
    yes = ("--yes", "--accept-unverified")
    assert agentos(repo, "integration", "approve", proposal[1], *yes).returncode == 0
    merged = agentos(repo, "integration", "apply", proposal[1], "--yes", "--allow-protected")
    assert "Everything planned for this objective is done" in merged.stdout, merged.stdout


def test_failed_run_has_a_failing_exit_code(home: Path, repo: Path, agents: Path) -> None:
    install_fake_agent(agents, "copilot", [{"say": "no", "stop": "refusal"}])
    result = agentos(
        repo, "run", "Add a subtraction function", "--agent", "copilot", OLLAMA_HOST="127.0.0.1:9"
    )
    assert result.returncode == 1 and "failed" in result.stdout


def test_key_is_not_read_from_a_pipe(home: Path, repo: Path) -> None:
    code = (
        "import sys; from types import SimpleNamespace; import app.cli as cli; "
        "status = SimpleNamespace(is_secure=True, available=True, reason=''); "
        "cli.CredentialManager.check_backend = lambda self: status; "
        "sys.argv = ['agentos', 'connect', 'groq']; cli.main()"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo,
        input="gsk_secretsecretsecret\n",
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(BACKEND)},
    )
    assert result.returncode == 2
    assert "terminal" in result.stdout and "gsk_secret" not in result.stdout + result.stderr


def test_unexpected_error_is_short_and_logged(home: Path, repo: Path) -> None:
    code = (
        "import sys; import app.cli as cli\n"
        "def boom(): raise RuntimeError('broken [red]thing[/red]')\n"
        "cli.db = boom; sys.argv = ['agentos', 'status']; cli.main()"
    )
    env = {**os.environ, "PYTHONPATH": str(BACKEND)}
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=repo, capture_output=True, text=True, env=env
    )
    assert result.returncode == 1
    assert "broken [red]thing[/red]" in result.stdout and "Traceback" not in result.stderr
    records = agentos(repo, "logs").stdout.splitlines()
    assert any(json.loads(line)["event"] == "command_failed" for line in records)


def test_piped_multi_line_text_is_one_objective(home: Path, repo: Path) -> None:
    text = '"""\nAdd a subtraction function\nand handle negative numbers\n"""\n/tasks\n/exit\n'
    result = agentos(repo, stdin=text)
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("Plan (") == 1


def test_ids_survive_80_columns_and_work_when_shortened(home: Path, repo: Path) -> None:
    agentos(repo, "tasks", "plan", "Add a subtraction function")
    listing = agentos(repo, "tasks").stdout
    assert max(map(len, listing.splitlines())) <= 80
    ids = re.findall(r"^│ ([0-9a-f]{8}) ", listing, re.M)
    assert len(ids) >= 5
    shown = agentos(repo, "tasks", "inspect", ids[1])
    assert shown.returncode == 0 and "[feature_development:" in shown.stdout
    wrong = agentos(repo, "tasks", "inspect", "ffff")
    assert wrong.returncode == 1 and "ffff" in wrong.stdout


def test_routing_ignores_forged_audit_rows(home: Path, repo: Path) -> None:
    connection = sqlite3.connect(home / "agentos.db")
    connection.execute(
        "INSERT INTO audit_logs (id, actor_type, action, resource_type, resource_id, result, "
        "metadata_json, created_at) "
        "VALUES ('x', 'inference_worker', 'routing_mode_changed', 'c', 'r', 'x', "
        "'{\"mode\": \"premium_escalation\"}', '2030-01-01 00:00:00')"
    )
    connection.commit()
    connection.close()
    assert "free_only" in agentos(repo, "routing", "status").stdout
    assert agentos(repo, "routing", "mode", "local-only").returncode == 0
    assert "local_only" in agentos(repo, "routing", "status").stdout


# -- documentation -----------------------------------------------------------------------------


def test_command_reference_is_current() -> None:
    script = BACKEND.parent / "scripts" / "generate_cli_docs.py"
    if not script.exists():
        pytest.skip("documentation is not part of an installed package")
    namespace: dict = {"__name__": "docs", "__file__": str(script)}
    exec(compile(script.read_text(), str(script), "exec"), namespace)
    text = namespace["render"]()
    assert namespace["TARGET"].read_text() == text, "run `make docs`"
    assert "| |" not in text, "every command needs a help text"
    for name in SLASH_COMMANDS:
        assert f"`{name}" in text


def test_documented_commands_exist() -> None:
    import typer

    from app.cli import app

    root = typer.main.get_command(app)
    docs = [BACKEND.parent / "README.md", *(BACKEND.parent / "docs" / "cli").glob("*.md")]
    if not docs[0].exists():
        pytest.skip("documentation is not part of an installed package")
    checked = 0
    for document in docs:
        text = document.read_text()
        for words in re.findall(r"(?:^|`)agentos ([a-z-]+(?: [a-z-]+)?)", text, re.M):
            names = words.split()
            command = root.commands.get(names[0])
            assert command is not None, f"{document.name}: agentos {words}"
            children = getattr(command, "commands", None)
            if children is not None and len(names) > 1:
                assert names[1] in children, f"{document.name}: agentos {words}"
            checked += 1
        for name in re.findall(r"`(/[a-z]+)", text):
            assert name in SLASH_COMMANDS or name.startswith("/abs"), f"{document.name}: {name}"
    assert checked > 60


# -- a real terminal ----------------------------------------------------------------------------


def test_typing_completion_history_and_leaving(home: Path, repo: Path, open_terminal) -> None:
    term = open_terminal(repo)
    term.ready()
    term.type("/reaso\t")
    term.expect("/reasoning")
    term.type(" DEEP\r")
    term.expect("set to DEEP")
    term.ready()
    # Left eight times, then the missing letter in the middle of the line.
    term.type("/easoning" + "\x1b[D" * 8 + "r\r")
    term.expect("profile: DEEP")
    term.ready()
    # Home, a letter that is taken back with Delete, and right again to the end.
    term.type("/reasoning" + "\x01" + "x\x1b[D\x1b[3~" + "\x1b[C" * 10 + " QUICK\r")
    term.expect("set to QUICK")
    term.ready()
    term.type("/reasoning DEEP\r")
    term.expect("set to DEEP")
    term.ready()
    term.type("/plan password=hunter2-abc123def456\x03")
    term.expect("discarded")
    term.type("/reasoning\r")
    term.expect("profile: DEEP")
    term.ready()
    term.type("\x04")
    assert term.wait() == 0

    again = open_terminal(repo)
    again.ready()
    again.type("\x1b[A")
    again.expect("/reasoning")
    again.type("\x03")
    again.expect("discarded")
    again.type("/exit\r")
    assert again.wait() == 0
    history = home / "terminal_history"
    assert history.stat().st_mode & 0o077 == 0
    assert "hunter2" not in history.read_text()


def test_multi_line_input_keeps_everything_and_resizing_is_safe(
    home: Path, repo: Path, open_terminal
) -> None:
    term = open_terminal(repo)
    term.ready()
    term.type('"""\r')
    term.expect("Finish with")
    term.type("Add a subtraction function\r")
    term.ready()
    term.resize(50, 20)
    term.type("for floats\r")
    term.ready()
    term.type("\x04")
    term.expect("Feature Development")
    term.expect("NO_CODING_AGENT")
    term.ready()
    connection = sqlite3.connect(home / "agentos.db")
    (saved,) = connection.execute(
        "SELECT description FROM tasks WHERE role_required = 'objective'"
    ).fetchone()
    connection.close()
    assert saved == "Add a subtraction function\nfor floats"


def test_no_color_has_no_style_codes(home: Path, repo: Path, open_terminal) -> None:
    styled = re.compile(r"\x1b\[(?!0?m)[0-9;]*m")
    term = open_terminal(repo, NO_COLOR="1")
    term.ready()
    term.type("/help\r")
    term.expect("Short IDs work everywhere")
    term.ready()
    assert styled.findall(term.raw) == []
    colored = open_terminal(repo)
    colored.ready()
    assert styled.search(colored.raw), "the check above must be able to fail"


def test_ask_confirm_check_approve_and_apply_by_hand(
    home: Path, repo: Path, agents: Path, open_terminal
) -> None:
    (repo / ".agentos.json").write_text(
        json.dumps({"verification": {"tests": f"{sys.executable} -c 'import src.calc'"}})
    )
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "checks")
    change = {
        "toolCall": {"kind": "edit", "title": "Edit", "rawInput": {"path": "src/calc.py"}},
        "write": ["src/calc.py", FIXED],
    }
    log = install_fake_agent(agents, "copilot", [{"say": "Plan."}, {"ask": [change]}])
    term = open_terminal(repo, OLLAMA_HOST="127.0.0.1:9")
    term.ready()
    term.type("Add a subtraction function\r")
    term.expect("Files: ")
    term.type("\x15src/\r")
    term.choose("Allow copilot to change src/**", "y")
    term.choose("Allow it once?", "y")
    term.choose("Approve this exact command", "y")
    term.choose("Checks passed. What should happen with this change?", "\x1b")
    out = term.expect("shows the change again")
    assert read_log(log, "answer") == [{"outcome": "selected", "optionId": "go-once"}]
    found = re.search(r"/diff ([0-9a-f]{8})", out)
    assert found is not None
    term.ready()
    term.type(f"/approve {found.group(1)}\r")
    term.expect("APPROVED")
    term.ready()
    term.type(f"/apply {found.group(1)} --allow-protected\r")
    term.expect("Merged into main")
    assert (repo / "src" / "calc.py").read_text() == FIXED


def test_ctrl_c_during_a_run_returns_to_the_prompt(
    home: Path, repo: Path, agents: Path, open_terminal
) -> None:
    log = install_fake_agent(agents, "copilot", [{"sleep": 60}])
    term = open_terminal(repo, OLLAMA_HOST="127.0.0.1:9")
    term.ready()
    term.type("Add a subtraction function\r")
    term.expect("Ctrl+C stops")
    marker = Path(f"{log}.sleeping")
    for _ in range(100):
        if marker.exists():
            break
        term._read(0.1)
    term.type("\x03")
    term.expect("/resume")
    term.ready()
    term.type("/tasks\r")
    term.expect("INTERRUPTED")
