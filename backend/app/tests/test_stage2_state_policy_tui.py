"""Stage 2 regression tests: external project state, migration, PolicyConfig, and TUI UX.

Covers every named regression test prescribed by Codex Reviewer Turn 8 §4E using
disposable temporary directories, repositories, and SQLite databases. Zero writes
to the live ``backend/agentos.db`` and zero real provider/network calls.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from app import cli
from app.memory.graph_store import ProjectGraphStore
from app.memory.markdown_store import MarkdownMemoryStore
from app.memory.state_migration import (
    ProjectStateMigrationError,
    ProjectStateMigrationService,
)
from app.paths import (
    ProjectStatePathError,
    resolve_app_paths,
    resolve_project_state_dir,
)
from app.security.policy_config import PolicyConfig, PolicyConfigError
from app.security.policy_service import PolicyService
from app.tui.prompt import TerminalPromptDriver


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_project_state_path_is_stable_by_project_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "agentos_home"
    dir_a = tmp_path / "cwd_a"
    dir_b = tmp_path / "cwd_b"
    dir_a.mkdir()
    dir_b.mkdir()
    monkeypatch.setenv("AGENTOS_HOME", str(home))

    monkeypatch.chdir(dir_a)
    p1 = resolve_project_state_dir("proj-alpha-1")
    monkeypatch.chdir(dir_b)
    p2 = resolve_project_state_dir("proj-alpha-1")
    assert p1 == p2
    assert p1 == (home.resolve() / "projects" / "proj-alpha-1")


def test_project_state_path_rejects_symlink_escape(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "agentos_home")
    paths.ensure_directories()
    outside = tmp_path / "outside_escape"
    outside.mkdir()

    # Traversal / invalid IDs rejected.
    for bad_id in ("../escape", "a/b", "a\\b", ".", "", " bad ", "bad\x00id"):
        with pytest.raises(ProjectStatePathError) as exc:
            resolve_project_state_dir(bad_id, app_paths=paths)
        assert exc.value.reason_code == "PROJECT_STATE_PATH_INVALID"

    # Symlinked project state dir rejected.
    paths.projects_state_dir.mkdir(parents=True, exist_ok=True)
    link_target = paths.projects_state_dir / "sym-proj"
    link_target.symlink_to(outside)
    with pytest.raises(ProjectStatePathError) as exc2:
        resolve_project_state_dir("sym-proj", app_paths=paths, create=True)
    assert exc2.value.reason_code == "PROJECT_STATE_PATH_INVALID"

    # Symlinked projects_state_dir root rejected.
    paths2 = resolve_app_paths(agentos_home=tmp_path / "agentos_home2")
    paths2.root_dir.mkdir(parents=True, exist_ok=True)
    paths2.projects_state_dir.symlink_to(outside)
    with pytest.raises(ProjectStatePathError) as exc3:
        resolve_project_state_dir("valid-proj", app_paths=paths2, create=True)
    assert exc3.value.reason_code == "PROJECT_STATE_PATH_INVALID"


def test_project_state_isolated_between_projects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "agentos_home"
    repo = tmp_path / "shared_repo"
    repo.mkdir()
    monkeypatch.setenv("AGENTOS_HOME", str(home))

    s1 = MarkdownMemoryStore(repo, project_id="proj-one")
    s2 = MarkdownMemoryStore(repo, project_id="proj-two")
    assert s1.agentos_dir != s2.agentos_dir
    s1.initialize()
    s2.initialize()
    s1.write_task_memory("t1", "Alpha memory")
    s2.write_task_memory("t1", "Beta memory")
    assert s1.read_task_memory("t1") == "Alpha memory"
    assert s2.read_task_memory("t1") == "Beta memory"


def test_generated_memory_uses_external_project_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "agentos_home"
    repo = tmp_path / "target_repo"
    repo.mkdir()
    monkeypatch.setenv("AGENTOS_HOME", str(home))

    md = MarkdownMemoryStore(repo, project_id="proj-ext")
    md.initialize()
    assert not (repo / ".agentos").exists()
    assert (home / "projects" / "proj-ext" / "memory" / "PROJECT.md").is_file()
    assert (home / "projects" / "proj-ext" / "rules" / "common.md").is_file()

    content, digest = md.read_with_hash(".agentos/memory/PROJECT.md")
    assert "Project Memory" in content
    assert digest is not None

    gs = ProjectGraphStore(repo, project_id="proj-ext")
    try:
        assert gs.db_path.is_relative_to(home.resolve() / "projects" / "proj-ext" / "graph")
        assert not (repo / ".agentos").exists()
    finally:
        gs.close()


def test_project_state_migration_preserves_user_agents_md(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    repo = tmp_path / "legacy_repo"
    legacy_mem = repo / ".agentos" / "memory"
    legacy_mem.mkdir(parents=True)
    (legacy_mem / "PROJECT.md").write_text("# Legacy Project\n", encoding="utf-8")
    agents_md = repo / "AGENTS.md"
    agents_md.write_text("# User Authored Rules\nKeep intact.\n", encoding="utf-8")
    agents_sha = _sha256(agents_md)
    legacy_sha = _sha256(legacy_mem / "PROJECT.md")

    res = ProjectStateMigrationService().migrate(
        project_id="proj-mig", repo_root=repo, app_paths=paths
    )
    assert res.copied_files == ["memory/PROJECT.md"]
    assert res.backup_path is not None and Path(res.backup_path).exists()
    assert res.backup_sha256 == _sha256(Path(res.backup_path))
    assert "AGENTS.md" in res.preserved_user_files
    assert _sha256(agents_md) == agents_sha
    assert _sha256(legacy_mem / "PROJECT.md") == legacy_sha
    ext_file = paths.projects_state_dir / "proj-mig" / "memory" / "PROJECT.md"
    assert ext_file.is_file() and _sha256(ext_file) == legacy_sha


def test_project_state_migration_is_idempotent(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    repo = tmp_path / "repo"
    legacy_mem = repo / ".agentos" / "memory"
    legacy_mem.mkdir(parents=True)
    (legacy_mem / "DECISIONS.md").write_text("# Decision 1\n", encoding="utf-8")

    svc = ProjectStateMigrationService()
    first = svc.migrate(project_id="proj-idem", repo_root=repo, app_paths=paths)
    assert first.copied_files == ["memory/DECISIONS.md"]
    second = svc.migrate(project_id="proj-idem", repo_root=repo, app_paths=paths)
    assert second.copied_files == []
    assert second.skipped_identical == ["memory/DECISIONS.md"]
    assert second.conflicts == []

    # Differing file must raise PROJECT_STATE_CONFLICT unless overwrite=True.
    (legacy_mem / "DECISIONS.md").write_text("# Decision 2\n", encoding="utf-8")
    with pytest.raises(ProjectStateMigrationError) as exc:
        svc.migrate(project_id="proj-idem", repo_root=repo, app_paths=paths)
    assert exc.value.reason_code == "PROJECT_STATE_CONFLICT"


def test_project_state_migration_backup_failure_preserves_source(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    repo = tmp_path / "repo"
    legacy_mem = repo / ".agentos" / "memory"
    legacy_mem.mkdir(parents=True)
    src_file = legacy_mem / "PROJECT.md"
    src_file.write_text("# Keep safe\n", encoding="utf-8")
    src_sha = _sha256(src_file)

    with patch(
        "app.memory.state_migration.tarfile.open",
        side_effect=OSError("backup disk full"),
    ):
        with pytest.raises(ProjectStateMigrationError) as exc:
            ProjectStateMigrationService().migrate(
                project_id="proj-bfail", repo_root=repo, app_paths=paths
            )
    assert exc.value.reason_code == "PROJECT_STATE_BACKUP_FAILED"
    assert _sha256(src_file) == src_sha
    assert not (paths.projects_state_dir / "proj-bfail" / "memory" / "PROJECT.md").exists()


def test_policy_config_defaults_to_free_only_and_ask(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    svc = PolicyService(app_paths=paths)
    cfg, warn = svc.load_with_status()
    assert warn is None
    assert cfg.schema_version == 1
    assert cfg.routing_mode == "FREE_ONLY"
    assert cfg.allow_paid_api is False
    assert cfg.permission_mode == "ASK"
    assert cfg.verification_default_deny is True
    assert cfg.require_shell_approval is True
    assert cfg.require_protected_action_approval is True


def test_policy_config_rejects_invalid_or_future_version(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    svc = PolicyService(app_paths=paths)

    # Future version -> strict raises POLICY_CONFIG_VERSION_UNSUPPORTED; non-strict fails closed.
    svc.policy_path.write_text(json.dumps({"schema_version": 99}), encoding="utf-8")
    with pytest.raises(PolicyConfigError) as exc:
        svc.load(strict=True)
    assert exc.value.reason_code == "POLICY_CONFIG_VERSION_UNSUPPORTED"
    fallback, warn = svc.load_with_status()
    assert warn == "POLICY_CONFIG_VERSION_UNSUPPORTED"
    assert fallback.routing_mode == "FREE_ONLY"
    assert fallback.permission_mode == "ASK"

    # Malformed JSON -> fails closed.
    svc.policy_path.write_text("{broken-json", encoding="utf-8")
    with pytest.raises(PolicyConfigError) as exc2:
        svc.load(strict=True)
    assert exc2.value.reason_code == "POLICY_CONFIG_INVALID"

    # Paid API enabled -> rejected.
    with pytest.raises((PolicyConfigError, ValidationError)):
        PolicyConfig(allow_paid_api=True)

    # Verification default deny disabled -> rejected.
    with pytest.raises((PolicyConfigError, ValidationError)):
        PolicyConfig(verification_default_deny=False)


def test_policy_config_atomic_write_preserves_previous_on_failure(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    svc = PolicyService(app_paths=paths)
    initial = PolicyConfig(permission_mode="READ_ONLY")
    svc.save(initial, confirmed=False)
    prev_sha = _sha256(svc.policy_path)

    with patch("app.security.policy_service.os.replace", side_effect=OSError("swap failed")):
        with pytest.raises(PolicyConfigError) as exc:
            svc.save(PolicyConfig(permission_mode="ASK"), confirmed=True)
    assert exc.value.reason_code == "POLICY_WRITE_FAILED"
    assert _sha256(svc.policy_path) == prev_sha
    assert not list(svc.policy_path.parent.glob(".policy_tmp_*"))


def test_policy_change_requires_confirmation_when_widening_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    svc = PolicyService(app_paths=paths)
    svc.save(PolicyConfig(permission_mode="ASK"), confirmed=False)

    # Service-level refusal.
    with pytest.raises(PolicyConfigError) as exc:
        svc.save(PolicyConfig(permission_mode="AUTO_EDIT"), confirmed=False)
    assert exc.value.reason_code == "POLICY_CHANGE_REQUIRES_CONFIRMATION"
    assert svc.load().permission_mode == "ASK"

    # CLI non-TTY refusal without --confirm.
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    runner = CliRunner()
    res_denied = runner.invoke(cli.app, ["policy", "set", "--permission-mode", "AUTO_EDIT"])
    assert res_denied.exit_code == 2
    assert "POLICY_CHANGE_REQUIRES_CONFIRMATION" in res_denied.output
    assert svc.load().permission_mode == "ASK"

    # Confirmed succeeds and preserves backup.
    res_ok = runner.invoke(
        cli.app, ["policy", "set", "--permission-mode", "AUTO_EDIT", "--confirm"]
    )
    assert res_ok.exit_code == 0
    assert svc.load().permission_mode == "AUTO_EDIT"
    assert list(paths.backups_dir.glob("policy.backup.*.json"))


def test_policy_config_does_not_store_secrets(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    svc = PolicyService(app_paths=paths)
    secret = "sk-proj-never-store-this-secret-1234567890"
    svc.policy_path.write_text(
        json.dumps({"schema_version": 1, "note": secret}),
        encoding="utf-8",
    )
    with pytest.raises(PolicyConfigError) as exc:
        svc.load(strict=True)
    assert exc.value.reason_code == "POLICY_CONFIG_INVALID"
    assert secret not in str(exc.value)


def test_tui_prompt_uses_noninteractive_fallback() -> None:
    stdin = io.StringIO("/status\n")
    stdout = io.StringIO()
    driver = TerminalPromptDriver(stdin=stdin, stdout=stdout)
    assert driver.backend_name == "noninteractive"
    r1 = driver.read_turn("agentos> ")
    assert r1.text == "/status"
    assert r1.backend == "noninteractive"
    assert r1.eof is False
    r2 = driver.read_turn("agentos> ")
    assert r2.eof is True


def test_tui_ask_denies_on_eof_and_non_tty() -> None:
    # Non-TTY always denies even if stream contains "yes\n".
    non_tty_in = io.StringIO("yes\n")
    non_tty_out = io.StringIO()
    assert TerminalPromptDriver(stdin=non_tty_in, stdout=non_tty_out).confirm_ask("Run?") is False

    class _FakeTTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    # EOF denies.
    assert TerminalPromptDriver(stdin=_FakeTTY(""), stdout=_FakeTTY()).confirm_ask("Run?") is False
    # Ambiguous response denies.
    assert (
        TerminalPromptDriver(stdin=_FakeTTY("maybe\n"), stdout=_FakeTTY()).confirm_ask("Run?")
        is False
    )
    # Explicit "yes" on TTY allows.
    assert (
        TerminalPromptDriver(stdin=_FakeTTY("yes\n"), stdout=_FakeTTY()).confirm_ask("Run?") is True
    )


def test_tui_history_and_cancel_behavior() -> None:
    calls = iter(["first objective", KeyboardInterrupt(), "second objective", EOFError()])

    def _reader(_prompt: str) -> str:
        val = next(calls)
        if isinstance(val, BaseException):
            raise val
        return val

    driver = TerminalPromptDriver(input_fn=_reader)
    r1 = driver.read_turn()
    r2 = driver.read_turn()
    r3 = driver.read_turn()
    r4 = driver.read_turn()

    assert r1.text == "first objective"
    assert r2.cancelled is True
    assert r3.text == "second objective"
    assert r4.eof is True
    assert driver.history == ["first objective", "second objective"]


def test_cli_uses_external_project_state_from_arbitrary_cwd(tmp_path: Path) -> None:
    home = tmp_path / "agentos_home"
    other_cwd = tmp_path / "arbitrary_cwd"
    other_cwd.mkdir()
    repo = tmp_path / "repo"
    (repo / ".agentos" / "memory").mkdir(parents=True)
    (repo / ".agentos" / "memory" / "PROJECT.md").write_text("# Ext Repo\n", encoding="utf-8")

    env = dict(os.environ)
    env["AGENTOS_HOME"] = str(home)
    env.pop("AGENTOS_DATABASE_URL", None)

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "app",
            "state",
            "migrate",
            "--project-id",
            "proj-cli-ext",
            "--repo",
            str(repo),
        ],
        cwd=str(other_cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert (home / "projects" / "proj-cli-ext" / "memory" / "PROJECT.md").is_file()
    assert not (other_cwd / ".agentos").exists()
    assert not (other_cwd / "agentos.db").exists()


def _make_stage2_db(db_path: Path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.database.models import Base

    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    return eng, sessionmaker(bind=eng)


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "allowed.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True)
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)


def _seed_owned_task(db, repo: Path):
    from app.database.models import Project, Task, TaskStatus
    from app.services.workspace_service import WorkspaceService
    from app.workspaces.ownership import FileOwnershipManager, OwnershipScope

    proj = Project(name="P", root_path=str(repo), default_branch="main")
    db.add(proj)
    db.commit()
    task = Task(
        project_id=proj.id,
        name="Edit allowed",
        description="Edit src/allowed.py",
        role_required="backend_developer",
        status=TaskStatus.READY,
    )
    db.add(task)
    db.commit()
    ws = WorkspaceService(db).create_or_resume(proj, task)
    FileOwnershipManager(db).claim(
        project_id=proj.id,
        scope=OwnershipScope(task_id=task.id, workspace_id=ws.id, write_paths=["src/allowed.py"]),
    )
    return proj, task, ws


def test_tui_loads_persisted_permission_mode_at_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rich.console import Console

    from app.tui.shell import AgentOSTerminal
    from app.workforce.permissions import PermissionMode

    home = tmp_path / "home"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    paths = resolve_app_paths(agentos_home=home)
    PolicyService(app_paths=paths).save(
        PolicyConfig(permission_mode="READ_ONLY", routing_mode="LOCAL_ONLY"), confirmed=False
    )

    eng, sl = _make_stage2_db(tmp_path / "t.db")
    db = sl()
    try:
        term = AgentOSTerminal(db, project_root=tmp_path, console=Console(file=io.StringIO()))
        assert term.policy_warning is None
        assert term.orchestrator.permission_guard.mode == PermissionMode.READ_ONLY
        assert term.active_mode.value == "local_only"
    finally:
        db.close()
        eng.dispose()


def test_policy_read_only_denies_real_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rich.console import Console

    from app.tui.shell import AgentOSTerminal

    home = tmp_path / "home"
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    PolicyService(app_paths=resolve_app_paths(agentos_home=home)).save(
        PolicyConfig(permission_mode="READ_ONLY"), confirmed=False
    )

    eng, sl = _make_stage2_db(tmp_path / "ro.db")
    db = sl()
    try:
        _seed_owned_task(db, repo)
        buf = io.StringIO()
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=buf))
        launched = False

        class _NeverLaunch:
            async def create_session(self, _cfg):
                nonlocal launched
                launched = True
                raise AssertionError("READ_ONLY policy must block mutation launch")

        monkeypatch.setattr("app.providers.codex.adapter.CodexSDKProvider", _NeverLaunch)
        term._run_real_coding_turn("codex")
        assert launched is False
        assert "READ_ONLY" in buf.getvalue()
    finally:
        db.close()
        eng.dispose()


def test_policy_plan_denies_mutation_but_allows_planning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rich.console import Console

    from app.tui.shell import AgentOSTerminal
    from app.workforce.permissions import PermissionMode

    home = tmp_path / "home"
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    PolicyService(app_paths=resolve_app_paths(agentos_home=home)).save(
        PolicyConfig(permission_mode="PLAN"), confirmed=True
    )

    eng, sl = _make_stage2_db(tmp_path / "plan.db")
    db = sl()
    try:
        _seed_owned_task(db, repo)
        buf = io.StringIO()
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=buf))
        assert term.orchestrator.permission_guard.mode == PermissionMode.PLAN
        assert term.orchestrator.permission_guard.check("file_write").allowed is False
        assert term.orchestrator.permission_guard.check("file_read").allowed is True
        # Planning continues to work.
        assert term.handle_line("Add input validation helper") is True
    finally:
        db.close()
        eng.dispose()


def test_policy_ask_requires_human_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rich.console import Console

    from app.tui import shell as shell_module
    from app.tui.shell import AgentOSTerminal

    home = tmp_path / "home"
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    PolicyService(app_paths=resolve_app_paths(agentos_home=home)).save(
        PolicyConfig(permission_mode="ASK"), confirmed=False
    )

    class _FakeStream(io.StringIO):
        def isatty(self) -> bool:
            return False

    class _FakeSys:
        stdin = _FakeStream("yes\n")
        stdout = _FakeStream()

    eng, sl = _make_stage2_db(tmp_path / "ask.db")
    db = sl()
    try:
        _seed_owned_task(db, repo)
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=io.StringIO()))
        launched = False

        class _NeverLaunch:
            async def create_session(self, _cfg):
                nonlocal launched
                launched = True
                raise AssertionError("ASK policy must deny non-TTY confirmation")

        monkeypatch.setattr("app.providers.codex.adapter.CodexSDKProvider", _NeverLaunch)
        with patch.object(shell_module, "sys", _FakeSys()):
            term._run_real_coding_turn("codex")
        assert launched is False
    finally:
        db.close()
        eng.dispose()


def test_policy_auto_edit_still_requires_owned_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rich.console import Console

    from app.database.models import Project, Task, TaskStatus
    from app.tui.shell import AgentOSTerminal
    from app.workforce.permissions import PermissionMode

    home = tmp_path / "home"
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    PolicyService(app_paths=resolve_app_paths(agentos_home=home)).save(
        PolicyConfig(permission_mode="AUTO_EDIT"), confirmed=True
    )

    eng, sl = _make_stage2_db(tmp_path / "auto.db")
    db = sl()
    try:
        proj = Project(name="P", root_path=str(repo), default_branch="main")
        db.add(proj)
        db.commit()
        task = Task(
            project_id=proj.id,
            name="Unowned edit",
            description="No ownership claim",
            role_required="backend_developer",
            status=TaskStatus.READY,
        )
        db.add(task)
        db.commit()

        buf = io.StringIO()
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=buf))
        assert term.orchestrator.permission_guard.mode == PermissionMode.AUTO_EDIT
        term._run_real_coding_turn("codex")
        assert "MISSING_WRITE_SCOPE" in buf.getvalue()
    finally:
        db.close()
        eng.dispose()


def test_policy_runtime_uses_secure_defaults_when_config_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rich.console import Console

    from app.tui.shell import AgentOSTerminal
    from app.workforce.permissions import PermissionMode

    home = tmp_path / "home"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()
    (paths.config_dir / "policy.json").write_text("{corrupt", encoding="utf-8")

    eng, sl = _make_stage2_db(tmp_path / "inv.db")
    db = sl()
    try:
        buf = io.StringIO()
        term = AgentOSTerminal(db, project_root=tmp_path, console=Console(file=buf))
        assert term.policy_warning == "POLICY_CONFIG_INVALID"
        assert term.orchestrator.permission_guard.mode == PermissionMode.ASK
        assert term.active_mode.value == "free_only"
        assert "POLICY_CONFIG_INVALID" in buf.getvalue()
    finally:
        db.close()
        eng.dispose()


def test_policy_paid_api_invariant_cannot_be_disabled(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    svc = PolicyService(app_paths=paths)
    svc.policy_path.write_text(
        json.dumps({"schema_version": 1, "allow_paid_api": True, "permission_mode": "ASK"}),
        encoding="utf-8",
    )
    with pytest.raises(PolicyConfigError) as exc:
        svc.load(strict=True)
    assert exc.value.reason_code == "POLICY_CONFIG_INVALID"
    cfg, warn = svc.load_with_status()
    assert warn == "POLICY_CONFIG_INVALID"
    assert cfg.allow_paid_api is False
    assert cfg.routing_mode == "FREE_ONLY"


def test_policy_set_plan_round_trips_and_requires_confirmation_when_widening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    paths = resolve_app_paths(agentos_home=home)
    svc = PolicyService(app_paths=paths)
    svc.save(PolicyConfig(permission_mode="READ_ONLY"), confirmed=False)

    runner = CliRunner()
    # READ_ONLY -> PLAN widens authority and must require confirmation.
    denied = runner.invoke(cli.app, ["policy", "set", "--permission-mode", "PLAN"])
    assert denied.exit_code == 2
    assert "POLICY_CHANGE_REQUIRES_CONFIRMATION" in denied.output
    assert svc.load().permission_mode == "READ_ONLY"

    accepted = runner.invoke(cli.app, ["policy", "set", "--permission-mode", "PLAN", "--confirm"])
    assert accepted.exit_code == 0
    assert svc.load().permission_mode == "PLAN"

    shown = runner.invoke(cli.app, ["policy", "show"])
    assert shown.exit_code == 0
    assert "PLAN" in shown.output

    # PLAN -> ASK also widens authority and requires confirmation.
    denied_ask = runner.invoke(cli.app, ["policy", "set", "--permission-mode", "ASK"])
    assert denied_ask.exit_code == 2
    assert "POLICY_CHANGE_REQUIRES_CONFIRMATION" in denied_ask.output
    assert svc.load().permission_mode == "PLAN"


def test_policy_routing_mode_overrides_legacy_audit_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rich.console import Console

    from app.database.models import AuditLog
    from app.tui.shell import AgentOSTerminal

    home = tmp_path / "home"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    PolicyService(app_paths=resolve_app_paths(agentos_home=home)).save(
        PolicyConfig(routing_mode="LOCAL_ONLY"), confirmed=False
    )

    eng, sl = _make_stage2_db(tmp_path / "route.db")
    db = sl()
    try:
        # Stale legacy audit row attempts to force FREE_ONLY.
        db.add(
            AuditLog(
                actor_type="human_cli",
                action="routing_mode_changed",
                resource_type="routing",
                resource_id="default",
                result="ok",
                metadata_json={"mode": "free_only"},
            )
        )
        db.commit()
        term = AgentOSTerminal(db, project_root=tmp_path, console=Console(file=io.StringIO()))
        assert term.active_mode.value == "local_only"
    finally:
        db.close()
        eng.dispose()


def test_policy_routing_mode_is_effective_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rich.console import Console

    from app.tui.shell import AgentOSTerminal

    home = tmp_path / "home"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    runner = CliRunner()
    res = runner.invoke(cli.app, ["policy", "set", "--routing-mode", "LOCAL_ONLY"])
    assert res.exit_code == 0

    eng, sl = _make_stage2_db(tmp_path / "restart.db")
    db = sl()
    try:
        term1 = AgentOSTerminal(db, project_root=tmp_path, console=Console(file=io.StringIO()))
        assert term1.active_mode.value == "local_only"
        term2 = AgentOSTerminal(db, project_root=tmp_path, console=Console(file=io.StringIO()))
        assert term2.active_mode.value == "local_only"
    finally:
        db.close()
        eng.dispose()


def test_policy_show_reports_effective_routing_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    runner = CliRunner()
    # Before policy.json exists -> default_fail_closed + FREE_ONLY.
    shown_default = runner.invoke(cli.app, ["policy", "show"])
    assert shown_default.exit_code == 0
    assert "FREE_ONLY" in shown_default.output
    assert "default_fail_closed" in shown_default.output

    # After policy.json persisted -> policy.json + LOCAL_ONLY.
    assert runner.invoke(cli.app, ["policy", "set", "--routing-mode", "LOCAL_ONLY"]).exit_code == 0
    shown_persisted = runner.invoke(cli.app, ["policy", "show"])
    assert shown_persisted.exit_code == 0
    assert "LOCAL_ONLY" in shown_persisted.output
    assert "policy.json" in shown_persisted.output


def test_free_only_remains_enforced_with_policy_and_audit_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rich.console import Console

    from app.database.models import AuditLog
    from app.tui.shell import AgentOSTerminal

    home = tmp_path / "home"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()
    # Even corrupt policy + paid audit entry must fail closed to free_only.
    (paths.config_dir / "policy.json").write_text('{"schema_version": 1, "allow_paid_api": true}')

    eng, sl = _make_stage2_db(tmp_path / "free.db")
    db = sl()
    try:
        db.add(
            AuditLog(
                actor_type="system",
                action="routing_mode_changed",
                resource_type="routing",
                resource_id="default",
                result="ok",
                metadata_json={"mode": "paid_fallback"},
            )
        )
        db.commit()
        term = AgentOSTerminal(db, project_root=tmp_path, console=Console(file=io.StringIO()))
        assert term.active_mode.value == "free_only"
        assert term.policy.allow_paid_api is False
        assert term.policy_warning == "POLICY_CONFIG_INVALID"
    finally:
        db.close()
        eng.dispose()


def test_policy_cannot_disable_immutable_shell_approval(tmp_path: Path) -> None:
    with pytest.raises((PolicyConfigError, ValidationError)):
        PolicyConfig(require_shell_approval=False)

    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    svc = PolicyService(app_paths=paths)
    svc.policy_path.write_text(
        json.dumps({"schema_version": 1, "require_shell_approval": False}),
        encoding="utf-8",
    )
    with pytest.raises(PolicyConfigError) as exc:
        svc.load(strict=True)
    assert exc.value.reason_code == "POLICY_CONFIG_INVALID"
    cfg, warn = svc.load_with_status()
    assert warn == "POLICY_CONFIG_INVALID"
    assert cfg.require_shell_approval is True


def test_policy_cannot_disable_immutable_protected_action_approval(tmp_path: Path) -> None:
    with pytest.raises((PolicyConfigError, ValidationError)):
        PolicyConfig(require_protected_action_approval=False)

    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    svc = PolicyService(app_paths=paths)
    svc.policy_path.write_text(
        json.dumps({"schema_version": 1, "require_protected_action_approval": False}),
        encoding="utf-8",
    )
    with pytest.raises(PolicyConfigError) as exc:
        svc.load(strict=True)
    assert exc.value.reason_code == "POLICY_CONFIG_INVALID"
    cfg, warn = svc.load_with_status()
    assert warn == "POLICY_CONFIG_INVALID"
    assert cfg.require_protected_action_approval is True


def test_policy_show_matches_effective_runtime_approval_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    runner = CliRunner()
    res = runner.invoke(cli.app, ["policy", "show"])
    assert res.exit_code == 0
    assert "immutable Stage 0" in res.output
    assert "require_shell_approval" in res.output
    assert "require_protected_action_approval" in res.output

    # CLI must no longer offer flags to turn off immutable approval gates.
    res_flag = runner.invoke(cli.app, ["policy", "set", "--no-require-shell-approval"])
    assert res_flag.exit_code != 0


def test_confirm_does_not_bypass_immutable_stage0_approval_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.workforce.permissions import PermissionGuard, PermissionMode

    home = tmp_path / "home"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    runner = CliRunner()
    # Even with --confirm, immutable flags cannot be disabled.
    res = runner.invoke(
        cli.app, ["policy", "set", "--no-require-protected-action-approval", "--confirm"]
    )
    assert res.exit_code != 0
    assert (
        PolicyService(app_paths=resolve_app_paths(agentos_home=home)).load().require_shell_approval
        is True
    )

    # And even under AUTO_EDIT, immutable Stage 0 actions always require approval.
    guard = PermissionGuard(PermissionMode.AUTO_EDIT)
    for action in ("protected_branch_merge", "integration_apply", "paid_api_call"):
        check = guard.check(action)
        assert check.allowed is False
        assert check.requires_confirmation is True
