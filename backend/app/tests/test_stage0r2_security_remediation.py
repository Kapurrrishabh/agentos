"""Stage 0R2 security and execution-safety remediation tests (F1–F7).

Implements every named regression test prescribed by NEXT_ACTIONS.md P0.1–P0.7
against real production code paths using disposable repos, temporary SQLite DBs,
and explicit in-memory test keyrings. Zero paid APIs, network calls, or live DB edits.
"""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from rich.console import Console
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.credentials.manager import CredentialManager
from app.database.models import (
    Base,
    Project,
    Task,
    TaskStatus,
)
from app.mcp.auth import (
    ALL_MCP_SCOPES,
    SCOPE_PROJECT_READ,
    SCOPE_PROJECT_SEARCH,
    MCPAuthError,
    MCPAuthManager,
)
from app.mcp.provider_configs import generate_mcp_config
from app.mcp.server import AgentOSMCPServer
from app.providers.antigravity.adapter import AntigravityACPProvider
from app.providers.codex.adapter import CodexSDKProvider
from app.providers.copilot.adapter import CopilotACPProvider
from app.services.workspace_service import WorkspaceService
from app.tui import shell as shell_module
from app.tui.shell import AgentOSTerminal
from app.workforce import permissions as permissions_module
from app.workforce.permissions import (
    PermissionGuard,
    PermissionMode,
    PermissionModeAuthority,
    PermissionModeCapability,
)
from app.workspaces.ownership import FileOwnershipManager, OwnershipScope


class InMemoryTestKeyring:
    """Explicit test-only keyring backend (never touches macOS Keychain)."""

    def __init__(self) -> None:
        self._store: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, username: str, password: str) -> None:
        self._store[(service, username)] = password

    def get_password(self, service: str, username: str) -> str | None:
        return self._store.get((service, username))

    def delete_password(self, service: str, username: str) -> None:
        self._store.pop((service, username), None)


def _make_db(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _git_bytes(cwd: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    ).stdout


def _init_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "r2@example.test")
    _git(repo, "config", "user.name", "Stage0R2 Test")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "allowed.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "src" / "other.py").write_text("OTHER = 1\n", encoding="utf-8")
    _git(repo, "add", "--", "src/allowed.py", "src/other.py")
    _git(repo, "commit", "-m", "initial")
    return _git(repo, "rev-parse", "HEAD")


def _fake_tty(answer: str, *, is_tty: bool = True):
    return SimpleNamespace(
        stdin=SimpleNamespace(isatty=lambda: is_tty, readline=lambda: answer),
        stdout=SimpleNamespace(isatty=lambda: is_tty, write=lambda s: len(s), flush=lambda: None),
    )


def _seed_project_task(db, repo: Path):
    proj = Project(name="R2Proj", root_path=str(repo), default_branch="main")
    db.add(proj)
    db.commit()
    task = Task(
        project_id=proj.id,
        name="R2 task",
        description="Edit src/allowed.py",
        role_required="backend_developer",
        status=TaskStatus.READY.value,
    )
    db.add(task)
    db.commit()
    return proj, task


# ---------------------------------------------------------------------------
# P0.1 — F1: ACP ownership fail-open closure
# ---------------------------------------------------------------------------


def test_acp_permission_denies_missing_owned_paths(tmp_path: Path) -> None:
    guard = PermissionGuard(PermissionMode.AUTO_EDIT)
    req = {"toolCall": {"title": "write file", "rawInput": {"path": "src/allowed.py"}}}
    res_none = guard.evaluate_acp_permission(
        req, allowed_write_root=str(tmp_path), owned_paths=None
    )
    res_empty = guard.evaluate_acp_permission(req, allowed_write_root=str(tmp_path), owned_paths=[])
    res_blanket = guard.evaluate_acp_permission(
        req, allowed_write_root=str(tmp_path), owned_paths=["**"]
    )
    assert res_none.allowed is False and res_none.reason_code == "MISSING_WRITE_SCOPE"
    assert res_empty.allowed is False and res_empty.reason_code == "MISSING_WRITE_SCOPE"
    assert res_blanket.allowed is False and res_blanket.reason_code == "OUTSIDE_OWNED_SCOPE"


def test_acp_permission_denies_missing_target_path(tmp_path: Path) -> None:
    guard = PermissionGuard(PermissionMode.AUTO_EDIT)
    req = {"toolCall": {"title": "write file", "rawInput": {}}}
    res = guard.evaluate_acp_permission(
        req, allowed_write_root=str(tmp_path), owned_paths=["src/allowed.py"]
    )
    assert res.allowed is False
    assert res.reason_code == "MISSING_TARGET_PATH"


def test_acp_permission_denies_unparseable_target(tmp_path: Path) -> None:
    guard = PermissionGuard(PermissionMode.AUTO_EDIT)
    for bad_val in (123, "", "   ", "src/a\x00b.py", ["src/allowed.py"]):
        req = {"toolCall": {"title": "patch file", "rawInput": {"path": bad_val}}}
        res = guard.evaluate_acp_permission(
            req, allowed_write_root=str(tmp_path), owned_paths=["src/allowed.py"]
        )
        assert res.allowed is False
        assert res.reason_code == "MISSING_TARGET_PATH"


def test_acp_permission_denies_outside_owned_scope(tmp_path: Path) -> None:
    guard = PermissionGuard(PermissionMode.AUTO_EDIT)
    bad_root = guard.evaluate_acp_permission(
        {"toolCall": {"title": "write file", "rawInput": {"path": "src/allowed.py"}}},
        allowed_write_root=str(tmp_path / "missing_root"),
        owned_paths=["src/allowed.py"],
    )
    assert bad_root.allowed is False and bad_root.reason_code == "INVALID_WRITE_ROOT"

    outside = guard.evaluate_acp_permission(
        {"toolCall": {"title": "write file", "rawInput": {"path": "src/other.py"}}},
        allowed_write_root=str(tmp_path),
        owned_paths=["src/allowed.py"],
    )
    assert outside.allowed is False and outside.reason_code == "OUTSIDE_OWNED_SCOPE"

    ok = guard.evaluate_acp_permission(
        {"toolCall": {"title": "write file", "rawInput": {"path": "src/allowed.py"}}},
        allowed_write_root=str(tmp_path),
        owned_paths=["src/allowed.py"],
    )
    assert ok.allowed is True


@pytest.mark.asyncio
async def test_antigravity_requires_explicit_write_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class _FakeTransport:
        def __init__(self, *_a, **_kw):
            pass

        async def initialize(self):
            return {}

        async def new_session(self, _cwd, _mcp=None):
            return {"sessionId": "agy-1"}

    monkeypatch.setattr("app.providers.antigravity.adapter.ACPTransport", _FakeTransport)
    adapter = AntigravityACPProvider(executable="agy")
    with pytest.raises(ValueError, match="INVALID_WRITE_ROOT"):
        await adapter.create_session(
            {
                "agentos_session_id": "s1",
                "cwd": str(tmp_path),
                "owned_paths": ["src/allowed.py"],
                "permission_mode": "AUTO_EDIT",
            }
        )
    with pytest.raises(ValueError, match="MISSING_WRITE_SCOPE"):
        await adapter.create_session(
            {
                "agentos_session_id": "s1",
                "cwd": str(tmp_path),
                "allowed_write_root": str(tmp_path),
                "permission_mode": "ASK",
            }
        )


@pytest.mark.asyncio
async def test_copilot_requires_explicit_write_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class _FakeTransport:
        def __init__(self, *_a, **_kw):
            pass

        async def initialize(self):
            return {}

        async def new_session(self, _cwd, _mcp=None):
            return {"sessionId": "cp-1"}

    monkeypatch.setattr("app.providers.copilot.adapter.ACPTransport", _FakeTransport)
    adapter = CopilotACPProvider(executable="copilot")
    with pytest.raises(ValueError, match="INVALID_WRITE_ROOT"):
        await adapter.create_session(
            {
                "agentos_session_id": "s1",
                "cwd": str(tmp_path),
                "owned_paths": ["src/allowed.py"],
                "permission_mode": "AUTO_EDIT",
            }
        )
    with pytest.raises(ValueError, match="MISSING_WRITE_SCOPE"):
        await adapter.create_session(
            {
                "agentos_session_id": "s1",
                "cwd": str(tmp_path),
                "allowed_write_root": str(tmp_path),
                "permission_mode": "ASK",
            }
        )


@pytest.mark.asyncio
async def test_copilot_auto_edit_does_not_allow_entire_workspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, object] = {}

    class _FakeTransport:
        def __init__(self, _exe, args, **kwargs):
            captured["args"] = args
            captured["resolver"] = kwargs["approval_resolver"]

        async def initialize(self):
            return {}

        async def new_session(self, _cwd, _mcp=None):
            return {"sessionId": "cp-2"}

    monkeypatch.setattr("app.providers.copilot.adapter.ACPTransport", _FakeTransport)
    adapter = CopilotACPProvider(executable="copilot")
    await adapter.create_session(
        {
            "agentos_session_id": "s1",
            "cwd": str(tmp_path),
            "allowed_write_root": str(tmp_path),
            "owned_paths": ["src/allowed.py"],
            "permission_mode": "AUTO_EDIT",
        }
    )
    args = captured["args"]
    assert f"--allow-tool=write({tmp_path.resolve()}/**)" not in args
    assert f"--allow-tool=write({tmp_path.resolve()}/src/allowed.py)" in args
    assert "--deny-tool=shell" in args
    resolver = captured["resolver"]
    ok = await resolver(
        {
            "toolCall": {"title": "write file", "rawInput": {"path": "src/allowed.py"}},
            "options": [{"optionId": "yes-1", "name": "Allow", "kind": "allow_once"}],
        }
    )
    denied = await resolver(
        {"toolCall": {"title": "write file", "rawInput": {"path": "src/other.py"}}}
    )
    assert ok["outcome"] == "selected" and "reject" not in str(ok) and "stop" not in str(ok)
    assert denied["outcome"] == "cancelled"


@pytest.mark.asyncio
async def test_codex_auto_edit_fails_closed_without_enforceable_write_scope(
    tmp_path: Path,
) -> None:
    adapter = CodexSDKProvider()
    adapter._sdk = SimpleNamespace(
        Sandbox=SimpleNamespace(read_only="ro", workspace_write="ww", full_access="fa"),
        ApprovalMode=SimpleNamespace(deny_all="da", auto_review="ar"),
    )
    with pytest.raises(ValueError, match="INVALID_WRITE_ROOT"):
        await adapter.create_session(
            {"agentos_session_id": "s1", "cwd": str(tmp_path), "permission_mode": "AUTO_EDIT"}
        )
    with pytest.raises(ValueError, match="MISSING_WRITE_SCOPE"):
        await adapter.create_session(
            {
                "agentos_session_id": "s1",
                "cwd": str(tmp_path),
                "allowed_write_root": str(tmp_path),
                "permission_mode": "AUTO_EDIT",
            }
        )


# ---------------------------------------------------------------------------
# P0.2 — F2: Codex ASK genuinely distinct from AUTO_EDIT
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_codex_ask_requires_human_approval(tmp_path: Path) -> None:
    adapter = CodexSDKProvider()
    adapter._sdk = SimpleNamespace(
        Sandbox=SimpleNamespace(read_only="ro", workspace_write="ww", full_access="fa"),
        ApprovalMode=SimpleNamespace(deny_all="da", auto_review="ar"),
    )
    with pytest.raises(ValueError, match="UNSUPPORTED_CODEX_ASK_MODE"):
        await adapter.create_session(
            {
                "agentos_session_id": "s1",
                "cwd": str(tmp_path),
                "allowed_write_root": str(tmp_path),
                "owned_paths": ["src/allowed.py"],
                "permission_mode": "ASK",
            }
        )


@pytest.mark.asyncio
async def test_codex_ask_denies_when_no_interactive_approval_channel(tmp_path: Path) -> None:
    adapter = CodexSDKProvider()
    adapter._sdk = SimpleNamespace(
        Sandbox=SimpleNamespace(read_only="ro", workspace_write="ww", full_access="fa"),
        ApprovalMode=SimpleNamespace(deny_all="da", auto_review="ar"),
    )
    with pytest.raises(ValueError, match="auto_review is not human approval"):
        await adapter.create_session(
            {"agentos_session_id": "s1", "cwd": str(tmp_path), "permission_mode": "ASK"}
        )


@pytest.mark.asyncio
async def test_codex_auto_edit_is_distinct_from_ask(tmp_path: Path) -> None:
    adapter = CodexSDKProvider()
    adapter._sdk = SimpleNamespace(
        Sandbox=SimpleNamespace(read_only="ro", workspace_write="ww", full_access="fa"),
        ApprovalMode=SimpleNamespace(deny_all="da", auto_review="ar"),
    )
    with pytest.raises(ValueError) as ask_exc:
        await adapter.create_session(
            {
                "agentos_session_id": "s1",
                "cwd": str(tmp_path),
                "allowed_write_root": str(tmp_path),
                "owned_paths": ["src/allowed.py"],
                "permission_mode": "ASK",
            }
        )
    with pytest.raises(ValueError) as auto_exc:
        await adapter.create_session(
            {
                "agentos_session_id": "s1",
                "cwd": str(tmp_path),
                "allowed_write_root": str(tmp_path),
                "owned_paths": ["src/allowed.py"],
                "permission_mode": "AUTO_EDIT",
            }
        )
    assert "UNSUPPORTED_CODEX_ASK_MODE" in str(ask_exc.value)
    assert "UNENFORCEABLE_WRITE_SCOPE" in str(auto_exc.value)


@pytest.mark.asyncio
async def test_codex_permission_mode_never_selects_full_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.providers.codex.adapter._codex_binary", lambda _c: "/bin/codex")
    seen: list[object] = []

    class _FakeCodex:
        def __init__(self, _cfg):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        async def thread_start(self, *, sandbox=None, approval_mode=None, **_kw):
            seen.append((sandbox, approval_mode))
            return SimpleNamespace(id="t1")

    adapter = CodexSDKProvider()
    adapter._sdk = SimpleNamespace(
        Sandbox=SimpleNamespace(read_only="ro", workspace_write="ww", full_access="fa"),
        ApprovalMode=SimpleNamespace(deny_all="da", auto_review="ar"),
        CodexConfig=lambda **kwargs: SimpleNamespace(**kwargs),
        AsyncCodex=_FakeCodex,
    )
    for mode in ("READ_ONLY", "PLAN"):
        await adapter.create_session(
            {"agentos_session_id": "s1", "cwd": str(tmp_path), "permission_mode": mode}
        )
    assert seen == [("ro", "da"), ("ro", "da")]
    assert all(sb != "fa" for sb, _am in seen)


@pytest.mark.asyncio
async def test_codex_rejects_unenforceable_ownership_scope(tmp_path: Path) -> None:
    adapter = CodexSDKProvider()
    adapter._sdk = SimpleNamespace(
        Sandbox=SimpleNamespace(read_only="ro", workspace_write="ww", full_access="fa"),
        ApprovalMode=SimpleNamespace(deny_all="da", auto_review="ar"),
    )
    with pytest.raises(ValueError, match="UNENFORCEABLE_WRITE_SCOPE"):
        await adapter.create_session(
            {
                "agentos_session_id": "s1",
                "cwd": str(tmp_path),
                "allowed_write_root": str(tmp_path),
                "owned_paths": ["src/allowed.py"],
                "permission_mode": "AUTO_EDIT",
            }
        )


# ---------------------------------------------------------------------------
# P0.3 — F3: TUI /run real governance and success criteria
# ---------------------------------------------------------------------------


def test_tui_ask_denies_without_interactive_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    engine, SessionLocal = _make_db(tmp_path / "tui_no_tty.db")
    db = SessionLocal()
    try:
        buf = io.StringIO()
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=buf))
        proj, task = _seed_project_task(db, repo)
        ws = WorkspaceService(db).create_or_resume(proj, task)
        FileOwnershipManager(db).claim(
            project_id=proj.id,
            scope=OwnershipScope(
                task_id=task.id, workspace_id=ws.id, write_paths=["src/allowed.py"]
            ),
        )
        term._mode_authority.set_mode(PermissionMode.ASK, actor="human_tui")
        launched = False

        class _NeverLaunch:
            async def create_session(self, _cfg):
                nonlocal launched
                launched = True
                raise AssertionError("must not launch without TTY ASK confirmation")

        monkeypatch.setattr("app.providers.codex.adapter.CodexSDKProvider", _NeverLaunch)
        with patch.object(shell_module, "sys", _fake_tty("y\n", is_tty=False)):
            term._run_real_coding_turn("codex")
        assert launched is False
        assert "non-interactive TTY" in buf.getvalue()
        db.refresh(task)
        assert task.status == TaskStatus.READY.value
    finally:
        db.close()
        engine.dispose()


def test_tui_ask_invokes_real_human_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    engine, SessionLocal = _make_db(tmp_path / "tui_ask_ok.db")
    db = SessionLocal()
    try:
        buf = io.StringIO()
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=buf))
        proj, task = _seed_project_task(db, repo)
        ws = WorkspaceService(db).create_or_resume(proj, task)
        FileOwnershipManager(db).claim(
            project_id=proj.id,
            scope=OwnershipScope(
                task_id=task.id, workspace_id=ws.id, write_paths=["src/allowed.py"]
            ),
        )
        term._mode_authority.set_mode(PermissionMode.ASK, actor="human_tui")
        called = False

        class _FakeProvider:
            async def create_session(self, cfg):
                nonlocal called
                called = True
                assert cfg["owned_paths"] == ["src/allowed.py"]
                return SimpleNamespace(provider_session_id="ps-ask")

            async def send_message(self, _psid, _prompt):
                return SimpleNamespace(exit_code=0, output="ok", provider_turn_id="t1", usage={})

            async def close_session(self, _psid):
                return None

        monkeypatch.setattr(
            "app.providers.antigravity.adapter.AntigravityACPProvider", _FakeProvider
        )
        with patch.object(shell_module, "sys", _fake_tty("y\n", is_tty=True)):
            term._run_real_coding_turn("antigravity")
        assert called is True
    finally:
        db.close()
        engine.dispose()


def test_tui_real_creates_ownership_claim_before_provider_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    engine, SessionLocal = _make_db(tmp_path / "tui_own_claim.db")
    db = SessionLocal()
    try:
        buf = io.StringIO()
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=buf))
        proj, task = _seed_project_task(db, repo)
        ws = WorkspaceService(db).create_or_resume(proj, task)
        FileOwnershipManager(db).claim(
            project_id=proj.id,
            scope=OwnershipScope(
                task_id=task.id, workspace_id=ws.id, write_paths=["src/allowed.py"]
            ),
        )
        term._mode_authority.set_mode(PermissionMode.AUTO_EDIT, actor="human_tui")
        seen_cfg: dict[str, object] = {}

        class _FakeProvider:
            async def create_session(self, cfg):
                seen_cfg.update(cfg)
                return SimpleNamespace(provider_session_id="ps-own")

            async def send_message(self, _psid, _prompt):
                return SimpleNamespace(exit_code=0, output="done", provider_turn_id="t1", usage={})

            async def close_session(self, _psid):
                return None

        monkeypatch.setattr(
            "app.providers.antigravity.adapter.AntigravityACPProvider", _FakeProvider
        )
        term._run_real_coding_turn("antigravity")
        assert seen_cfg["owned_paths"] == ["src/allowed.py"]
        assert (
            Path(str(seen_cfg["allowed_write_root"])).resolve() == Path(ws.worktree_path).resolve()
        )
    finally:
        db.close()
        engine.dispose()


def test_tui_real_denies_when_write_scope_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    engine, SessionLocal = _make_db(tmp_path / "tui_no_scope.db")
    db = SessionLocal()
    try:
        buf = io.StringIO()
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=buf))
        _proj, task = _seed_project_task(db, repo)
        term._mode_authority.set_mode(PermissionMode.AUTO_EDIT, actor="human_tui")

        class _NeverLaunch:
            async def create_session(self, _cfg):
                raise AssertionError("provider must not launch without declared ownership")

        monkeypatch.setattr(
            "app.providers.antigravity.adapter.AntigravityACPProvider", _NeverLaunch
        )
        term._run_real_coding_turn("antigravity")
        assert "MISSING_WRITE_SCOPE" in buf.getvalue()
        db.refresh(task)
        assert task.status == TaskStatus.READY.value
    finally:
        db.close()
        engine.dispose()


@pytest.mark.parametrize("bad_exit", [None, True, False, "0", 1, 2])
def test_tui_real_unknown_exit_code_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_exit: object
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    engine, SessionLocal = _make_db(tmp_path / f"tui_exit_{type(bad_exit).__name__}_{bad_exit}.db")
    db = SessionLocal()
    try:
        buf = io.StringIO()
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=buf))
        proj, task = _seed_project_task(db, repo)
        ws = WorkspaceService(db).create_or_resume(proj, task)
        FileOwnershipManager(db).claim(
            project_id=proj.id,
            scope=OwnershipScope(
                task_id=task.id, workspace_id=ws.id, write_paths=["src/allowed.py"]
            ),
        )
        term._mode_authority.set_mode(PermissionMode.AUTO_EDIT, actor="human_tui")

        class _FakeProvider:
            async def create_session(self, _cfg):
                return SimpleNamespace(provider_session_id="ps-bad")

            async def send_message(self, _psid, _prompt):
                return SimpleNamespace(exit_code=bad_exit, output="x", error="bad", usage={})

            async def close_session(self, _psid):
                return None

        monkeypatch.setattr(
            "app.providers.antigravity.adapter.AntigravityACPProvider", _FakeProvider
        )
        term._run_real_coding_turn("antigravity")
        db.refresh(task)
        assert task.status == TaskStatus.FAILED.value
    finally:
        db.close()
        engine.dispose()


def test_tui_real_blocked_checkpoint_does_not_accept_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    engine, SessionLocal = _make_db(tmp_path / "tui_blocked_cp.db")
    db = SessionLocal()
    try:
        buf = io.StringIO()
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=buf))
        proj, task = _seed_project_task(db, repo)
        ws = WorkspaceService(db).create_or_resume(proj, task)
        wt = Path(ws.worktree_path)
        FileOwnershipManager(db).claim(
            project_id=proj.id,
            scope=OwnershipScope(
                task_id=task.id, workspace_id=ws.id, write_paths=["src/allowed.py"]
            ),
        )
        term._mode_authority.set_mode(PermissionMode.AUTO_EDIT, actor="human_tui")

        class _FakeProvider:
            async def create_session(self, _cfg):
                return SimpleNamespace(provider_session_id="ps-sec")

            async def send_message(self, _psid, _prompt):
                (wt / "src" / "allowed.py").write_text(
                    "API_KEY = 'sk-test1234567890abcdefghijklmnop'\n", encoding="utf-8"
                )
                return SimpleNamespace(
                    exit_code=0, output="wrote file", provider_turn_id="t1", usage={}
                )

            async def close_session(self, _psid):
                return None

        monkeypatch.setattr(
            "app.providers.antigravity.adapter.AntigravityACPProvider", _FakeProvider
        )
        term._run_real_coding_turn("antigravity")
        db.refresh(task)
        assert task.status == TaskStatus.FAILED.value
        assert "Checkpoint blocked" in buf.getvalue()
        assert "Done in" not in buf.getvalue()
    finally:
        db.close()
        engine.dispose()


def test_tui_real_failed_run_never_checkpoints_unowned_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    engine, SessionLocal = _make_db(tmp_path / "tui_fail_unowned.db")
    db = SessionLocal()
    try:
        buf = io.StringIO()
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=buf))
        proj, task = _seed_project_task(db, repo)
        ws = WorkspaceService(db).create_or_resume(proj, task)
        wt = Path(ws.worktree_path)
        FileOwnershipManager(db).claim(
            project_id=proj.id,
            scope=OwnershipScope(
                task_id=task.id, workspace_id=ws.id, write_paths=["src/allowed.py"]
            ),
        )
        term._mode_authority.set_mode(PermissionMode.AUTO_EDIT, actor="human_tui")
        base_head = _git(wt, "rev-parse", "HEAD")

        class _FakeProvider:
            async def create_session(self, _cfg):
                return SimpleNamespace(provider_session_id="ps-unown")

            async def send_message(self, _psid, _prompt):
                (wt / "src" / "other.py").write_text("UNOWNED = 99\n", encoding="utf-8")
                return SimpleNamespace(exit_code=1, output="boom", error="fail", usage={})

            async def close_session(self, _psid):
                return None

        monkeypatch.setattr(
            "app.providers.antigravity.adapter.AntigravityACPProvider", _FakeProvider
        )
        term._run_real_coding_turn("antigravity")
        db.refresh(task)
        assert task.status == TaskStatus.FAILED.value
        assert _git(wt, "rev-parse", "HEAD") == base_head
        assert _git(wt, "diff", "--cached") == ""
    finally:
        db.close()
        engine.dispose()


def test_tui_real_successful_run_completes_only_after_valid_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    engine, SessionLocal = _make_db(tmp_path / "tui_ok.db")
    db = SessionLocal()
    try:
        buf = io.StringIO()
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=buf))
        proj, task = _seed_project_task(db, repo)
        ws = WorkspaceService(db).create_or_resume(proj, task)
        wt = Path(ws.worktree_path)
        FileOwnershipManager(db).claim(
            project_id=proj.id,
            scope=OwnershipScope(
                task_id=task.id, workspace_id=ws.id, write_paths=["src/allowed.py"]
            ),
        )
        term._mode_authority.set_mode(PermissionMode.AUTO_EDIT, actor="human_tui")
        base_head = _git(wt, "rev-parse", "HEAD")

        class _FakeProvider:
            async def create_session(self, _cfg):
                return SimpleNamespace(provider_session_id="ps-ok")

            async def send_message(self, _psid, _prompt):
                (wt / "src" / "allowed.py").write_text("VALUE = 2\n", encoding="utf-8")
                return SimpleNamespace(
                    exit_code=0, output="updated VALUE", provider_turn_id="t1", usage={}
                )

            async def close_session(self, _psid):
                return None

        monkeypatch.setattr(
            "app.providers.antigravity.adapter.AntigravityACPProvider", _FakeProvider
        )
        term._run_real_coding_turn("antigravity")
        db.refresh(task)
        assert task.status == TaskStatus.VERIFYING.value
        assert _git(wt, "rev-parse", "HEAD") != base_head
        assert "Done in" in buf.getvalue()
    finally:
        db.close()
        engine.dispose()


# ---------------------------------------------------------------------------
# P0.4 — F4: Transactional Git staging and index preservation
# ---------------------------------------------------------------------------


def _setup_ws(tmp_path: Path, name: str, write_paths: list[str] | None = None):
    repo = tmp_path / name
    _init_repo(repo)
    engine, SessionLocal = _make_db(tmp_path / f"{name}.db")
    db = SessionLocal()
    proj, task = _seed_project_task(db, repo)
    svc = WorkspaceService(db)
    ws = svc.create_or_resume(proj, task)
    if write_paths:
        FileOwnershipManager(db).claim(
            project_id=proj.id,
            scope=OwnershipScope(task_id=task.id, workspace_id=ws.id, write_paths=write_paths),
        )
    return engine, db, svc, ws, Path(ws.worktree_path)


def test_staging_rejects_preexisting_staged_sensitive_file(tmp_path: Path) -> None:
    eng, db, svc, ws, wt = _setup_ws(tmp_path, "pre_sens", ["src/allowed.py"])
    try:
        (wt / ".env").write_text("GROQ_API_KEY=gsk_test1234567890abcdefghijklmnop\n")
        _git(wt, "add", "-f", "--", ".env")
        before = _git_bytes(wt, "ls-files", "--stage", "-z")
        (wt / "src" / "allowed.py").write_text("VALUE = 2\n")
        res = svc.checkpoint_successful_changes(ws)
        assert res["checkpointed"] is False
        assert res["blocked_reason"] == "PREEXISTING_INDEX_NOT_EMPTY"
        assert _git_bytes(wt, "ls-files", "--stage", "-z") == before
    finally:
        db.close()
        eng.dispose()


def test_staging_rejects_preexisting_staged_unowned_file(tmp_path: Path) -> None:
    eng, db, svc, ws, wt = _setup_ws(tmp_path, "pre_unown", ["src/allowed.py"])
    try:
        (wt / "src" / "other.py").write_text("USER_STAGED = True\n")
        _git(wt, "add", "--", "src/other.py")
        before = _git_bytes(wt, "ls-files", "--stage", "-z")
        (wt / "src" / "allowed.py").write_text("VALUE = 2\n")
        res = svc.checkpoint_successful_changes(ws)
        assert res["checkpointed"] is False
        assert res["blocked_reason"] == "PREEXISTING_INDEX_NOT_EMPTY"
        assert _git_bytes(wt, "ls-files", "--stage", "-z") == before
    finally:
        db.close()
        eng.dispose()


def test_staging_preserves_preexisting_index_on_secret_failure(tmp_path: Path) -> None:
    eng, db, svc, ws, wt = _setup_ws(tmp_path, "pre_sec", ["src/allowed.py"])
    try:
        (wt / "user_note.txt").write_text("user staged\n")
        _git(wt, "add", "--", "user_note.txt")
        before = _git_bytes(wt, "ls-files", "--stage", "-z")
        (wt / "src" / "allowed.py").write_text("KEY = 'sk-test1234567890abcdefghijklmnop'\n")
        res = svc.preserve_failed_changes(ws)
        assert res["checkpointed"] is False
        assert res["blocked_reason"] == "PREEXISTING_INDEX_NOT_EMPTY"
        assert _git_bytes(wt, "ls-files", "--stage", "-z") == before
    finally:
        db.close()
        eng.dispose()


def test_staging_preserves_preexisting_index_on_policy_failure(tmp_path: Path) -> None:
    eng, db, svc, ws, wt = _setup_ws(tmp_path, "pre_pol", ["src/allowed.py"])
    try:
        (wt / "user_work.txt").write_text("keep staged\n")
        _git(wt, "add", "--", "user_work.txt")
        before = _git_bytes(wt, "ls-files", "--stage", "-z")
        (wt / "cert.pem").write_text("PEM")
        res = svc.checkpoint_successful_changes(ws)
        assert res["checkpointed"] is False
        assert res["blocked_reason"] == "PREEXISTING_INDEX_NOT_EMPTY"
        assert _git_bytes(wt, "ls-files", "--stage", "-z") == before
    finally:
        db.close()
        eng.dispose()


def test_staging_never_uses_unqualified_git_reset(tmp_path: Path) -> None:
    source = Path(
        "/Users/rishabhkapur/Desktop/agentos/backend/app/services/workspace_service.py"
    ).read_text(encoding="utf-8")
    assert '["git", "reset", "--"]' not in source
    assert '"add", "-A"' not in source


def test_staging_rejects_unowned_changed_files(tmp_path: Path) -> None:
    eng, db, svc, ws, wt = _setup_ws(tmp_path, "unown_chg", ["src/allowed.py"])
    try:
        (wt / "src" / "other.py").write_text("UNOWNED = True\n")
        res = svc.checkpoint_successful_changes(ws)
        assert res["checkpointed"] is False
        assert res["blocked_reason"] == "OUTSIDE_OWNED_SCOPE"
        assert _git(wt, "diff", "--cached") == ""
    finally:
        db.close()
        eng.dispose()


def test_staging_validates_complete_staged_path_set(tmp_path: Path) -> None:
    eng, db, svc, ws, wt = _setup_ws(tmp_path, "full_set", ["src/allowed.py"])
    try:
        (wt / "src" / "allowed.py").write_text("VALUE = 5\n")
        orig_git = svc._git

        def _inject_extra(cwd: Path, *args: str) -> str:
            out = orig_git(cwd, *args)
            if args[0] == "add":
                (wt / "src" / "sneaky.py").write_text("SNEAKY = 1\n")
                subprocess.run(["git", "add", "--", "src/sneaky.py"], cwd=cwd, check=True)
            return out

        with patch.object(svc, "_git", side_effect=_inject_extra):
            res = svc.checkpoint_successful_changes(ws)
        assert res["checkpointed"] is False
        assert res["blocked_reason"] in {"UNEXPECTED_STAGED_PATH", "INDEX_ROLLBACK_FAILED"}
    finally:
        db.close()
        eng.dispose()


def test_staging_preserves_index_when_rollback_fails(tmp_path: Path) -> None:
    eng, db, svc, ws, wt = _setup_ws(tmp_path, "rb_fail", ["src/allowed.py"])
    try:
        (wt / "src" / "allowed.py").write_text("VALUE = 9\n")
        with (
            patch.object(
                svc, "_rollback_staged_paths", return_value=(False, "INDEX_ROLLBACK_FAILED")
            ),
            patch.object(svc.redactor, "contains_secret", side_effect=[False, True]),
        ):
            res = svc.checkpoint_successful_changes(ws)
        assert res["checkpointed"] is False
        assert res["blocked_reason"] == "INDEX_ROLLBACK_FAILED"
        assert res["index_restored"] is False
    finally:
        db.close()
        eng.dispose()


# ---------------------------------------------------------------------------
# P0.5 & P0.6 — F5 (live revocation/rotation) & F6 (caller possession)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_running_mcp_server_rejects_cross_session_revocation(tmp_path: Path) -> None:
    eng, SessionLocal = _make_db(tmp_path / "mcp_rev.db")
    s1 = SessionLocal()
    s2 = SessionLocal()
    try:
        proj = Project(name="P", root_path=str(tmp_path), default_branch="main")
        s1.add(proj)
        s1.commit()
        keyring = InMemoryTestKeyring()
        cm1 = CredentialManager(s1, keyring_backend=keyring, allow_test_backend=True)
        auth1 = MCPAuthManager(s1, credential_manager=cm1)
        ctx = auth1.issue_capability(
            client_id="c1",
            project_id=proj.id,
            scopes={SCOPE_PROJECT_READ, SCOPE_PROJECT_SEARCH},
            ttl_seconds=3600,
        )
        server = AgentOSMCPServer(s1, auth_context=ctx, credential_manager=cm1)
        ok = await server.call_tool("search_project_files", {"project_id": proj.id, "query": "x"})
        assert ok["isError"] is False

        # Revoke from a completely separate DB session while server stays running.
        cm2 = CredentialManager(s2, keyring_backend=keyring, allow_test_backend=True)
        MCPAuthManager(s2, credential_manager=cm2).revoke_capability(ctx.credential_ref)

        denied = await server.call_tool(
            "search_project_files", {"project_id": proj.id, "query": "x"}
        )
        assert denied["isError"] is True
        assert "revoked" in denied["content"][0]["text"].lower()
    finally:
        s1.close()
        s2.close()
        eng.dispose()


@pytest.mark.asyncio
async def test_running_mcp_server_rejects_credential_rotation(tmp_path: Path) -> None:
    eng, SessionLocal = _make_db(tmp_path / "mcp_rot.db")
    s1 = SessionLocal()
    s2 = SessionLocal()
    try:
        proj = Project(name="P", root_path=str(tmp_path), default_branch="main")
        s1.add(proj)
        s1.commit()
        keyring = InMemoryTestKeyring()
        cm1 = CredentialManager(s1, keyring_backend=keyring, allow_test_backend=True)
        auth1 = MCPAuthManager(s1, credential_manager=cm1)
        ctx = auth1.issue_capability(
            client_id="c1",
            project_id=proj.id,
            scopes={SCOPE_PROJECT_READ, SCOPE_PROJECT_SEARCH},
            ttl_seconds=3600,
        )
        server = AgentOSMCPServer(s1, auth_context=ctx, credential_manager=cm1)
        ok = await server.call_tool("search_project_files", {"project_id": proj.id, "query": "x"})
        assert ok["isError"] is False

        # Rotate capability in session 2 -> running server holding old rotation_count MUST reject!
        cm2 = CredentialManager(s2, keyring_backend=keyring, allow_test_backend=True)
        MCPAuthManager(s2, credential_manager=cm2).issue_capability(
            client_id="c1",
            project_id=proj.id,
            scopes={SCOPE_PROJECT_READ, SCOPE_PROJECT_SEARCH},
            ttl_seconds=3600,
        )
        denied = await server.call_tool(
            "search_project_files", {"project_id": proj.id, "query": "x"}
        )
        assert denied["isError"] is True
        assert "rotated" in denied["content"][0]["text"].lower()
    finally:
        s1.close()
        s2.close()
        eng.dispose()


@pytest.mark.asyncio
async def test_mcp_auth_denies_when_persisted_state_cannot_be_refreshed(tmp_path: Path) -> None:
    from sqlalchemy.exc import OperationalError

    eng, SessionLocal = _make_db(tmp_path / "mcp_dberr.db")
    db = SessionLocal()
    try:
        proj = Project(name="P", root_path=str(tmp_path), default_branch="main")
        db.add(proj)
        db.commit()
        keyring = InMemoryTestKeyring()
        cm = CredentialManager(db, keyring_backend=keyring, allow_test_backend=True)
        ctx = MCPAuthManager(db, credential_manager=cm).issue_capability(
            client_id="c1",
            project_id=proj.id,
            scopes=ALL_MCP_SCOPES,
            ttl_seconds=3600,
        )
        project_id = proj.id
        server = AgentOSMCPServer(db, auth_context=ctx, credential_manager=cm)
        with patch.object(db, "execute", side_effect=OperationalError("stmt", {}, Exception())):
            denied = await server.call_tool(
                "search_project_files", {"project_id": project_id, "query": "x"}
            )
        assert denied["isError"] is True
        assert "could not be refreshed" in denied["content"][0]["text"].lower()
    finally:
        db.close()
        eng.dispose()


@pytest.mark.asyncio
async def test_mcp_auth_does_not_treat_credential_ref_as_bearer_secret(tmp_path: Path) -> None:
    eng, SessionLocal = _make_db(tmp_path / "mcp_f6.db")
    db = SessionLocal()
    try:
        proj = Project(name="P", root_path=str(tmp_path), default_branch="main")
        db.add(proj)
        db.commit()
        keyring = InMemoryTestKeyring()
        cm = CredentialManager(db, keyring_backend=keyring, allow_test_backend=True)
        auth = MCPAuthManager(db, credential_manager=cm)
        ctx = auth.issue_capability(
            client_id="c1",
            project_id=proj.id,
            scopes={SCOPE_PROJECT_READ, SCOPE_PROJECT_SEARCH},
            ttl_seconds=3600,
        )
        # credential_ref alone must fail closed!
        with pytest.raises(MCPAuthError) as exc_info:
            auth.authenticate(ctx.credential_ref)
        assert exc_info.value.reason_code == "MCP_CALLER_TOKEN_REQUIRED"

        # Stdio handshake: unauthenticated -> rejected; bad token -> -32001; real token -> accepted.
        server = AgentOSMCPServer(db, auth_context=None, credential_manager=cm)
        unauth = await server.call_tool(
            "search_project_files", {"project_id": proj.id, "query": "x"}
        )
        assert unauth["isError"] is True

        bad_hs = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "agentos/authenticate",
                "params": {"credential_ref": ctx.credential_ref, "token": "wrong"},
            }
        )
        assert bad_hs is not None and bad_hs["error"]["code"] == -32001

        svc_name, acct_name = CredentialManager._keychain_coords(
            "mcp_client", MCPAuthManager.credential_name("c1", proj.id)
        )
        raw_secret = keyring.get_password(svc_name, acct_name)
        assert raw_secret
        ok_hs = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "agentos/authenticate",
                "params": {"credential_ref": ctx.credential_ref, "token": raw_secret},
            }
        )
        assert ok_hs is not None and ok_hs["result"]["authenticated"] is True
        ok_call = await server.call_tool(
            "search_project_files", {"project_id": proj.id, "query": "x"}
        )
        assert ok_call["isError"] is False
    finally:
        db.close()
        eng.dispose()


def test_mcp_credential_secrets_never_enter_config_or_logs(tmp_path: Path) -> None:
    eng, SessionLocal = _make_db(tmp_path / "mcp_nosec.db")
    db = SessionLocal()
    try:
        proj = Project(name="P", root_path=str(tmp_path), default_branch="main")
        db.add(proj)
        db.commit()
        keyring = InMemoryTestKeyring()
        cm = CredentialManager(db, keyring_backend=keyring, allow_test_backend=True)
        auth = MCPAuthManager(db, credential_manager=cm)
        ctx = auth.issue_capability(
            client_id="c1",
            project_id=proj.id,
            scopes={SCOPE_PROJECT_READ},
            ttl_seconds=3600,
        )
        svc_name, acct_name = CredentialManager._keychain_coords(
            "mcp_client", MCPAuthManager.credential_name("c1", proj.id)
        )
        raw_secret = keyring.get_password(svc_name, acct_name)
        assert raw_secret
        for provider in ("antigravity", "codex", "copilot"):
            cfg = generate_mcp_config(
                provider, backend_cwd=str(tmp_path), credential_ref=ctx.credential_ref
            )
            assert raw_secret not in json.dumps(cfg)
            assert ctx.credential_ref in json.dumps(cfg)
        assert raw_secret not in json.dumps(ctx.model_dump(mode="json"))
        # DB row contains digest only, never raw token.
        from app.database.models import ProviderCredential

        row = db.query(ProviderCredential).first()
        assert row is not None
        assert raw_secret not in json.dumps(row.metadata_json)
    finally:
        db.close()
        eng.dispose()


# ---------------------------------------------------------------------------
# P0.7 — F7: Permission-mode self-grant prevention
# ---------------------------------------------------------------------------


def test_agent_cannot_elevate_permission_mode_with_human_actor_label() -> None:
    # No public module-level capability minting function exists anymore (F7).
    assert not hasattr(permissions_module, "issue_human_mode_capability")

    guard = PermissionGuard(PermissionMode.READ_ONLY)
    for spoofed in ("user", "human", "human_cli", "human_tui", "cli_user", "worker"):
        with pytest.raises(PermissionError, match="MODE_CAPABILITY_REQUIRED"):
            guard.set_mode(PermissionMode.AUTO_EDIT, actor=spoofed)
    with pytest.raises(PermissionError):
        PermissionModeCapability(_marker=object(), _guard_token=object(), origin="forged")
    with pytest.raises(PermissionError):
        PermissionModeAuthority(
            _marker=object(), guard=guard, guard_token=object(), origin="forged"
        )

    # Single-binding authority can only be claimed ONCE per PermissionGuard.
    authority = guard.claim_control_plane_authority(origin="cli_test")
    with pytest.raises(PermissionError, match="MODE_AUTHORITY_ALREADY_BOUND"):
        guard.claim_control_plane_authority(origin="human_cli")

    # Capability bound to Guard A cannot elevate Guard B.
    other_guard = PermissionGuard(PermissionMode.READ_ONLY)
    cap_a = authority._issue()
    with pytest.raises(PermissionError, match="MODE_CAPABILITY_WRONG_GUARD"):
        other_guard.set_mode(PermissionMode.AUTO_EDIT, actor="human_cli", capability=cap_a)

    # Single-use capability works once on its bound guard and cannot be replayed.
    assert (
        guard.set_mode(PermissionMode.ASK, actor="human_cli", capability=cap_a)
        == PermissionMode.ASK
    )
    with pytest.raises(PermissionError, match="MODE_CAPABILITY_REUSED"):
        guard.set_mode(PermissionMode.AUTO_EDIT, actor="human_cli", capability=cap_a)
    assert guard.mode == PermissionMode.ASK


def test_tui_terminal_blocks_untrusted_authority_claim_and_allows_slash_permission(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "tui_auth"
    _init_repo(repo)
    eng, SessionLocal = _make_db(tmp_path / "tui_auth.db")
    db = SessionLocal()
    try:
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=io.StringIO()))
        # Untrusted code holding orchestrator.permission_guard cannot claim authority.
        with pytest.raises(PermissionError, match="MODE_AUTHORITY_ALREADY_BOUND"):
            term.orchestrator.permission_guard.claim_control_plane_authority(origin="worker")
        assert term.orchestrator.permission_guard.mode == PermissionMode.ASK
        # Trusted TUI human slash command succeeds.
        term._handle_slash("/permission AUTO_EDIT")
        assert term.orchestrator.permission_guard.mode == PermissionMode.AUTO_EDIT
    finally:
        db.close()
        eng.dispose()


def test_tui_real_denies_mismatched_and_expired_ownership_claims_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from app.database.models import FileOwnership

    repo = tmp_path / "tui_claims"
    _init_repo(repo)
    eng, SessionLocal = _make_db(tmp_path / "tui_claims.db")
    db = SessionLocal()
    try:
        buf = io.StringIO()
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=buf))
        proj, task = _seed_project_task(db, repo)
        other_task = Task(
            project_id=proj.id,
            name="Other",
            description="Other",
            role_required="backend_developer",
            status=TaskStatus.BLOCKED.value,
        )
        db.add(other_task)
        db.commit()
        ws = WorkspaceService(db).create_or_resume(proj, task)
        term._mode_authority.set_mode(PermissionMode.AUTO_EDIT, actor="human_tui")

        class _NeverLaunch:
            async def create_session(self, _cfg):
                raise AssertionError("provider must never launch on invalid/expired claim")

        monkeypatch.setattr(
            "app.providers.antigravity.adapter.AntigravityACPProvider", _NeverLaunch
        )

        # 1. Claim belonging to another task -> denied before launch.
        bad_task_claim = FileOwnership(
            project_id=proj.id,
            workspace_id=ws.id,
            task_id=other_task.id,
            path_pattern="src/allowed.py",
            normalized_path="src/allowed.py",
            entry_kind="file",
            access_mode="write",
            status="active",
        )
        db.add(bad_task_claim)
        db.commit()
        term._run_real_coding_turn("antigravity")
        assert "OWNERSHIP_TASK_MISMATCH" in buf.getvalue()
        db.delete(bad_task_claim)
        db.commit()

        # 2. Expired claim -> denied before launch.
        buf.truncate(0)
        buf.seek(0)
        expired_claim = FileOwnership(
            project_id=proj.id,
            workspace_id=ws.id,
            task_id=task.id,
            path_pattern="src/allowed.py",
            normalized_path="src/allowed.py",
            entry_kind="file",
            access_mode="write",
            status="active",
            expires_at=datetime.now(UTC) - timedelta(seconds=5),
        )
        db.add(expired_claim)
        db.commit()
        term._run_real_coding_turn("antigravity")
        assert "OWNERSHIP_EXPIRED" in buf.getvalue()
        db.delete(expired_claim)
        db.commit()

        # 3. Claim already pinned to a different session -> denied before launch.
        from app.database.models import Agent, Provider
        from app.database.models import Session as SessionRow

        foreign_provider = Provider(provider_type="foreign-p", display_name="Foreign")
        foreign_agent = Agent(logical_role="foreign-role", display_name="Foreign Agent")
        db.add_all([foreign_provider, foreign_agent])
        db.commit()
        foreign_session = SessionRow(
            agent_id=foreign_agent.id,
            provider_id=foreign_provider.id,
            project_id=proj.id,
            task_id=task.id,
        )
        db.add(foreign_session)
        db.commit()
        buf.truncate(0)
        buf.seek(0)
        foreign_session_claim = FileOwnership(
            project_id=proj.id,
            workspace_id=ws.id,
            task_id=task.id,
            session_id=foreign_session.id,
            path_pattern="src/allowed.py",
            normalized_path="src/allowed.py",
            entry_kind="file",
            access_mode="write",
            status="active",
        )
        db.add(foreign_session_claim)
        db.commit()
        term._run_real_coding_turn("antigravity")
        assert "OWNERSHIP_SESSION_MISMATCH" in buf.getvalue()
        db.delete(foreign_session_claim)
        db.commit()

        # 4. Valid unbound claim gets bound to the exact worker.session_id before launch.
        bound_claim = FileOwnership(
            project_id=proj.id,
            workspace_id=ws.id,
            task_id=task.id,
            session_id=None,
            path_pattern="src/allowed.py",
            normalized_path="src/allowed.py",
            entry_kind="file",
            access_mode="write",
            status="active",
        )
        db.add(bound_claim)
        db.commit()
        captured_sid: dict[str, str] = {}

        class _CaptureProvider:
            async def create_session(self, cfg):
                captured_sid["sid"] = str(cfg["agentos_session_id"])
                return SimpleNamespace(provider_session_id="ps-bound")

            async def send_message(self, _psid, _prompt):
                return SimpleNamespace(exit_code=0, output="ok", provider_turn_id="t1", usage={})

            async def close_session(self, _psid):
                return None

        monkeypatch.setattr(
            "app.providers.antigravity.adapter.AntigravityACPProvider", _CaptureProvider
        )
        term._run_real_coding_turn("antigravity")
        db.refresh(bound_claim)
        assert captured_sid["sid"]
        assert bound_claim.session_id == captured_sid["sid"]
    finally:
        db.close()
        eng.dispose()
