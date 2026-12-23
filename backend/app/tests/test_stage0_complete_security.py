"""Complete Stage 0 P0 security & execution-safety regression suite.

Covers CON-01, CON-02, CON-03, CON-10, CON-11, and shared SecretRedactor
integration with zero paid API calls, zero network calls, and zero mutations
to the live ``backend/agentos.db``.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shlex
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.credentials.manager import CredentialManager
from app.database.models import (
    Agent,
    Base,
    Project,
    Task,
    TaskStatus,
    Workspace,
)
from app.database.models import Session as SessionRow
from app.inference.context_manager import ContextManager
from app.mcp.auth import (
    ALL_MCP_SCOPES,
    SCOPE_MEMORY_READ,
    SCOPE_MODEL_READ,
    SCOPE_PROJECT_READ,
    SCOPE_PROJECT_SEARCH,
    MCPAuthError,
    MCPAuthManager,
    MCPClientContext,
)
from app.mcp.provider_configs import generate_mcp_config
from app.mcp.server import AgentOSMCPServer
from app.memory.coordinator import (
    MemoryConflictError,
    MemoryCoordinator,
    MemorySecurityError,
    MemoryUpdateProposalInput,
)
from app.memory.markdown_store import MarkdownMemoryStore
from app.providers.acp_client import ACPTransport
from app.providers.antigravity.adapter import AntigravityACPProvider
from app.providers.codex.adapter import CodexSDKProvider
from app.providers.copilot.adapter import CopilotACPProvider
from app.security.env_policy import EnvProfile, SubprocessEnvSanitizer
from app.security.redaction import SecretRedactor
from app.services.workspace_service import WorkspaceService
from app.tools.dev_tools import SharedDevToolService
from app.tui.shell import AgentOSTerminal
from app.workforce.permissions import PermissionGuard, PermissionMode
from app.workspaces.ownership import FileOwnershipManager, OwnershipScope, paths_overlap
from app.workspaces.verification import VerificationCommand, VerificationRunner
from app.workspaces.verification_approval import (
    VerificationApprovalService,
    VerificationCommandBinding,
    prompt_verification_approval,
)

# Option IDs belong to the agent; only ``kind`` has a fixed meaning.
ACP_OPTIONS = [
    {"optionId": "always-9", "name": "Always allow", "kind": "allow_always"},
    {"optionId": "proceed-1", "name": "Allow", "kind": "allow_once"},
    {"optionId": "stop-1", "name": "Deny", "kind": "reject_once"},
]
# "selected" alone says nothing: the agent's own "Deny" is selected as well.
DENIED = {"outcome": "selected", "optionId": "stop-1"}


# ---------------------------------------------------------------------------
# Reusable synthetic secret corpus (intentionally fake, pattern-matched tokens)
# ---------------------------------------------------------------------------

SYNTHETIC_SECRETS: tuple[str, ...] = (
    "sk-test1234567890abcdefghijklmnop",
    "gsk_test1234567890abcdefghijklmnop",
    "AIzaSyTest1234567890ABCDEFGHIJKLMN",
    "nvapi-test1234567890abcdefghijklmnop",
    "ghp_1234567890abcdefghijklmnopqrstuvwxyz12",
    "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAtest\n-----END RSA PRIVATE KEY-----",
    "GROQ_API_KEY=synthetic_secret_value_12345",
    "OPENAI_API_KEY=synthetic_openai_val_67890",
    "GITHUB_TOKEN=synthetic_gh_token_abcdef",
)


class InMemoryTestKeyring:
    """Minimal in-memory keyring stub used only with ``allow_test_backend=True``."""

    def __init__(self, *, fail_reads: bool = False) -> None:
        self._store: dict[tuple[str, str], str] = {}
        self.fail_reads = fail_reads

    def set_password(self, service: str, username: str, password: str) -> None:
        self._store[(service, username)] = password

    def get_password(self, service: str, username: str) -> str | None:
        if self.fail_reads:
            raise RuntimeError("keychain locked")
        return self._store.get((service, username))

    def delete_password(self, service: str, username: str) -> None:
        self._store.pop((service, username), None)


def _make_db(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _init_repo(repo: Path, *, with_gitignore: bool = False) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "stage0@example.test")
    _git(repo, "config", "user.name", "Stage0 Test")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    if with_gitignore:
        (repo / ".gitignore").write_text("__pycache__/\n*.pyc\n", encoding="utf-8")
    _git(repo, "add", "--", "src/app.py")
    if with_gitignore:
        _git(repo, "add", "--", ".gitignore")
    _git(repo, "commit", "-m", "initial")
    return _git(repo, "rev-parse", "HEAD")


def _approve_binding(db, repo: Path, cmd: VerificationCommand, task_id: str | None = None):
    cfg_sha = hashlib.sha256(
        json.dumps([cmd.model_dump(mode="json")], sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    binding = VerificationCommandBinding.create(
        canonical_repo_root=str(repo.resolve()),
        config_sources=("explicit",),
        config_sha256=cfg_sha,
        executable_path=str(Path(sys.executable).resolve()),
        argv=shlex.split(cmd.command or ""),
        canonical_working_dir=str(repo.resolve()),
        scopes=(cmd.check_type,),
        redactor=SecretRedactor(),
    )
    from app.workspaces import verification_approval as va_module

    svc = VerificationApprovalService(db)
    req = svc.request_approval(binding, task_id=task_id, requested_by="stage0-test")
    fake_tty = SimpleNamespace(
        stdin=SimpleNamespace(isatty=lambda: True, readline=lambda: "y\n"),
        stdout=SimpleNamespace(isatty=lambda: True, write=lambda _s: len(_s), flush=lambda: None),
    )
    with patch.object(va_module, "sys", fake_tty):
        confirmation = prompt_verification_approval(req)
    assert confirmation is not None
    granted = svc.grant_approval(
        req.id, approved_by="alice", confirmation=confirmation, actor_type="human_cli"
    )
    return binding, granted


def _seed_project_pair(db, tmp_path: Path):
    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    _init_repo(repo_a)
    _init_repo(repo_b)
    (repo_a / "src" / "secret_note.py").write_text("TOKEN = 'alpha'\n", encoding="utf-8")
    (repo_b / "src" / "beta.py").write_text("TOKEN = 'beta'\n", encoding="utf-8")
    (repo_a / ".env").write_text("GROQ_API_KEY=gsk_test1234567890abcdefghijklmnop\n")
    (repo_a / ".ENV").write_text("OPENAI_API_KEY=sk-test1234567890abcdefghijklmnop\n")
    (repo_a / ".env.local").write_text("GEMINI_API_KEY=AIzaSyTest1234567890ABCDEFGHIJKLMN\n")
    (repo_a / "id_rsa").write_text(SYNTHETIC_SECRETS[5])
    (repo_a / "cert.pem").write_text("PEM")
    (repo_a / "priv.key").write_text("KEY")
    (repo_a / "credentials.json").write_text('{"api_key": "sk-test1234567890abcdefghijklmnop"}')
    (repo_a / "local.db").write_bytes(b"sqlite")

    outside = tmp_path / "outside.txt"
    outside.write_text("outside secret", encoding="utf-8")
    link = repo_a / "escape_link.txt"
    link.symlink_to(outside)

    proj_a = Project(name="ProjA", root_path=str(repo_a), default_branch="main")
    proj_b = Project(name="ProjB", root_path=str(repo_b), default_branch="main")
    db.add_all([proj_a, proj_b])
    db.commit()

    task_a = Task(project_id=proj_a.id, name="TaskA", description="A", role_required="implementer")
    task_b = Task(project_id=proj_b.id, name="TaskB", description="B", role_required="implementer")
    db.add_all([task_a, task_b])
    db.commit()

    ws_a = Workspace(
        project_id=proj_a.id,
        task_id=task_a.id,
        branch_name="agentos/task-a",
        worktree_path=str(repo_a),
        status="active",
    )
    ws_b = Workspace(
        project_id=proj_b.id,
        task_id=task_b.id,
        branch_name="agentos/task-b",
        worktree_path=str(repo_b),
        status="active",
    )
    db.add_all([ws_a, ws_b])
    db.commit()
    return proj_a, proj_b, repo_a, repo_b, task_a, task_b, ws_a, ws_b


# ---------------------------------------------------------------------------
# CON-01: Verification approval stale-session cross-session revocation
# ---------------------------------------------------------------------------


def test_stale_approved_session_cannot_execute_after_cross_session_revoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    marker = tmp_path / "must_not_exist.txt"
    cmd = VerificationCommand(
        check_type="unit_tests",
        command=(
            f"{sys.executable} -c \"from pathlib import Path; Path('{marker}').write_text('x')\""
        ),
    )
    engine, SessionLocal = _make_db(tmp_path / "con01.db")
    session_a = SessionLocal()
    session_b = SessionLocal()
    try:
        project = Project(name="P", root_path=str(repo), default_branch="main")
        session_a.add(project)
        session_a.commit()
        task = Task(project_id=project.id, name="T", description="D", role_required="implementer")
        session_a.add(task)
        session_a.commit()

        binding, approval = _approve_binding(session_a, repo, cmd, task_id=task.id)

        # Warm session_a identity map with APPROVED row (simulating stale ORM cache).
        svc_a = VerificationApprovalService(session_a)
        valid_before, reason_before = svc_a.validate_for_execution(binding, approval_id=approval.id)
        assert valid_before is not None
        assert reason_before is None
        assert approval.status == "APPROVED"

        # Revoke from independent session_b and commit.
        svc_b = VerificationApprovalService(session_b)
        revoked = svc_b.revoke_approval(approval.id, revoked_by="alice", reason="compromised")
        assert revoked.status == "REVOKED"

        # Stale session_a MUST observe persisted REVOKED state and refuse execution.
        valid_after, reason_after = svc_a.validate_for_execution(binding, approval_id=approval.id)
        assert valid_after is None
        assert reason_after != "APPROVED"

        # VerificationRunner backed by stale session_a MUST NOT launch any subprocess.
        spawn_called = False
        real_popen = subprocess.Popen

        def _spy_popen(*args, **kwargs):
            nonlocal spawn_called
            spawn_called = True
            return real_popen(*args, **kwargs)

        monkeypatch.setattr(subprocess, "Popen", _spy_popen)
        from app.database.models import IntegrationProposal

        ws_con01 = Workspace(
            project_id=project.id,
            task_id=task.id,
            branch_name="agentos/task",
            worktree_path=str(repo),
            status="active",
        )
        session_a.add(ws_con01)
        session_a.commit()
        proposal = IntegrationProposal(
            project_id=project.id,
            task_id=task.id,
            workspace_id=ws_con01.id,
            source_branch="agentos/task",
            target_branch="main",
            base_commit="0" * 40,
            head_commit="0" * 40,
            diff_hash="0" * 64,
            status="VALIDATING",
        )
        session_a.add(proposal)
        session_a.commit()
        runner = VerificationRunner(session_a)
        result = runner.run_for_proposal(
            proposal,
            working_dir=repo,
            commands=[cmd],
            approval_id=approval.id,
        )
        assert result["all_passed"] is False
        assert spawn_called is False
        assert not marker.exists()
    finally:
        session_a.close()
        session_b.close()
        engine.dispose()


# ---------------------------------------------------------------------------
# CON-02: Provider permission modes, PermissionGuard allowlist, TUI /run real
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "expected_sandbox", "expected_approval"),
    [
        ("READ_ONLY", "read_only", "deny_all"),
        ("PLAN", "read_only", "deny_all"),
    ],
)
@pytest.mark.asyncio
async def test_codex_permission_modes_enforced(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mode: str,
    expected_sandbox: str,
    expected_approval: str,
) -> None:
    captured: dict[str, object] = {}

    class _FakeSandbox:
        read_only = "read_only"
        workspace_write = "workspace_write"
        full_access = "full_access"

    class _FakeApproval:
        deny_all = "deny_all"
        auto_review = "auto_review"

    class _FakeCodexConfig:
        def __init__(self, cwd=None, env=None, launch_args_override=None):
            captured["cwd"] = cwd
            captured["env"] = env
            captured["launch"] = launch_args_override

    class _FakeThread:
        id = "thread-1"

    class _FakeCodex:
        def __init__(self, cfg):
            captured["cfg"] = cfg

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        async def thread_start(self, *, sandbox=None, approval_mode=None, **_kwargs):
            captured["sandbox"] = sandbox
            captured["approval_mode"] = approval_mode
            return _FakeThread()

    fake_sdk = SimpleNamespace(
        Sandbox=_FakeSandbox,
        ApprovalMode=_FakeApproval,
        CodexConfig=_FakeCodexConfig,
        AsyncCodex=_FakeCodex,
    )
    monkeypatch.setattr("app.providers.codex.adapter._codex_binary", lambda _c: "/bin/codex")
    monkeypatch.setenv("GROQ_API_KEY", "must-not-reach-codex")
    adapter = CodexSDKProvider()
    adapter._sdk = fake_sdk
    sess = await adapter.create_session(
        {"agentos_session_id": "s1", "cwd": str(tmp_path), "permission_mode": mode}
    )
    assert sess.provider_session_id == "thread-1"
    assert captured["sandbox"] == expected_sandbox
    assert captured["approval_mode"] == expected_approval
    assert captured["sandbox"] != "full_access"
    # The SDK copies the whole parent environment, so other providers' keys are unset by name.
    launch = captured["launch"]
    assert launch[launch.index("GROQ_API_KEY") - 1] == "-u"
    assert "must-not-reach-codex" not in " ".join(launch)


@pytest.mark.asyncio
async def test_codex_rejects_unknown_mode_and_auto_edit_without_cwd() -> None:
    adapter = CodexSDKProvider()
    adapter._sdk = SimpleNamespace(
        Sandbox=SimpleNamespace(read_only="ro", workspace_write="ww"),
        ApprovalMode=SimpleNamespace(deny_all="da", auto_review="ar"),
    )
    with pytest.raises(ValueError, match="Unsupported Codex permission_mode"):
        await adapter.create_session({"agentos_session_id": "s1", "permission_mode": "YOLO"})
    with pytest.raises(ValueError, match="INVALID_WRITE_ROOT"):
        await adapter.create_session({"agentos_session_id": "s1", "permission_mode": "AUTO_EDIT"})
    with pytest.raises(ValueError, match="UNSUPPORTED_CODEX_ASK_MODE"):
        await adapter.create_session({"agentos_session_id": "s1", "permission_mode": "ASK"})


@pytest.mark.parametrize("mode", ["READ_ONLY", "PLAN", "ASK", "AUTO_EDIT"])
@pytest.mark.asyncio
async def test_antigravity_acp_permission_modes_enforced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str
) -> None:
    captured: dict[str, object] = {}

    class _FakeTransport:
        def __init__(self, _exe, args, **kwargs):
            captured["args"] = args
            captured["env_profile"] = kwargs.get("env_profile")
            captured["resolver"] = kwargs.get("approval_resolver")

        async def initialize(self):
            return {}

        async def new_session(self, _cwd, _mcp=None):
            return {"sessionId": "agy-s1"}

    monkeypatch.setattr("app.providers.antigravity.adapter.ACPTransport", _FakeTransport)
    adapter = AntigravityACPProvider(executable="agy")
    await adapter.create_session(
        {
            "agentos_session_id": "s1",
            "cwd": str(tmp_path),
            "allowed_write_root": str(tmp_path),
            "owned_paths": ["src/*.py"],
            "permission_mode": mode,
        }
    )
    resolver = captured["resolver"]
    assert captured["env_profile"] == EnvProfile.ANTIGRAVITY
    write_req = {
        "toolCall": {"title": "write file", "rawInput": {"path": "src/ok.py"}},
        "options": ACP_OPTIONS,
    }
    escape_req = {"toolCall": {"title": "write file", "rawInput": {"path": "../escape.py"}}}
    shell_req = {"toolCall": {"title": "run_command", "rawInput": {"command": "id"}}}
    res_write = await resolver(write_req)
    res_escape = await resolver(escape_req)
    res_shell = await resolver(shell_req)

    if mode == "AUTO_EDIT":
        assert res_write == {"outcome": "selected", "optionId": "proceed-1"}
    else:
        assert res_write == DENIED
    assert res_escape["outcome"] == "cancelled"
    assert res_shell["outcome"] == "cancelled"


@pytest.mark.parametrize("mode", ["READ_ONLY", "PLAN", "ASK", "AUTO_EDIT"])
@pytest.mark.asyncio
async def test_copilot_acp_permission_modes_enforced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str
) -> None:
    captured: dict[str, object] = {}

    class _FakeTransport:
        def __init__(self, _exe, args, **kwargs):
            captured["args"] = args
            captured["env_profile"] = kwargs.get("env_profile")
            captured["resolver"] = kwargs.get("approval_resolver")

        async def initialize(self):
            return {}

        async def new_session(self, _cwd, _mcp=None):
            return {"sessionId": "cp-s1"}

    monkeypatch.setattr("app.providers.copilot.adapter.ACPTransport", _FakeTransport)
    adapter = CopilotACPProvider(executable="copilot")
    await adapter.create_session(
        {
            "agentos_session_id": "s1",
            "cwd": str(tmp_path),
            "allowed_write_root": str(tmp_path),
            "owned_paths": ["src/*.py"],
            "permission_mode": mode,
        }
    )
    args = captured["args"]
    assert captured["env_profile"] == EnvProfile.COPILOT
    assert "--deny-tool=shell" in args
    assert "--disallow-temp-dir" in args
    if mode in {"READ_ONLY", "PLAN"}:
        assert "--deny-tool=write" in args
        assert not any(str(a).startswith("--allow-tool=write(") for a in args)
    elif mode == "ASK":
        assert not any(str(a).startswith("--allow-tool=write(") for a in args)
    else:
        assert f"--allow-tool=write({tmp_path.resolve()}/src/*.py)" in args
        assert f"--allow-tool=write({tmp_path.resolve()}/**)" not in args


@pytest.mark.parametrize(
    "bad_actor",
    ["worker", "agent", "senior_agent", "bot", "system", "orchestrator", "mcp", "arbitrary"],
)
def test_permission_guard_strict_human_allowlist(bad_actor: str) -> None:
    guard = PermissionGuard(PermissionMode.READ_ONLY)
    with pytest.raises(PermissionError, match="MODE_CAPABILITY_REQUIRED"):
        guard.set_mode(PermissionMode.AUTO_EDIT, actor=bad_actor)
    assert guard.mode == PermissionMode.READ_ONLY


@pytest.mark.parametrize("human_actor", ["user", "human", "human_cli", "human_tui", "cli_user"])
def test_permission_guard_allows_human_setters(human_actor: str) -> None:
    guard = PermissionGuard(PermissionMode.READ_ONLY)
    # Without a trusted capability, even human actor strings MUST fail closed (F7).
    with pytest.raises(PermissionError, match="MODE_CAPABILITY_REQUIRED"):
        guard.set_mode(PermissionMode.ASK, actor=human_actor)
    authority = guard.claim_control_plane_authority(origin=f"test:{human_actor}")
    authority.set_mode(PermissionMode.ASK, actor=human_actor)
    assert guard.mode == PermissionMode.ASK


def test_tui_real_coding_turn_respects_permission_mode_and_state_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rich.console import Console

    repo = tmp_path / "tui_repo"
    _init_repo(repo)
    engine, SessionLocal = _make_db(tmp_path / "tui.db")
    db = SessionLocal()
    try:
        buf = io.StringIO()
        term = AgentOSTerminal(db, project_root=repo, console=Console(file=buf))
        project = term.orchestrator.ensure_project()
        task = Task(
            project_id=project.id,
            name="Implement feature",
            description="Edit src/app.py",
            role_required="backend_developer",
            status=TaskStatus.READY.value,
        )
        db.add(task)
        db.commit()
        ws = WorkspaceService(db).create_or_resume(project, task)
        FileOwnershipManager(db).claim(
            project_id=project.id,
            scope=OwnershipScope(task_id=task.id, workspace_id=ws.id, write_paths=["src/app.py"]),
        )

        # In READ_ONLY mode, /run real must refuse write tasks immediately.
        term._mode_authority.set_mode(PermissionMode.READ_ONLY, actor="human_tui")
        term._run_real_coding_turn("codex")
        assert "Permission denied" in buf.getvalue()
        db.refresh(task)
        assert task.status == TaskStatus.READY.value

        # In AUTO_EDIT mode with failing provider exit code, task transitions cleanly to FAILED
        # and secrets in provider output are redacted.
        term._mode_authority.set_mode(PermissionMode.AUTO_EDIT, actor="human_tui")

        class _FakeProvider:
            async def create_session(self, config):
                assert config["permission_mode"] == "AUTO_EDIT"
                assert config["owned_paths"] == ["src/app.py"]
                assert callable(config["approval_resolver"])
                return SimpleNamespace(provider_session_id="ps-1")

            async def send_message(self, _psid, _prompt):
                return SimpleNamespace(
                    exit_code=1,
                    output=f"failed with {SYNTHETIC_SECRETS[0]}",
                    error=SYNTHETIC_SECRETS[1],
                    usage={},
                )

            async def close_session(self, _psid):
                return None

        monkeypatch.setattr("app.providers.codex.adapter.CodexSDKProvider", _FakeProvider)
        buf.truncate(0)
        buf.seek(0)
        term._run_real_coding_turn("codex")
        db.refresh(task)
        assert task.status == TaskStatus.FAILED.value
        rendered = buf.getvalue()
        assert SYNTHETIC_SECRETS[0] not in rendered
        assert SYNTHETIC_SECRETS[1] not in rendered
    finally:
        db.close()
        engine.dispose()


# ---------------------------------------------------------------------------
# CON-03: MCP Keychain auth, scopes, project isolation, bounded stdio
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_keychain_auth_lifecycle_and_negative_matrix(tmp_path: Path) -> None:
    engine, SessionLocal = _make_db(tmp_path / "mcp_auth.db")
    db = SessionLocal()
    try:
        proj_a, proj_b, _ra, _rb, task_a, task_b, ws_a, _ws_b = _seed_project_pair(db, tmp_path)
        keyring = InMemoryTestKeyring()
        cred_mgr = CredentialManager(db, keyring_backend=keyring, allow_test_backend=True)
        auth = MCPAuthManager(db, credential_manager=cred_mgr)

        ctx_a = auth.issue_capability(
            client_id="client-a",
            project_id=proj_a.id,
            scopes={SCOPE_PROJECT_READ, SCOPE_PROJECT_SEARCH, SCOPE_MEMORY_READ},
            ttl_seconds=3600,
        )
        svc_name, acct_name = CredentialManager._keychain_coords(
            "mcp_client", MCPAuthManager.credential_name("client-a", proj_a.id)
        )
        raw_secret = keyring.get_password(svc_name, acct_name)
        assert raw_secret

        # Missing presented_token fails closed (credential_ref is NOT bearer proof - F6).
        with pytest.raises(MCPAuthError) as exc_info:
            auth.authenticate(ctx_a.credential_ref)
        assert exc_info.value.reason_code == "MCP_CALLER_TOKEN_REQUIRED"

        # Valid authentication succeeds with caller-presented token.
        verified = auth.authenticate(
            ctx_a.credential_ref,
            expected_client_id="client-a",
            expected_project_id=proj_a.id,
            presented_token=raw_secret,
        )
        assert verified.client_id == "client-a"
        assert verified.project_id == proj_a.id

        # Non-secret config contains credential_ref only (no raw secret).
        cfg = generate_mcp_config("antigravity", credential_ref=ctx_a.credential_ref)
        cfg_text = json.dumps(cfg)
        assert "AGENTOS_MCP_CREDENTIAL_REF" in cfg_text
        assert raw_secret not in cfg_text

        # Missing ref / unknown ref / wrong client / wrong project / wrong token.
        for kwargs, expected_code in [
            ({"credential_ref": None, "presented_token": raw_secret}, "MCP_MISSING_CREDENTIAL_REF"),
            (
                {
                    "credential_ref": "keychain://mcp_client/missing",
                    "presented_token": raw_secret,
                },
                "MCP_UNKNOWN_CREDENTIAL_REF",
            ),
            (
                {
                    "credential_ref": ctx_a.credential_ref,
                    "expected_client_id": "other",
                    "presented_token": raw_secret,
                },
                "MCP_CLIENT_MISMATCH",
            ),
            (
                {
                    "credential_ref": ctx_a.credential_ref,
                    "expected_project_id": proj_b.id,
                    "presented_token": raw_secret,
                },
                "MCP_PROJECT_MISMATCH",
            ),
            (
                {"credential_ref": ctx_a.credential_ref, "presented_token": "wrong-token"},
                "MCP_INVALID_TOKEN",
            ),
        ]:
            with pytest.raises(MCPAuthError) as exc_info:
                auth.authenticate(**kwargs)
            assert exc_info.value.reason_code == expected_code

        # Expired capability rejected.
        future = datetime.now(UTC) + timedelta(days=2)
        with pytest.raises(MCPAuthError) as exc_info:
            auth.authenticate(ctx_a.credential_ref, presented_token=raw_secret, now=future)
        assert exc_info.value.reason_code == "MCP_CREDENTIAL_EXPIRED"

        # Keychain read failure rejected (fail closed).
        keyring.fail_reads = True
        with pytest.raises(MCPAuthError) as exc_info:
            auth.authenticate(ctx_a.credential_ref, presented_token=raw_secret)
        assert exc_info.value.reason_code == "MCP_KEYCHAIN_ERROR"
        keyring.fail_reads = False

        # Missing Keychain item rejected.
        keyring.delete_password(svc_name, acct_name)
        with pytest.raises(MCPAuthError) as exc_info:
            auth.authenticate(ctx_a.credential_ref, presented_token=raw_secret)
        assert exc_info.value.reason_code == "MCP_KEYCHAIN_ITEM_MISSING"

        # Revoked capability rejected.
        auth.revoke_capability(ctx_a.credential_ref)
        with pytest.raises(MCPAuthError) as exc_info:
            auth.authenticate(ctx_a.credential_ref, presented_token=raw_secret)
        assert exc_info.value.reason_code == "MCP_CREDENTIAL_REVOKED"

        # Unauthenticated MCP server rejects tool calls even with caller_session_id.
        from app.database.models import Provider

        provider = Provider(provider_type="codex", display_name="Codex")
        db.add(provider)
        db.commit()
        agent = Agent(
            logical_role="senior_architect",
            display_name="Senior",
            provider_preference="codex",
        )
        db.add(agent)
        db.commit()
        session = SessionRow(
            agent_id=agent.id,
            provider_id=provider.id,
            project_id=proj_a.id,
            task_id=task_a.id,
        )
        db.add(session)
        db.commit()
        unauth_server = AgentOSMCPServer(db)
        unauth_res = await unauth_server.call_tool(
            "delegate_subtask",
            {
                "parent_task_id": task_a.id,
                "title": "X",
                "description": "Y",
                "task_type": "test_generation",
                "caller_session_id": session.id,
            },
        )
        assert unauth_res["isError"] is True
        assert "authentication" in unauth_res["content"][0]["text"].lower()

        # Scoped client cannot call tool outside its scope or access Project B.
        scoped_ctx = auth.issue_capability(
            client_id="scoped-a",
            project_id=proj_a.id,
            scopes=frozenset({SCOPE_PROJECT_READ, SCOPE_PROJECT_SEARCH, SCOPE_MODEL_READ}),
            ttl_seconds=3600,
        )
        scoped_server = AgentOSMCPServer(
            db, auth_context=scoped_ctx, credential_manager=cred_mgr
        )
        missing_scope = await scoped_server.call_tool(
            "submit_patch",
            {"task_id": task_a.id, "workspace_id": ws_a.id, "path": "src/app.py", "patch": "x"},
        )
        assert missing_scope["isError"] is True
        assert "scope" in missing_scope["content"][0]["text"].lower()

        cross_proj = await scoped_server.call_tool(
            "search_project_files", {"project_id": proj_b.id, "query": "beta"}
        )
        assert cross_proj["isError"] is True
        assert "project" in cross_proj["content"][0]["text"].lower()

        cross_task = await scoped_server.call_tool("get_task_status", {"task_id": task_b.id})
        assert cross_task["isError"] is True
    finally:
        db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_mcp_stdio_bounded_frame_and_invalid_json_utf8(tmp_path: Path) -> None:
    engine, SessionLocal = _make_db(tmp_path / "mcp_stdio.db")
    db = SessionLocal()
    try:
        server = AgentOSMCPServer(db, max_request_bytes=128)
        oversized = json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "pad": "A" * 300}
        )
        stdin_buf = io.BytesIO((oversized + "\n").encode("utf-8") + b"\xff\xfe\n{bad json\n")
        stdout_buf = io.StringIO()
        await server.serve_stdio_async(stdin=stdin_buf, stdout=stdout_buf)
        responses = [
            json.loads(line) for line in stdout_buf.getvalue().splitlines() if line.strip()
        ]
        assert len(responses) == 3
        assert responses[0]["error"]["code"] == -32600
        assert responses[1]["error"]["code"] == -32700
        assert responses[2]["error"]["code"] == -32700
    finally:
        db.close()
        engine.dispose()


# ---------------------------------------------------------------------------
# CON-10: Real subprocess env isolation, SafeFilePolicy consumers, Memory
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("profile", "expected_present", "expected_absent"),
    [
        (
            EnvProfile.VERIFICATION,
            ("PYTHONDONTWRITEBYTECODE",),
            (
                "GROQ_API_KEY",
                "OPENAI_API_KEY",
                "GEMINI_API_KEY",
                "AWS_SECRET_ACCESS_KEY",
                "GITHUB_TOKEN",
                "GH_TOKEN",
            ),
        ),
        (
            EnvProfile.CODEX,
            (),
            (
                "GROQ_API_KEY",
                "OPENAI_API_KEY",
                "GEMINI_API_KEY",
                "AWS_SECRET_ACCESS_KEY",
                "GITHUB_TOKEN",
                "GH_TOKEN",
            ),
        ),
        (
            EnvProfile.ANTIGRAVITY,
            ("AGY_CLI_MAC_OPTION_AS_ALT",),
            (
                "GROQ_API_KEY",
                "OPENAI_API_KEY",
                "GEMINI_API_KEY",
                "COPILOT_GITHUB_TOKEN",
                "GITHUB_TOKEN",
                "GH_TOKEN",
            ),
        ),
        (
            EnvProfile.COPILOT,
            ("GH_TOKEN",),
            (
                "GROQ_API_KEY",
                "OPENAI_API_KEY",
                "GEMINI_API_KEY",
                "AWS_SECRET_ACCESS_KEY",
                "AGY_CLI_MAC_OPTION_AS_ALT",
            ),
        ),
    ],
)
def test_real_subprocess_env_isolation_no_sanitizer_mock(
    monkeypatch: pytest.MonkeyPatch,
    profile: EnvProfile,
    expected_present: tuple[str, ...],
    expected_absent: tuple[str, ...],
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_leak_test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-leak-test")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza_leak_test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws_leak_test")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_leak_test")
    monkeypatch.setenv("GH_TOKEN", "gho_leak_test")
    monkeypatch.setenv("COPILOT_GITHUB_TOKEN", "cp_leak_test")
    monkeypatch.setenv("AGY_CLI_MAC_OPTION_AS_ALT", "1")

    sanitized_env = SubprocessEnvSanitizer().sanitize(profile)
    proc = subprocess.run(
        [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"],
        env=sanitized_env,
        check=True,
        capture_output=True,
        text=True,
    )
    child_env = json.loads(proc.stdout)
    for key in expected_present:
        assert key in child_env
    for key in expected_absent:
        assert key not in child_env


@pytest.mark.asyncio
async def test_safefilepolicy_consumers_block_sensitive_and_traversal(tmp_path: Path) -> None:
    engine, SessionLocal = _make_db(tmp_path / "sfp.db")
    db = SessionLocal()
    try:
        proj_a, _proj_b, repo_a, _rb, _ta, _tb, _wsa, _wsb = _seed_project_pair(db, tmp_path)
        md = MarkdownMemoryStore(repo_a, project_id=proj_a.id)
        md.initialize()
        (md.memory_dir / "SAFE.md").write_text("clean memory\n", encoding="utf-8")

        keyring = InMemoryTestKeyring()
        cred_mgr = CredentialManager(db, keyring_backend=keyring, allow_test_backend=True)
        ctx = MCPAuthManager(db, credential_manager=cred_mgr).issue_capability(
            client_id="c1",
            project_id=proj_a.id,
            scopes=ALL_MCP_SCOPES,
            ttl_seconds=3600,
        )
        server = AgentOSMCPServer(db, auth_context=ctx, credential_manager=cred_mgr)

        # search_project_files excludes sensitive files & symlink escapes.
        search_res = await server.call_tool(
            "search_project_files", {"project_id": proj_a.id, "query": "API_KEY"}
        )
        assert search_res["isError"] is False
        assert search_res["structuredContent"]["matches"] == []

        # get_memory denies non-memory targets and traversal.
        for bad_target in (".env", "../outside.txt", "src/app.py", "AGENTS.md", ".git/config"):
            res = await server.call_tool(
                "get_memory", {"project_id": proj_a.id, "target_file": bad_target}
            )
            assert res["isError"] is True

        ok_mem = await server.call_tool(
            "get_memory", {"project_id": proj_a.id, "target_file": ".agentos/memory/SAFE.md"}
        )
        assert ok_mem["isError"] is False

        # ContextManager blocks sensitive files & traversal and redacts secrets.
        cm = ContextManager()
        for bad in (
            ".env",
            ".ENV",
            ".env.local",
            "id_rsa",
            "cert.pem",
            "priv.key",
            "credentials.json",
            "local.db",
            "escape_link.txt",
            "../outside.txt",
        ):
            with pytest.raises(PermissionError):
                cm.get_file_excerpt(bad, project_root=repo_a)
        summary = cm.get_repository_summary(repo_a)
        assert ".env" not in summary
        assert "credentials.json" not in summary
        assert "id_rsa" not in summary
        assert "src/app.py" in summary

        # SharedDevToolService enforces SafeFilePolicy across read/list/search.
        dev = SharedDevToolService(repo_a)
        for bad in (
            ".env",
            ".env.local",
            "cert.pem",
            "credentials.json",
            "escape_link.txt",
            "../outside.txt",
        ):
            with pytest.raises(PermissionError):
                dev.read_file(bad)
        listed = dev.list_directory(".")
        assert ".env" not in listed["entries"]
        assert "credentials.json" not in listed["entries"]
        assert "id_rsa" not in listed["entries"]
        assert "src/" in listed["entries"]
        assert dev.search_code("synthetic")["hits"] == []
    finally:
        db.close()
        engine.dispose()


def test_memory_coordinator_target_hash_and_secret_restrictions(tmp_path: Path) -> None:
    repo = tmp_path / "mem_repo"
    _init_repo(repo)
    engine, SessionLocal = _make_db(tmp_path / "mem.db")
    db = SessionLocal()
    try:
        project = Project(name="MemP", root_path=str(repo), default_branch="main")
        db.add(project)
        db.commit()
        md = MarkdownMemoryStore(repo)
        md.initialize()
        target = ".agentos/memory/DECISIONS.md"
        _, base_hash = md.read_with_hash(target)
        coord = MemoryCoordinator(db)

        for forbidden_target in (
            "AGENTS.md",
            "src/app.py",
            ".git/config",
            "pyproject.toml",
            ".env",
            ".agentos/memory/proposals/evil.json",
            "../escape.md",
        ):
            with pytest.raises(MemorySecurityError):
                coord.submit_proposal(
                    MemoryUpdateProposalInput(
                        project_id=project.id,
                        target_file=forbidden_target,
                        proposed_content="blocked",
                        expected_hash=base_hash,
                    )
                )

        # Every synthetic secret is blocked before persistence.
        for secret in SYNTHETIC_SECRETS:
            with pytest.raises(MemorySecurityError):
                coord.submit_proposal(
                    MemoryUpdateProposalInput(
                        project_id=project.id,
                        target_file=target,
                        proposed_content=f"note {secret}",
                        expected_hash=base_hash,
                    )
                )

        # Missing expected_hash against existing file fails closed on merge.
        no_hash_prop = coord.submit_proposal(
            MemoryUpdateProposalInput(
                project_id=project.id,
                target_file=target,
                proposed_content="missing hash update",
                expected_hash=None,
            )
        )
        with pytest.raises(MemoryConflictError):
            coord.merge_proposal(no_hash_prop.id)

        # Valid expected_hash merges cleanly.
        valid_prop = coord.submit_proposal(
            MemoryUpdateProposalInput(
                project_id=project.id,
                target_file=target,
                proposed_content="## Safe Decision\nUse strict policies.",
                expected_hash=base_hash,
            )
        )
        merged = coord.merge_proposal(valid_prop.id)
        assert merged.status == "merged"
    finally:
        db.close()
        engine.dispose()


# ---------------------------------------------------------------------------
# CON-11: Fail-closed FileOwnershipManager + selective Git staging
# ---------------------------------------------------------------------------


def test_file_ownership_fail_closed_and_segment_aware_globs(tmp_path: Path) -> None:
    repo = tmp_path / "own_repo"
    _init_repo(repo)
    (repo / "src" / "sub").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "sub" / "deep.py").write_text("x = 1\n", encoding="utf-8")
    outside = tmp_path / "out.py"
    outside.write_text("x = 2\n", encoding="utf-8")
    (repo / "src" / "escape.py").symlink_to(outside)

    engine, SessionLocal = _make_db(tmp_path / "own.db")
    db = SessionLocal()
    try:
        project = Project(name="OwnP", root_path=str(repo), default_branch="main")
        db.add(project)
        db.commit()
        task = Task(project_id=project.id, name="T", description="D", role_required="implementer")
        other = Task(project_id=project.id, name="O", description="D", role_required="implementer")
        db.add_all([task, other])
        db.commit()
        ws = Workspace(
            project_id=project.id,
            task_id=task.id,
            branch_name="agentos/t",
            worktree_path=str(repo),
            status="active",
        )
        db.add(ws)
        db.commit()

        mgr = FileOwnershipManager(db)
        # Zero claims -> fail closed!
        assert (
            mgr.is_write_authorized(workspace_id=ws.id, target_path="src/app.py", project_root=repo)
            is False
        )
        res = mgr.validate_changed_files(workspace=ws, changed_files=["src/app.py"])
        assert res["valid"] is False
        assert res["violations"] == ["src/app.py"]

        # Read-only claim does NOT authorize write.
        mgr.claim(
            project_id=project.id,
            scope=OwnershipScope(task_id=task.id, workspace_id=ws.id, read_paths=["src/app.py"]),
        )
        assert (
            mgr.is_write_authorized(workspace_id=ws.id, target_path="src/app.py", project_root=repo)
            is False
        )

        # Segment-aware glob: src/*.py must NOT match src/sub/deep.py, while src/**/*.py does.
        assert paths_overlap("src/*.py", "glob", "src/app.py", "file") is True
        assert paths_overlap("src/*.py", "glob", "src/sub/deep.py", "file") is False
        assert paths_overlap("src/**/*.py", "glob", "src/sub/deep.py", "file") is True

        # Active write claim authorizes matching file for owning task only, never symlink escape.
        mgr.claim(
            project_id=project.id,
            scope=OwnershipScope(task_id=task.id, workspace_id=ws.id, write_paths=["src/*.py"]),
        )
        assert (
            mgr.is_write_authorized(
                workspace_id=ws.id, target_path="src/app.py", project_root=repo, task_id=task.id
            )
            is True
        )
        assert (
            mgr.is_write_authorized(
                workspace_id=ws.id, target_path="src/app.py", project_root=repo, task_id=other.id
            )
            is False
        )
        assert (
            mgr.is_write_authorized(
                workspace_id=ws.id,
                target_path="src/sub/deep.py",
                project_root=repo,
                task_id=task.id,
            )
            is False
        )
        assert (
            mgr.is_write_authorized(
                workspace_id=ws.id, target_path="src/escape.py", project_root=repo, task_id=task.id
            )
            is False
        )

        # Expired claim fails closed.
        mgr.release_workspace(ws.id)
        mgr.claim(
            project_id=project.id,
            scope=OwnershipScope(
                task_id=task.id,
                workspace_id=ws.id,
                write_paths=["src/app.py"],
                ttl_seconds=-1,
            ),
        )
        assert (
            mgr.is_write_authorized(workspace_id=ws.id, target_path="src/app.py", project_root=repo)
            is False
        )
    finally:
        db.close()
        engine.dispose()


@pytest.mark.parametrize(
    "method_name", ["preserve_failed_changes", "checkpoint_successful_changes"]
)
def test_selective_git_staging_without_gitignore_blocks_artifacts_and_secrets(
    tmp_path: Path, method_name: str
) -> None:
    repo = tmp_path / "dirty_repo"
    _init_repo(repo, with_gitignore=False)
    engine, SessionLocal = _make_db(tmp_path / f"ws_{method_name}.db")
    db = SessionLocal()
    try:
        project = Project(name="DirtyP", root_path=str(repo), default_branch="main")
        db.add(project)
        db.commit()
        task = Task(project_id=project.id, name="T", description="D", role_required="implementer")
        db.add(task)
        db.commit()

        svc = WorkspaceService(db)
        ws = svc.create_or_resume(project, task)
        FileOwnershipManager(db).claim(
            project_id=project.id,
            scope=OwnershipScope(
                task_id=task.id,
                workspace_id=ws.id,
                write_paths=["src/clean.py", "src/leaked.py"],
            ),
        )
        wt = Path(ws.worktree_path)

        # Safe source file + forbidden artifacts/sensitive files (NO .gitignore!).
        (wt / "src" / "clean.py").write_text("OK = True\n", encoding="utf-8")
        (wt / "__pycache__").mkdir(exist_ok=True)
        (wt / "__pycache__" / "app.cpython-313.pyc").write_bytes(b"\x00\x01")
        (wt / "junk.pyc").write_bytes(b"\x00\x02")
        (wt / ".pytest_cache").mkdir(exist_ok=True)
        (wt / ".pytest_cache" / "README.md").write_text("cache\n", encoding="utf-8")
        (wt / ".agentos" / "memory").mkdir(parents=True, exist_ok=True)
        (wt / ".agentos" / "memory" / "note.md").write_text("internal\n", encoding="utf-8")
        (wt / ".env").write_text("GROQ_API_KEY=gsk_test1234567890abcdefghijklmnop\n")
        (wt / "cert.pem").write_text("PEM")
        (wt / "credentials.json").write_text('{"k":"v"}')

        res = getattr(svc, method_name)(ws)
        assert res["checkpointed"] is True
        committed_files = set(
            _git(wt, "show", "--name-only", "--pretty=format:", "HEAD").splitlines()
        )
        assert "src/clean.py" in committed_files
        for forbidden in (
            "__pycache__/app.cpython-313.pyc",
            "junk.pyc",
            ".pytest_cache/README.md",
            ".agentos/memory/note.md",
            ".env",
            "cert.pem",
            "credentials.json",
        ):
            assert forbidden not in committed_files

        # Now write a synthetic API key inside a normal source file -> commit MUST be refused!
        (wt / "src" / "leaked.py").write_text(f"API_KEY = '{SYNTHETIC_SECRETS[0]}'\n")
        blocked_res = getattr(svc, method_name)(ws)
        assert blocked_res["checkpointed"] is False
        assert blocked_res["blocked_reason"] is not None
        assert "src/leaked.py" in blocked_res["blocked_secrets"]
        assert _git(wt, "diff", "--cached") == ""
    finally:
        db.close()
        engine.dispose()


# ---------------------------------------------------------------------------
# Shared SecretRedactor across verification, ACP, MCP, ContextManager, Memory
# ---------------------------------------------------------------------------


def test_shared_secret_redactor_corpus_across_boundaries(tmp_path: Path) -> None:
    redactor = SecretRedactor()
    for secret in SYNTHETIC_SECRETS:
        assert redactor.contains_secret(secret) is True
        redacted = redactor.redact_text(f"prefix {secret} suffix")
        assert secret not in redacted

    # ACP error redaction
    transport = ACPTransport("agy", ["--acp"], env_profile=EnvProfile.ANTIGRAVITY)
    raw_err = f"boom {SYNTHETIC_SECRETS[0]} {SYNTHETIC_SECRETS[4]}"
    assert SYNTHETIC_SECRETS[0] not in transport.redactor.redact_text(raw_err)
    assert SYNTHETIC_SECRETS[4] not in transport.redactor.redact_text(raw_err)

    # ContextManager redacts secrets in excerpts & diffs
    repo = tmp_path / "redact_repo"
    _init_repo(repo)
    (repo / "src" / "notes.py").write_text(
        "\n".join(f"X{i} = '{s}'" for i, s in enumerate(SYNTHETIC_SECRETS[:5]))
    )
    cm = ContextManager()
    excerpt = cm.get_file_excerpt("src/notes.py", project_root=repo)["excerpt"]
    for s in SYNTHETIC_SECRETS[:5]:
        assert s not in excerpt

    # VerificationRunner redacts captured stdout/stderr
    cmd = VerificationCommand(
        check_type="unit_tests",
        command=f"{sys.executable} -c \"print('{SYNTHETIC_SECRETS[0]}')\"",
    )
    engine, SessionLocal = _make_db(tmp_path / "redact_ver.db")
    db = SessionLocal()
    try:
        from app.database.models import IntegrationProposal

        proj_r = Project(name="PRedact", root_path=str(repo), default_branch="main")
        db.add(proj_r)
        db.commit()
        task_r = Task(
            project_id=proj_r.id, name="TRedact", description="D", role_required="implementer"
        )
        db.add(task_r)
        db.commit()
        ws_r = Workspace(
            project_id=proj_r.id,
            task_id=task_r.id,
            branch_name="agentos/task",
            worktree_path=str(repo),
            status="active",
        )
        db.add(ws_r)
        db.commit()
        _binding, approval = _approve_binding(db, repo, cmd, task_id=task_r.id)
        proposal = IntegrationProposal(
            project_id=proj_r.id,
            task_id=task_r.id,
            workspace_id=ws_r.id,
            source_branch="agentos/task",
            target_branch="main",
            base_commit="0" * 40,
            head_commit="0" * 40,
            diff_hash="0" * 64,
            status="VALIDATING",
        )
        db.add(proposal)
        db.commit()
        runner = VerificationRunner(db)
        out = runner.run_for_proposal(
            proposal,
            working_dir=repo,
            commands=[cmd],
            approval_id=approval.id,
        )
        assert SYNTHETIC_SECRETS[0] not in json.dumps(out)
    finally:
        db.close()
        engine.dispose()


def test_mcp_error_and_response_redaction(tmp_path: Path) -> None:
    engine, SessionLocal = _make_db(tmp_path / "mcp_redact.db")
    db = SessionLocal()
    try:
        proj_a, _pb, _ra, _rb, _ta, _tb, _wa, _wb = _seed_project_pair(db, tmp_path)
        ctx = MCPClientContext(
            client_id="c-redact",
            project_id=proj_a.id,
            scopes=ALL_MCP_SCOPES,
            credential_ref="keychain://mcp_client/c-redact",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        server = AgentOSMCPServer(db, auth_context=ctx)
        assert SYNTHETIC_SECRETS[0] not in server.redactor.redact_text(
            f"error: {SYNTHETIC_SECRETS[0]}"
        )
        assert os.environ.get("AGENTOS_PAID_API_ALLOWED", "0") != "1"
    finally:
        db.close()
        engine.dispose()


# ---------------------------------------------------------------------------
# §10.4 Real production launch-path env-dump tests (ACPTransport & VerificationRunner)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("profile", "expected_present", "expected_absent"),
    [
        (
            EnvProfile.ANTIGRAVITY,
            ("AGY_CLI_MAC_OPTION_AS_ALT",),
            (
                "GROQ_API_KEY",
                "OPENAI_API_KEY",
                "GEMINI_API_KEY",
                "AWS_SECRET_ACCESS_KEY",
                "COPILOT_GITHUB_TOKEN",
                "GITHUB_TOKEN",
                "GH_TOKEN",
            ),
        ),
        (
            EnvProfile.COPILOT,
            ("GH_TOKEN",),
            (
                "GROQ_API_KEY",
                "OPENAI_API_KEY",
                "GEMINI_API_KEY",
                "AWS_SECRET_ACCESS_KEY",
                "AGY_CLI_MAC_OPTION_AS_ALT",
            ),
        ),
    ],
)
@pytest.mark.asyncio
async def test_real_acp_transport_subprocess_env_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile: EnvProfile,
    expected_present: tuple[str, ...],
    expected_absent: tuple[str, ...],
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_acp_leak_test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-acp-leak-test")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza_acp_leak_test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws_acp_leak_test")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_acp_leak_test")
    monkeypatch.setenv("GH_TOKEN", "gho_acp_leak_test")
    monkeypatch.setenv("COPILOT_GITHUB_TOKEN", "cp_acp_leak_test")
    monkeypatch.setenv("AGY_CLI_MAC_OPTION_AS_ALT", "1")

    dump_path = tmp_path / f"acp_env_{profile.value}.json"
    stub_script = (
        "import json, os, sys; "
        f"open({str(dump_path)!r}, 'w', encoding='utf-8').write(json.dumps(dict(os.environ))); "
        "line = sys.stdin.readline(); "
        "req = json.loads(line); "
        "print(json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'result': {'ok': True}}), flush=True)"
    )
    transport = ACPTransport(
        sys.executable,
        ["-c", stub_script],
        cwd=str(tmp_path),
        env_profile=profile,
    )
    try:
        res = await transport.initialize()
        assert res == {"ok": True}
    finally:
        await transport.close()

    child_env = json.loads(dump_path.read_text(encoding="utf-8"))
    for key in expected_present:
        assert key in child_env
    for key in expected_absent:
        assert key not in child_env


def test_real_verification_runner_subprocess_env_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_ver_leak_test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-ver-leak-test")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza_ver_leak_test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws_ver_leak_test")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_ver_leak_test")
    monkeypatch.setenv("GH_TOKEN", "gho_ver_leak_test")
    monkeypatch.setenv("COPILOT_GITHUB_TOKEN", "cp_ver_leak_test")
    monkeypatch.setenv("AGY_CLI_MAC_OPTION_AS_ALT", "1")

    repo = tmp_path / "ver_env_repo"
    _init_repo(repo)
    dump_path = tmp_path / "ver_env_dump.json"
    cmd = VerificationCommand(
        check_type="unit_tests",
        command=(
            f"{sys.executable} -c "
            f"\"import json, os; open({str(dump_path)!r}, 'w')"
            ".write(json.dumps(dict(os.environ)))\""
        ),
    )

    from app.database.models import IntegrationProposal

    engine, SessionLocal = _make_db(tmp_path / "ver_env.db")
    db = SessionLocal()
    try:
        proj = Project(name="VerEnv", root_path=str(repo), default_branch="main")
        db.add(proj)
        db.commit()
        task = Task(project_id=proj.id, name="TV", description="D", role_required="implementer")
        db.add(task)
        db.commit()
        ws = Workspace(
            project_id=proj.id,
            task_id=task.id,
            branch_name="agentos/task",
            worktree_path=str(repo),
            status="active",
        )
        db.add(ws)
        db.commit()
        _binding, approval = _approve_binding(db, repo, cmd, task_id=task.id)
        proposal = IntegrationProposal(
            project_id=proj.id,
            task_id=task.id,
            workspace_id=ws.id,
            source_branch="agentos/task",
            target_branch="main",
            base_commit="0" * 40,
            head_commit="0" * 40,
            diff_hash="0" * 64,
            status="VALIDATING",
        )
        db.add(proposal)
        db.commit()
        runner = VerificationRunner(db)
        out = runner.run_for_proposal(
            proposal,
            working_dir=repo,
            commands=[cmd],
            approval_id=approval.id,
        )
        assert out["all_passed"] is True
        child_env = json.loads(dump_path.read_text(encoding="utf-8"))
        assert "PYTHONDONTWRITEBYTECODE" in child_env
        for forbidden in (
            "GROQ_API_KEY",
            "OPENAI_API_KEY",
            "GEMINI_API_KEY",
            "AWS_SECRET_ACCESS_KEY",
            "GITHUB_TOKEN",
            "GH_TOKEN",
            "COPILOT_GITHUB_TOKEN",
            "AGY_CLI_MAC_OPTION_AS_ALT",
        ):
            assert forbidden not in child_env
    finally:
        db.close()
        engine.dispose()


# ---------------------------------------------------------------------------
# §10.2 ASK upstream resolver & AUTO_EDIT owned_paths enforcement
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("provider_kind", ["antigravity", "copilot"])
@pytest.mark.asyncio
async def test_acp_ask_resolver_and_auto_edit_owned_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider_kind: str
) -> None:
    captured: dict[str, object] = {}

    class _FakeTransport:
        def __init__(self, _exe, _args, **kwargs):
            captured["resolver"] = kwargs.get("approval_resolver")

        async def initialize(self):
            return {}

        async def new_session(self, _cwd, _mcp=None):
            return {"sessionId": f"{provider_kind}-s1"}

    if provider_kind == "antigravity":
        monkeypatch.setattr("app.providers.antigravity.adapter.ACPTransport", _FakeTransport)
        adapter = AntigravityACPProvider(executable="agy")
    else:
        monkeypatch.setattr("app.providers.copilot.adapter.ACPTransport", _FakeTransport)
        adapter = CopilotACPProvider(executable="copilot")

    upstream_calls: list[dict[str, object]] = []
    upstream_decision = {"outcome": "cancelled"}

    async def _upstream(params: dict[str, object]) -> dict[str, object]:
        upstream_calls.append(params)
        return dict(upstream_decision)

    # ASK mode: write invokes upstream_resolver; denial cancels, explicit allow selects.
    await adapter.create_session(
        {
            "agentos_session_id": f"{provider_kind}-ask",
            "cwd": str(tmp_path),
            "allowed_write_root": str(tmp_path),
            "permission_mode": "ASK",
            "owned_paths": ["src/allowed.py"],
            "approval_resolver": _upstream,
        }
    )
    ask_resolver = captured["resolver"]
    write_allowed = {
        "toolCall": {"title": "write file", "rawInput": {"path": "src/allowed.py"}},
        "options": ACP_OPTIONS,
    }
    write_unowned = {
        "toolCall": {"title": "write file", "rawInput": {"path": "src/unowned.py"}},
        "options": ACP_OPTIONS,
    }

    assert (await ask_resolver(write_allowed))["outcome"] == "cancelled"
    assert len(upstream_calls) == 1
    upstream_decision = {"outcome": "selected", "optionId": "allow_once"}
    assert (await ask_resolver(write_allowed))["outcome"] == "selected"
    assert len(upstream_calls) == 2
    # Unowned path in ASK mode must never invoke upstream or succeed.
    assert await ask_resolver(write_unowned) == DENIED
    assert len(upstream_calls) == 2

    # AUTO_EDIT mode with explicit owned_paths allows owned file and denies unowned file & shell.
    await adapter.create_session(
        {
            "agentos_session_id": f"{provider_kind}-auto",
            "cwd": str(tmp_path),
            "allowed_write_root": str(tmp_path),
            "permission_mode": "AUTO_EDIT",
            "owned_paths": ["src/allowed.py"],
            "approval_resolver": _upstream,
        }
    )
    auto_resolver = captured["resolver"]
    shell_req = {"toolCall": {"title": "run_command", "rawInput": {"command": "id"}}}
    assert await auto_resolver(write_allowed) == {
        "outcome": "selected",
        "optionId": "proceed-1",
    }
    assert await auto_resolver(write_unowned) == DENIED
    # Shell in AUTO_EDIT does NOT gain implicit approval (delegates to upstream only).
    upstream_decision = {"outcome": "cancelled"}
    assert (await auto_resolver(shell_req))["outcome"] == "cancelled"
