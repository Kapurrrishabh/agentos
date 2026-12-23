"""Behavioral security regression tests for Phase 7 Stage 0.2 (VerificationRunner, B-01/G1-01).

Uses temporary directories, disposable SQLite databases, synthetic dummy secrets,
and harmless local Python processes only. Zero live credentials, zero hosted
APIs, zero network access, and zero unapproved AgentOS config commands.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from alembic import command
from app.database.models import (
    Approval,
    AuditLog,
    Base,
    IntegrationCheck,
    IntegrationProposal,
    Project,
    Task,
    VerificationApprovalStatus,
    VerificationCommandApproval,
    Workspace,
)
from app.security import env_policy as env_policy_module
from app.security.redaction import REDACTED_MARKER, SecretRedactor
from app.workspaces import verification as verification_module
from app.workspaces import verification_approval as va_module
from app.workspaces.verification import (
    MAX_TIMEOUT_SECONDS,
    VerificationCommand,
    VerificationRunner,
)
from app.workspaces.verification_approval import (
    NATIVE_PRIVILEGE_WARNING,
    REASON_APPROVAL_BINDING_MISMATCH,
    REASON_APPROVAL_DENIED,
    REASON_APPROVAL_EXPIRED,
    REASON_APPROVAL_REQUIRED,
    REASON_APPROVAL_REVOKED,
    REASON_CONFIG_DIGEST_MISMATCH,
    REASON_EXECUTABLE_IDENTITY_MISMATCH,
    REASON_HUMAN_CONFIRMATION_ALREADY_CONSUMED,
    REASON_INTERACTIVE_TERMINAL_REQUIRED,
    REASON_INVALID_COMMAND_CONFIG,
    REASON_INVALID_HUMAN_CONFIRMATION,
    REASON_OUTPUT_LIMIT_EXCEEDED,
    REASON_REDACTION_FAILED,
    REASON_SHELL_EXECUTION_FORBIDDEN,
    REASON_TIMED_OUT,
    REASON_VERIFICATION_CWD_DENIED,
    REASON_VERIFICATION_SCOPE_DENIED,
    HumanApprovalConfirmation,
    VerificationApprovalError,
    VerificationApprovalService,
    VerificationCommandBinding,
    prompt_verification_approval,
)


class _FakeTerminalStream:
    """Minimal terminal stream test double exposing isatty/readline/write/flush."""

    def __init__(
        self,
        *,
        is_tty: bool = True,
        answer: str = "y\n",
        writes: list[str] | None = None,
        on_write=None,
        on_flush=None,
        on_readline=None,
    ) -> None:
        self._is_tty = is_tty
        self._answer = answer
        self.writes = writes if writes is not None else []
        self._on_write = on_write
        self._on_flush = on_flush
        self._on_readline = on_readline
        self.flushed = 0
        self.reads = 0

    def isatty(self) -> bool:
        return self._is_tty

    def write(self, text: str) -> int:
        if self._on_write is not None:
            self._on_write(text)
        self.writes.append(text)
        return len(text)

    def flush(self) -> None:
        self.flushed += 1
        if self._on_flush is not None:
            self._on_flush()

    def readline(self) -> str:
        self.reads += 1
        if self._on_readline is not None:
            return str(self._on_readline())
        return self._answer


def _fake_tty_sys(
    *,
    stdin_tty: bool = True,
    stdout_tty: bool = True,
    answer: str = "y\n",
    stdin_stream=None,
    stdout_stream=None,
):
    from types import SimpleNamespace

    return SimpleNamespace(
        stdin=stdin_stream
        if stdin_stream is not None
        else _FakeTerminalStream(is_tty=stdin_tty, answer=answer),
        stdout=stdout_stream
        if stdout_stream is not None
        else _FakeTerminalStream(is_tty=stdout_tty),
    )


def _prompt_with_tty(
    approval: VerificationCommandApproval,
    *,
    answer: str = "y",
    output_fn=None,
) -> HumanApprovalConfirmation | None:
    from unittest.mock import patch

    raw = answer if answer.endswith("\n") or answer == "" else f"{answer}\n"
    out_stream = _FakeTerminalStream(is_tty=True, on_write=output_fn)
    in_stream = _FakeTerminalStream(is_tty=True, answer=raw)
    with patch.object(
        va_module,
        "sys",
        _fake_tty_sys(stdin_stream=in_stream, stdout_stream=out_stream),
    ):
        return prompt_verification_approval(approval)


def _make_ctx(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "stage02.db"
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    project = Project(name="S02", root_path=str(repo), default_branch="main")
    db.add(project)
    db.flush()
    task = Task(project_id=project.id, name="T", description="D", role_required="implementer")
    db.add(task)
    db.flush()
    ws = Workspace(
        project_id=project.id,
        task_id=task.id,
        branch_name="agentos/task-1",
        worktree_path=str(repo),
        status="active",
    )
    db.add(ws)
    db.flush()
    proposal = IntegrationProposal(
        project_id=project.id,
        task_id=task.id,
        workspace_id=ws.id,
        source_branch="agentos/task-1",
        target_branch="main",
        base_commit="a" * 40,
        head_commit="b" * 40,
        diff_hash="c" * 64,
        diff_text="",
        status="VALIDATING",
        version=1,
    )
    db.add(proposal)
    db.commit()
    return repo, eng, db, project, task, proposal


def _explicit_sha(commands: list[VerificationCommand]) -> str:
    payload = json.dumps(
        [c.model_dump(mode="json") for c in commands],
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _approve_cmd(
    db,
    repo: Path,
    cmd: VerificationCommand,
    *,
    working_dir: Path | None = None,
    config_sources: tuple[str, ...] = ("explicit",),
    config_sha256: str | None = None,
    executable_path: str | None = None,
    scopes: tuple[str, ...] | None = None,
    ttl_seconds: int = 900,
    approved_by: str = "alice",
    now: datetime | None = None,
    redactor: SecretRedactor | None = None,
) -> VerificationCommandApproval:
    cwd = (working_dir or repo).resolve()
    argv = list(cmd.argv) if cmd.argv is not None else __import__("shlex").split(cmd.command or "")
    exe = executable_path or str(Path(argv[0]).resolve())
    eff_sha = config_sha256 or _explicit_sha([cmd])
    eff_scopes = scopes or tuple(sorted(set(cmd.scopes or [cmd.check_type])))
    binding = VerificationCommandBinding.create(
        canonical_repo_root=str(repo.resolve()),
        config_sources=config_sources,
        config_sha256=eff_sha,
        executable_path=exe,
        argv=argv,
        canonical_working_dir=str(cwd),
        scopes=eff_scopes,
        redactor=redactor or SecretRedactor(),
    )
    svc = VerificationApprovalService(db, redactor=redactor)
    req = svc.request_approval(binding, ttl_seconds=ttl_seconds, now=now)
    confirmation = _prompt_with_tty(req, answer="y")
    assert confirmation is not None
    return svc.grant_approval(
        req.id,
        approved_by=approved_by,
        confirmation=confirmation,
        actor_type="human_cli",
        now=now,
    )


def _py_cmd(code: str, *, check_type: str = "unit_tests", **kwargs) -> VerificationCommand:
    return VerificationCommand(
        check_type=check_type,  # type: ignore[arg-type]
        argv=[sys.executable, "-c", code],
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Default deny and approval lifecycle (1–9)
# ---------------------------------------------------------------------------


def test_verification_command_without_approval_is_skipped(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    runner = VerificationRunner(db)
    cmd = _py_cmd("print('hello')")
    res = runner.run_for_proposal(prop, working_dir=repo, commands=[cmd])
    assert res["all_passed"] is False
    assert res["checks"][0]["status"] == "SKIPPED"
    assert res["checks"][0]["reason_code"] == REASON_APPROVAL_REQUIRED
    db.close()
    eng.dispose()


def test_verification_command_without_approval_never_spawns_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    called = False

    async def _fail_exec(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("Process must not spawn without approval!")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fail_exec)
    runner = VerificationRunner(db)
    res = runner.run_for_proposal(prop, working_dir=repo, commands=[_py_cmd("print('x')")])
    assert called is False
    assert res["checks"][0]["status"] == "SKIPPED"
    assert res["all_passed"] is False
    db.close()
    eng.dispose()


def test_verification_approval_requires_explicit_human_grant(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cmd = _py_cmd("print('ok')")
    binding = VerificationCommandBinding.create(
        canonical_repo_root=str(repo.resolve()),
        config_sources=("explicit",),
        config_sha256=_explicit_sha([cmd]),
        executable_path=str(Path(sys.executable).resolve()),
        argv=cmd.argv or [],
        canonical_working_dir=str(repo.resolve()),
        scopes=("unit_tests",),
        redactor=SecretRedactor(),
    )
    svc = VerificationApprovalService(db)
    pending = svc.request_approval(binding)

    for bad_actor in ("", "system", "agent", "worker", "coding_agent", "auto"):
        conf = _prompt_with_tty(pending, answer="y")
        assert conf is not None
        with pytest.raises(VerificationApprovalError):
            svc.grant_approval(
                pending.id,
                approved_by=bad_actor,
                confirmation=conf,
                actor_type="human_cli",
            )

    conf = _prompt_with_tty(pending, answer="y")
    assert conf is not None
    with pytest.raises(VerificationApprovalError):
        svc.grant_approval(pending.id, approved_by="alice", confirmation=conf, actor_type="agent")

    res = VerificationRunner(db).run_for_proposal(prop, working_dir=repo, commands=[cmd])
    assert res["checks"][0]["status"] == "SKIPPED"
    db.close()
    eng.dispose()


def test_verification_approval_is_distinct_from_mutation_approval(tmp_path: Path) -> None:
    repo, eng, db, _proj, task, prop = _make_ctx(tmp_path)
    db.add(
        Approval(
            task_id=task.id,
            action_type="file_mutation",
            action_description="edit file",
            approval_status="approved",
            resolved_by="alice",
        )
    )
    db.commit()
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[_py_cmd("print('x')")]
    )
    assert res["checks"][0]["status"] == "SKIPPED"
    assert res["checks"][0]["reason_code"] == REASON_APPROVAL_REQUIRED
    assert res["all_passed"] is False
    db.close()
    eng.dispose()


def test_verification_approval_is_distinct_from_merge_approval(tmp_path: Path) -> None:
    repo, eng, db, _proj, task, prop = _make_ctx(tmp_path)
    db.add(
        Approval(
            task_id=task.id,
            action_type="integration_merge",
            action_description="merge proposal",
            approval_status="approved",
            resolved_by="alice",
        )
    )
    db.commit()
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[_py_cmd("print('x')")]
    )
    assert res["checks"][0]["status"] == "SKIPPED"
    assert res["checks"][0]["reason_code"] == REASON_APPROVAL_REQUIRED
    assert res["all_passed"] is False
    db.close()
    eng.dispose()


def test_verification_approval_expires_after_configured_ttl(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    t0 = datetime.now(UTC)
    cmd = _py_cmd("print('ok')")
    approval = _approve_cmd(db, repo, cmd, ttl_seconds=60, now=t0)
    # Also verify untrusted large TTL is hard-capped at 900s (15 min).
    capped = _approve_cmd(db, repo, _py_cmd("print('cap')"), ttl_seconds=99999, now=t0)
    assert (capped.expires_at.replace(tzinfo=UTC) - t0).total_seconds() <= 901

    res = VerificationRunner(db).run_for_proposal(
        prop,
        working_dir=repo,
        commands=[cmd],
        approval_id=approval.id,
        now=t0 + timedelta(seconds=61),
    )
    assert res["checks"][0]["status"] == "SKIPPED"
    assert res["checks"][0]["reason_code"] == REASON_APPROVAL_EXPIRED
    db.refresh(approval)
    assert approval.status == VerificationApprovalStatus.EXPIRED.value
    db.close()
    eng.dispose()


def test_verification_approval_revocation_blocks_execution(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cmd = _py_cmd("print('ok')")
    approval = _approve_cmd(db, repo, cmd)
    VerificationApprovalService(db).revoke_approval(
        approval.id, revoked_by="alice", reason="changed mind"
    )
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["checks"][0]["status"] == "SKIPPED"
    assert res["checks"][0]["reason_code"] == REASON_APPROVAL_REVOKED
    assert res["all_passed"] is False
    db.close()
    eng.dispose()


def test_verification_approval_is_audited(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    cmd = _py_cmd("print('ok')")
    approval = _approve_cmd(db, repo, cmd)
    VerificationApprovalService(db).revoke_approval(approval.id, revoked_by="alice")
    actions = {
        r.action
        for r in db.query(AuditLog)
        .filter(AuditLog.resource_type == "verification_command_approval")
        .all()
    }
    assert "verification_approval_requested" in actions
    assert "verification_approval_granted" in actions
    assert "verification_approval_revoked" in actions
    db.close()
    eng.dispose()


def test_each_execution_is_audited_against_its_approval(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cmd = _py_cmd("print('run')")
    approval = _approve_cmd(db, repo, cmd)
    runner = VerificationRunner(db)
    r1 = runner.run_for_proposal(prop, working_dir=repo, commands=[cmd], approval_id=approval.id)
    r2 = runner.run_for_proposal(prop, working_dir=repo, commands=[cmd], approval_id=approval.id)
    assert r1["all_passed"] is True and r2["all_passed"] is True
    exec_logs = (
        db.query(AuditLog)
        .filter(
            AuditLog.action == "verification_command_executed",
            AuditLog.resource_id == approval.id,
        )
        .all()
    )
    assert len(exec_logs) == 2
    assert all(log.metadata_json.get("approval_id") == approval.id for log in exec_logs)
    db.close()
    eng.dispose()


# ---------------------------------------------------------------------------
# Exact binding and invalidation (10–21)
# ---------------------------------------------------------------------------


def test_verification_approval_binds_canonical_repository_root(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    cmd = _py_cmd("print('ok')")
    approval = _approve_cmd(db, repo, cmd)
    assert approval.canonical_repo_root == str(repo.resolve())
    db.close()
    eng.dispose()


def test_verification_approval_rejects_different_repository_root(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    other_repo = tmp_path / "other_repo"
    other_repo.mkdir()
    cmd = _py_cmd("print('ok')")
    approval = _approve_cmd(db, repo, cmd)
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=other_repo, repo_root=other_repo, commands=[cmd], approval_id=approval.id
    )
    assert res["checks"][0]["status"] == "SKIPPED"
    assert res["checks"][0]["reason_code"] == REASON_APPROVAL_BINDING_MISMATCH
    db.close()
    eng.dispose()


def test_verification_approval_binds_configuration_sha256(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    cfg_file = repo / ".agentos.json"
    cfg_file.write_text(json.dumps({"verification": {"unit_tests": [sys.executable, "-c", "1"]}}))
    cmds, sources, sha, err = VerificationRunner(db).discover_commands_with_digest(repo)
    assert err is None and sources == [".agentos.json"]
    expected = VerificationRunner(db).discover_commands_with_digest(repo)[2]
    assert sha == expected
    approval = _approve_cmd(db, repo, cmds[0], config_sources=(".agentos.json",), config_sha256=sha)
    assert approval.config_sha256 == sha
    db.close()
    eng.dispose()


def test_configuration_change_invalidates_verification_approval(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cfg_file = repo / ".agentos.json"
    cfg_file.write_text(
        json.dumps({"verification": {"unit_tests": [sys.executable, "-c", "print(1)"]}})
    )
    runner = VerificationRunner(db)
    cmds, _, sha1, err = runner.discover_commands_with_digest(repo)
    assert err is None
    approval = _approve_cmd(
        db, repo, cmds[0], config_sources=(".agentos.json",), config_sha256=sha1
    )
    # Modify config file whitespace/comment equivalent — digest MUST change and invalidate approval.
    cfg_file.write_text(
        json.dumps({"verification": {"unit_tests": [sys.executable, "-c", "print(1)"]}}, indent=2)
    )
    res = runner.run_for_proposal(prop, working_dir=repo, approval_id=approval.id)
    assert res["checks"][0]["status"] == "SKIPPED"
    assert res["checks"][0]["reason_code"] == REASON_CONFIG_DIGEST_MISMATCH
    db.close()
    eng.dispose()


def test_verification_approval_binds_exact_executable(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    cmd = _py_cmd("print('ok')")
    approval = _approve_cmd(db, repo, cmd)
    assert approval.executable_path == str(Path(sys.executable).resolve())
    db.close()
    eng.dispose()


def test_executable_change_invalidates_verification_approval(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cmd = _py_cmd("print('ok')")
    approval = _approve_cmd(db, repo, cmd, executable_path="/bin/echo")
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["checks"][0]["status"] == "SKIPPED"
    assert res["checks"][0]["reason_code"] == REASON_EXECUTABLE_IDENTITY_MISMATCH
    db.close()
    eng.dispose()


def test_verification_approval_binds_ordered_argv(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    c1 = VerificationCommand(check_type="unit_tests", argv=[sys.executable, "-c", "print(1)"])
    c2 = VerificationCommand(check_type="unit_tests", argv=[sys.executable, "-c", "print(2)"])
    a1 = _approve_cmd(db, repo, c1)
    a2 = _approve_cmd(db, repo, c2)
    assert a1.command_binding_digest != a2.command_binding_digest
    db.close()
    eng.dispose()


def test_argv_change_invalidates_verification_approval(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    c1 = VerificationCommand(check_type="unit_tests", argv=[sys.executable, "-c", "print(1)"])
    c2 = VerificationCommand(check_type="unit_tests", argv=[sys.executable, "-c", "print(2)"])
    approval = _approve_cmd(db, repo, c1)
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[c2], approval_id=approval.id
    )
    assert res["checks"][0]["status"] == "SKIPPED"
    assert res["checks"][0]["reason_code"] in {
        REASON_CONFIG_DIGEST_MISMATCH,
        REASON_APPROVAL_BINDING_MISMATCH,
    }
    db.close()
    eng.dispose()


def test_verification_approval_binds_canonical_working_directory(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    sub = repo / "sub"
    sub.mkdir()
    cmd = _py_cmd("print('ok')", working_dir="sub")
    approval = _approve_cmd(db, repo, cmd, working_dir=sub)
    assert approval.canonical_working_dir == str(sub.resolve())
    db.close()
    eng.dispose()


def test_working_directory_change_invalidates_verification_approval(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    sub_a = repo / "sub_a"
    sub_b = repo / "sub_b"
    sub_a.mkdir()
    sub_b.mkdir()
    cmd = _py_cmd("print('ok')")
    approval = _approve_cmd(db, repo, cmd, working_dir=sub_a)
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=sub_b, repo_root=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["checks"][0]["status"] == "SKIPPED"
    assert res["checks"][0]["reason_code"] == REASON_VERIFICATION_CWD_DENIED
    db.close()
    eng.dispose()


def test_verification_approval_binds_explicit_scope(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    cmd = _py_cmd("print('ok')", scopes=["unit_tests", "lint"])
    approval = _approve_cmd(db, repo, cmd, scopes=("unit_tests", "lint"))
    assert sorted(approval.scopes_json) == ["lint", "unit_tests"]
    db.close()
    eng.dispose()


def test_scope_mismatch_blocks_execution(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cmd = _py_cmd("print('ok')", scopes=["unit_tests"])
    approval = _approve_cmd(db, repo, cmd, scopes=("unit_tests",))
    res = VerificationRunner(db).run_for_proposal(
        prop,
        working_dir=repo,
        commands=[cmd],
        approval_id=approval.id,
        required_scopes=("security",),
    )
    assert res["checks"][0]["status"] == "BLOCKED"
    assert res["checks"][0]["reason_code"] == REASON_VERIFICATION_SCOPE_DENIED
    db.close()
    eng.dispose()


# ---------------------------------------------------------------------------
# Shell and process safety (22–28)
# ---------------------------------------------------------------------------


def test_verification_runner_never_uses_shell_execution(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    shell_cmd = VerificationCommand(
        check_type="custom", argv=[sys.executable, "-c", "1"], shell=True
    )
    res = VerificationRunner(db).run_for_proposal(prop, working_dir=repo, commands=[shell_cmd])
    assert res["checks"][0]["status"] == "BLOCKED"
    assert res["checks"][0]["reason_code"] == REASON_SHELL_EXECUTION_FORBIDDEN
    assert res["all_passed"] is False
    db.close()
    eng.dispose()


def test_shell_metacharacters_are_passed_as_literal_arguments(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    sentinel = repo / "pwned_shell"
    payload = f"ok; touch {sentinel} && echo $(id) | cat `whoami`"
    cmd = VerificationCommand(
        check_type="custom",
        argv=[sys.executable, "-c", "import sys; print(sys.argv[1])", payload],
    )
    approval = _approve_cmd(db, repo, cmd)
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["all_passed"] is True
    assert not sentinel.exists()
    row = db.get(IntegrationCheck, res["checks"][0]["id"])
    assert payload in row.stdout
    db.close()
    eng.dispose()


def test_unapproved_command_cannot_create_sentinel_file(tmp_path: Path) -> None:
    """Real local-process sentinel test: unapproved command MUST NOT execute."""
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    sentinel = repo / "sentinel_created.txt"
    cmd = _py_cmd(f"from pathlib import Path; Path({str(sentinel)!r}).write_text('ran')")
    res = VerificationRunner(db).run_for_proposal(prop, working_dir=repo, commands=[cmd])
    assert res["checks"][0]["status"] == "SKIPPED"
    assert res["checks"][0]["reason_code"] == REASON_APPROVAL_REQUIRED
    assert not sentinel.exists()
    db.close()
    eng.dispose()


def test_invalid_command_configuration_does_not_spawn_process(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cfg_file = repo / ".agentos.json"
    cfg_file.write_text('{"verification": {"unit_tests": {"command": "pytest", "shell": true}}}')
    runner = VerificationRunner(db)
    res = runner.run_for_proposal(prop, working_dir=repo)
    assert res["all_passed"] is False
    assert res["checks"][0]["status"] == "BLOCKED"
    assert res["checks"][0]["reason_code"] == REASON_SHELL_EXECUTION_FORBIDDEN

    bad_quote = VerificationCommand(check_type="unit_tests", command="pytest 'unclosed")
    res2 = runner.run_for_proposal(prop, working_dir=repo, commands=[bad_quote])
    assert res2["all_passed"] is False
    assert res2["checks"][0]["status"] == "BLOCKED"
    assert res2["checks"][0]["reason_code"] == REASON_INVALID_COMMAND_CONFIG
    db.close()
    eng.dispose()


def test_symlinked_or_out_of_repository_working_directory_is_denied(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    sym = repo / "sym_dir"
    sym.symlink_to(outside)

    runner = VerificationRunner(db)
    cmd = _py_cmd("print('x')")
    for bad_cwd in (outside, sym, repo / ".." / "outside"):
        res = runner.run_for_proposal(prop, working_dir=bad_cwd, repo_root=repo, commands=[cmd])
        assert res["checks"][0]["status"] == "BLOCKED"
        assert res["checks"][0]["reason_code"] == REASON_VERIFICATION_CWD_DENIED
        assert res["all_passed"] is False
    db.close()
    eng.dispose()


def test_non_tty_without_existing_approval_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    cmd = _py_cmd("print('x')")
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], interactive_tty=True, human_actor="alice"
    )
    assert res["checks"][0]["status"] == "SKIPPED"
    assert res["checks"][0]["reason_code"] == REASON_APPROVAL_REQUIRED
    assert res["all_passed"] is False
    db.close()
    eng.dispose()


def test_tty_confirmation_defaults_to_no(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    cmd = _py_cmd("print('x')")
    binding = VerificationCommandBinding.create(
        canonical_repo_root=str(repo.resolve()),
        config_sources=("explicit",),
        config_sha256=_explicit_sha([cmd]),
        executable_path=str(Path(sys.executable).resolve()),
        argv=cmd.argv or [],
        canonical_working_dir=str(repo.resolve()),
        scopes=("unit_tests",),
        redactor=SecretRedactor(),
    )
    pending = VerificationApprovalService(db).request_approval(binding)
    lines: list[str] = []
    # Empty Enter -> default NO (no capability issued).
    assert _prompt_with_tty(pending, answer="", output_fn=lines.append) is None
    assert any(NATIVE_PRIVILEGE_WARNING in line for line in lines)
    conf = _prompt_with_tty(pending, answer="y", output_fn=lines.append)
    assert isinstance(conf, HumanApprovalConfirmation)
    assert conf.approval_id == pending.id
    db.close()
    eng.dispose()


# ---------------------------------------------------------------------------
# Environment and secret protection (29–37)
# ---------------------------------------------------------------------------


def test_verification_environment_uses_verification_sanitizer_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    monkeypatch.setattr(
        env_policy_module,
        "_read_parent_environment",
        lambda: {
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "OPENAI_API_KEY": "sk_DummyOpenAi00000000000",
            "GITHUB_TOKEN": "ghp_DummyGitHub0000000000",
            "UNAPPROVED_VAR": "should_not_exist",
        },
    )
    cmd = _py_cmd("import json, os; print(json.dumps(dict(os.environ)))")
    approval = _approve_cmd(db, repo, cmd)
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["all_passed"] is True
    row = db.get(IntegrationCheck, res["checks"][0]["id"])
    child_env = json.loads(row.stdout)
    assert child_env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert "OPENAI_API_KEY" not in child_env
    assert "GITHUB_TOKEN" not in child_env
    assert "UNAPPROVED_VAR" not in child_env
    db.close()
    eng.dispose()


def test_verification_environment_excludes_provider_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    monkeypatch.setattr(
        env_policy_module,
        "_read_parent_environment",
        lambda: {
            "PATH": "/usr/bin:/bin",
            "GROQ_API_KEY": "gsk_DummyGroq0000000000000",
            "GEMINI_API_KEY": "AIzaDummyGemini00000000000",
            "COPILOT_GITHUB_TOKEN": "ghp_DummyCopilot000000000",
            "GH_TOKEN": "ghp_DummyGh00000000000000",
        },
    )
    cmd = _py_cmd("import os; print(sorted(k for k in os.environ if 'KEY' in k or 'TOKEN' in k))")
    approval = _approve_cmd(db, repo, cmd)
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["all_passed"] is True
    row = db.get(IntegrationCheck, res["checks"][0]["id"])
    assert row.stdout.strip() == "[]"
    db.close()
    eng.dispose()


def test_verification_environment_does_not_inherit_unapproved_parent_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    monkeypatch.setattr(
        env_policy_module,
        "_read_parent_environment",
        lambda: {"PATH": "/usr/bin:/bin", "CUSTOM_SECRET_XYZ": "topsecret"},
    )
    cmd = _py_cmd("import os; print('CUSTOM_SECRET_XYZ' in os.environ)")
    approval = _approve_cmd(db, repo, cmd)
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["all_passed"] is True
    assert db.get(IntegrationCheck, res["checks"][0]["id"]).stdout.strip() == "False"
    db.close()
    eng.dispose()


def test_verification_environment_forces_dont_write_bytecode(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cmd = _py_cmd("import os; print(os.environ.get('PYTHONDONTWRITEBYTECODE'))")
    approval = _approve_cmd(db, repo, cmd)
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["all_passed"] is True
    assert db.get(IntegrationCheck, res["checks"][0]["id"]).stdout.strip() == "1"
    db.close()
    eng.dispose()


def test_untrusted_config_cannot_override_path_or_protected_environment(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cfg = repo / ".agentos.json"
    cfg.write_text(
        json.dumps(
            {
                "verification": {
                    "unit_tests": {
                        "argv": [sys.executable, "-c", "print('x')"],
                        "env": {"PATH": "/evil/bin"},
                    }
                }
            }
        )
    )
    res = VerificationRunner(db).run_for_proposal(prop, working_dir=repo)
    assert res["all_passed"] is False
    assert res["checks"][0]["status"] == "BLOCKED"
    assert res["checks"][0]["reason_code"] == REASON_INVALID_COMMAND_CONFIG
    db.close()
    eng.dispose()


def test_stdout_secret_is_redacted_before_persistence(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    dummy = "gsk_" + "SyntheticStdoutSecret12345"
    redactor = SecretRedactor([dummy])
    cmd = _py_cmd(f"print('leak={dummy}')")
    approval = _approve_cmd(db, repo, cmd, redactor=redactor)
    res = VerificationRunner(db, redactor=redactor).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["all_passed"] is True
    row = db.get(IntegrationCheck, res["checks"][0]["id"])
    assert dummy not in row.stdout
    assert REDACTED_MARKER in row.stdout
    db.close()
    eng.dispose()


def test_stderr_secret_is_redacted_before_persistence(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    dummy = "ghp_" + "SyntheticStderrSecret123456"
    redactor = SecretRedactor([dummy])
    cmd = _py_cmd(f"import sys; print('err={dummy}', file=sys.stderr)")
    approval = _approve_cmd(db, repo, cmd, redactor=redactor)
    res = VerificationRunner(db, redactor=redactor).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["all_passed"] is True
    row = db.get(IntegrationCheck, res["checks"][0]["id"])
    assert dummy not in row.stderr
    assert REDACTED_MARKER in row.stderr
    db.close()
    eng.dispose()


def test_command_preview_redacts_secret_like_arguments(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    dummy = "sk-proj-" + "SyntheticArgSecret123456"
    cmd = VerificationCommand(
        check_type="custom",
        argv=[sys.executable, "-c", "print('ok')", f"--token={dummy}"],
    )
    approval = _approve_cmd(db, repo, cmd)
    assert dummy not in approval.argv_redacted_preview
    assert REDACTED_MARKER in approval.argv_redacted_preview
    db.close()
    eng.dispose()


def test_redaction_failure_does_not_persist_raw_output(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    raw_secret = "RAW_SHOULD_NOT_PERSIST_999"

    class _BoomRedactor(SecretRedactor):
        def __init__(self) -> None:
            super().__init__()
            self.fail = False

        def redact_text(self, text):
            if self.fail and raw_secret in str(text):
                raise RuntimeError("redactor failure")
            return super().redact_text(text)

    boom = _BoomRedactor()
    cmd = _py_cmd(f"print('{raw_secret}')")
    approval = _approve_cmd(db, repo, cmd, redactor=boom)
    boom.fail = True
    res = VerificationRunner(db, redactor=boom).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["all_passed"] is False
    assert res["checks"][0]["status"] == "BLOCKED"
    assert res["checks"][0]["reason_code"] == REASON_REDACTION_FAILED
    row = db.get(IntegrationCheck, res["checks"][0]["id"])
    assert raw_secret not in row.stdout
    assert raw_secret not in row.stderr
    db.close()
    eng.dispose()


# ---------------------------------------------------------------------------
# Resource limits and truthful reporting (38–47)
# ---------------------------------------------------------------------------


def test_verification_timeout_is_enforced(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cmd = _py_cmd("import time; time.sleep(5)", timeout_seconds=1)
    approval = _approve_cmd(db, repo, cmd)
    started = time.monotonic()
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert time.monotonic() - started < 4.0
    assert res["all_passed"] is False
    assert res["checks"][0]["status"] == "TIMED_OUT"
    assert res["checks"][0]["reason_code"] == REASON_TIMED_OUT
    db.close()
    eng.dispose()


def test_verification_timeout_cannot_exceed_hard_maximum(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    cfg = repo / ".agentos.json"
    cfg.write_text(
        json.dumps(
            {
                "verification": {
                    "unit_tests": {
                        "argv": [sys.executable, "-c", "print('ok')"],
                        "timeout_seconds": 99999,
                    }
                }
            }
        )
    )
    cmds, _, _, err = VerificationRunner(db).discover_commands_with_digest(repo)
    assert err is None
    assert cmds[0].timeout_seconds == MAX_TIMEOUT_SECONDS
    with pytest.raises(ValidationError):
        VerificationCommand(check_type="unit_tests", argv=["echo", "hi"], timeout_seconds=999)
    db.close()
    eng.dispose()


def test_verification_output_limit_is_enforced(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cmd = _py_cmd("import sys; sys.stdout.write('A' * 200000); sys.stdout.flush()")
    approval = _approve_cmd(db, repo, cmd)
    runner = VerificationRunner(db, max_output_bytes=8192)
    res = runner.run_for_proposal(prop, working_dir=repo, commands=[cmd], approval_id=approval.id)
    assert res["all_passed"] is False
    assert res["checks"][0]["status"] == "OUTPUT_LIMIT_EXCEEDED"
    assert res["checks"][0]["reason_code"] == REASON_OUTPUT_LIMIT_EXCEEDED
    row = db.get(IntegrationCheck, res["checks"][0]["id"])
    assert len(row.stdout.encode("utf-8")) + len(row.stderr.encode("utf-8")) <= 8192
    db.close()
    eng.dispose()


def test_output_limit_terminates_child_process(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    sentinel = repo / "after_output_cap"
    cmd = _py_cmd(
        "import sys, time; from pathlib import Path; "
        "sys.stdout.write('B' * 65536); sys.stdout.flush(); "
        f"time.sleep(2); Path({str(sentinel)!r}).write_text('still_alive')"
    )
    approval = _approve_cmd(db, repo, cmd)
    started = time.monotonic()
    res = VerificationRunner(db, max_output_bytes=4096).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["checks"][0]["status"] == "OUTPUT_LIMIT_EXCEEDED"
    assert time.monotonic() - started < 1.8
    assert not sentinel.exists()
    db.close()
    eng.dispose()


def test_timeout_terminates_child_process(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    sentinel = repo / "after_timeout"
    cmd = _py_cmd(
        f"import time; from pathlib import Path; time.sleep(3); "
        f"Path({str(sentinel)!r}).write_text('survived')",
        timeout_seconds=1,
    )
    approval = _approve_cmd(db, repo, cmd)
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["checks"][0]["status"] == "TIMED_OUT"
    time.sleep(0.3)
    assert not sentinel.exists()
    db.close()
    eng.dispose()


def test_skipped_verification_keeps_all_passed_false(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    runner = VerificationRunner(db)
    r_skip = runner.run_for_proposal(prop, working_dir=repo, skip_execution=True)
    assert r_skip["all_passed"] is False
    r_unapproved = runner.run_for_proposal(
        prop, working_dir=repo, commands=[_py_cmd("print('ok')")]
    )
    assert r_unapproved["checks"][0]["status"] == "SKIPPED"
    assert r_unapproved["all_passed"] is False
    db.close()
    eng.dispose()


def test_blocked_verification_keeps_all_passed_false(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cmd = VerificationCommand(check_type="custom", argv=[sys.executable, "-c", "1"], shell=True)
    res = VerificationRunner(db).run_for_proposal(prop, working_dir=repo, commands=[cmd])
    assert res["checks"][0]["status"] == "BLOCKED"
    assert res["all_passed"] is False
    db.close()
    eng.dispose()


def test_empty_or_unexecuted_verification_cannot_report_all_passed(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    res = VerificationRunner(db).run_for_proposal(prop, working_dir=repo, commands=[])
    assert res["all_passed"] is False
    assert res["checks"] == []
    db.close()
    eng.dispose()


def test_nonzero_exit_is_failed_not_skipped(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cmd = _py_cmd("import sys; sys.exit(7)")
    approval = _approve_cmd(db, repo, cmd)
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["all_passed"] is False
    assert res["checks"][0]["status"] == "FAILED"
    assert res["checks"][0]["exit_code"] == 7
    db.close()
    eng.dispose()


def test_success_is_reported_only_after_actual_zero_exit(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cmd = _py_cmd("print('verified_ok')")
    approval = _approve_cmd(db, repo, cmd)
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["all_passed"] is True
    assert res["checks"][0]["status"] == "PASSED"
    assert res["checks"][0]["exit_code"] == 0
    assert db.get(IntegrationCheck, res["checks"][0]["id"]).stdout.strip() == "verified_ok"
    db.close()
    eng.dispose()


def test_alembic_b8c6d3e5f709_upgrade_downgrade_disposable_db(tmp_path: Path) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    db_file = tmp_path / "alembic_s02.db"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file}")

    command.upgrade(cfg, "head")
    eng = create_engine(f"sqlite:///{db_file}")
    assert "verification_command_approvals" in inspect(eng).get_table_names()
    eng.dispose()

    command.downgrade(cfg, "a7b5c2d4e608")
    eng = create_engine(f"sqlite:///{db_file}")
    assert "verification_command_approvals" not in inspect(eng).get_table_names()
    eng.dispose()

    command.upgrade(cfg, "head")
    eng = create_engine(f"sqlite:///{db_file}")
    assert "verification_command_approvals" in inspect(eng).get_table_names()
    eng.dispose()
    # Keep unused import reference valid
    assert verification_module.MAX_COMBINED_OUTPUT_BYTES == 1_048_576


# ---------------------------------------------------------------------------
# Stage 0.2R1 — R1: Native privilege warning on every CLI approval path
# ---------------------------------------------------------------------------


def _make_pending_approval(
    db, repo: Path, cmd: VerificationCommand
) -> VerificationCommandApproval:
    argv = list(cmd.argv) if cmd.argv is not None else __import__("shlex").split(cmd.command or "")
    binding = VerificationCommandBinding.create(
        canonical_repo_root=str(repo.resolve()),
        config_sources=("explicit",),
        config_sha256=_explicit_sha([cmd]),
        executable_path=str(Path(argv[0]).resolve()),
        argv=argv,
        canonical_working_dir=str(repo.resolve()),
        scopes=tuple(sorted(set(cmd.scopes or [cmd.check_type]))),
        redactor=SecretRedactor(),
    )
    return VerificationApprovalService(db).request_approval(binding, requested_by="test")


def test_approval_cli_yes_displays_native_privilege_warning_before_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    import app.cli as cli_module
    from app.workspaces import verification_approval as va_module

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('r1')"))
    events: list[str] = []
    captured: list[str] = []

    def _on_write(text: str) -> None:
        captured.append(text)
        if NATIVE_PRIVILEGE_WARNING in text:
            events.append("warning")

    def _on_readline() -> str:
        events.append("prompt")
        return "y\n"

    monkeypatch.setattr(cli_module, "db", lambda: db)
    monkeypatch.setattr(
        va_module,
        "sys",
        _fake_tty_sys(
            stdin_stream=_FakeTerminalStream(is_tty=True, on_readline=_on_readline),
            stdout_stream=_FakeTerminalStream(is_tty=True, on_write=_on_write),
        ),
    )
    orig_grant = VerificationApprovalService.grant_approval

    def _recording_grant(self, *args, **kwargs):
        events.append("grant")
        return orig_grant(self, *args, **kwargs)

    monkeypatch.setattr(VerificationApprovalService, "grant_approval", _recording_grant)

    result = CliRunner().invoke(
        cli_module.app,
        ["verification-approvals", "approve", pending.id, "--yes", "--actor", "alice"],
    )
    assert result.exit_code == 0, result.output
    assert events == ["warning", "prompt", "grant"]
    assert events.count("warning") == 1
    assert events.index("warning") < events.index("grant")
    assert any(NATIVE_PRIVILEGE_WARNING in line for line in captured)

    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.APPROVED.value
    assert pending.approved_by == "alice"
    audits = (
        db.query(AuditLog)
        .filter(
            AuditLog.resource_id == pending.id,
            AuditLog.action == "verification_approval_granted",
        )
        .all()
    )
    assert len(audits) == 1
    db.close()
    eng.dispose()


def test_approval_cli_interactive_displays_native_privilege_warning_before_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    import app.cli as cli_module
    from app.workspaces import verification_approval as va_module

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('r1-tty')"))
    events: list[str] = []

    def _on_write(text: str) -> None:
        if NATIVE_PRIVILEGE_WARNING in text:
            events.append("warning")
        elif "Approval ID:" in text:
            events.append("details")

    def _on_readline() -> str:
        events.append("prompt")
        return "y\n"

    monkeypatch.setattr(cli_module, "db", lambda: db)
    monkeypatch.setattr(
        va_module,
        "sys",
        _fake_tty_sys(
            stdin_stream=_FakeTerminalStream(is_tty=True, on_readline=_on_readline),
            stdout_stream=_FakeTerminalStream(is_tty=True, on_write=_on_write),
        ),
    )
    orig_grant = VerificationApprovalService.grant_approval

    def _recording_grant(self, *args, **kwargs):
        events.append("grant")
        return orig_grant(self, *args, **kwargs)

    monkeypatch.setattr(VerificationApprovalService, "grant_approval", _recording_grant)

    result = CliRunner().invoke(
        cli_module.app,
        ["verification-approvals", "approve", pending.id, "--actor", "alice"],
    )
    assert result.exit_code == 0, result.output
    assert events == ["warning", "details", "prompt", "grant"]
    assert events.count("warning") == 1

    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.APPROVED.value
    db.close()
    eng.dispose()


def test_approval_cli_without_yes_does_not_grant_when_confirmation_is_declined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    import app.cli as cli_module
    from app.workspaces import verification_approval as va_module

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('r1-decline')"))
    events: list[str] = []

    def _on_write(text: str) -> None:
        if NATIVE_PRIVILEGE_WARNING in text:
            events.append("warning")

    def _on_readline() -> str:
        events.append("prompt")
        return "\n"  # Default must be No.

    monkeypatch.setattr(cli_module, "db", lambda: db)
    monkeypatch.setattr(
        va_module,
        "sys",
        _fake_tty_sys(
            stdin_stream=_FakeTerminalStream(is_tty=True, on_readline=_on_readline),
            stdout_stream=_FakeTerminalStream(is_tty=True, on_write=_on_write),
        ),
    )

    result = CliRunner().invoke(
        cli_module.app,
        ["verification-approvals", "approve", pending.id, "--actor", "alice"],
    )
    assert result.exit_code != 0
    assert events == ["warning", "prompt"]

    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value
    db.close()
    eng.dispose()


def test_approval_cli_yes_does_not_bypass_human_actor_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    import app.cli as cli_module
    from app.workspaces import verification_approval as va_module

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('r1-actor')"))
    monkeypatch.setattr(cli_module, "db", lambda: db)

    for bad_actor in ("system", "agent", "worker"):
        events: list[str] = []

        def _on_write(text: str, _events=events) -> None:
            if NATIVE_PRIVILEGE_WARNING in text:
                _events.append("warning")

        monkeypatch.setattr(
            va_module,
            "sys",
            _fake_tty_sys(
                stdin_stream=_FakeTerminalStream(is_tty=True, answer="y\n"),
                stdout_stream=_FakeTerminalStream(is_tty=True, on_write=_on_write),
            ),
        )
        result = CliRunner().invoke(
            cli_module.app,
            ["verification-approvals", "approve", pending.id, "--yes", "--actor", bad_actor],
        )
        assert result.exit_code != 0
        assert events == ["warning"]
        db.refresh(pending)
        assert pending.status == VerificationApprovalStatus.PENDING.value

    db.close()
    eng.dispose()


# ---------------------------------------------------------------------------
# Stage 0.2R1 — R2: Single overall subprocess execution deadline & cleanup
# ---------------------------------------------------------------------------


def _pid_alive(pid: int) -> bool:
    import os

    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _wait_for_pid_file(pid_file: Path, timeout: float = 1.0) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pid_file.exists():
            text = pid_file.read_text(encoding="utf-8").strip()
            if text.isdigit():
                return int(text)
        time.sleep(0.02)
    raise AssertionError(f"Timed out waiting for PID file: {pid_file}")


def test_verification_overall_deadline_covers_process_wait_and_stream_drain(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cleanup_budget = (
        verification_module.TERMINATE_GRACE_SECONDS
        + verification_module.KILL_WAIT_SECONDS
        + verification_module.CLEANUP_DRAIN_SECONDS
    )
    # Write output for ~0.5s, close stdout/stderr, then stay alive for 5s.
    # Under the old sequential implementation this could consume up to 2 * timeout.
    cmd = _py_cmd(
        "import os, time; "
        "os.write(1, b'chunk1\\n'); time.sleep(0.5); os.write(1, b'chunk2\\n'); "
        "os.close(1); os.close(2); time.sleep(5)",
        timeout_seconds=1,
    )
    approval = _approve_cmd(db, repo, cmd)
    started = time.monotonic()
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    elapsed = time.monotonic() - started
    assert res["all_passed"] is False
    assert res["checks"][0]["status"] == "TIMED_OUT"
    assert res["checks"][0]["reason_code"] == REASON_TIMED_OUT
    assert elapsed < 1.0 + cleanup_budget + 0.5
    db.close()
    eng.dispose()


def test_verification_timeout_when_child_closes_streams_but_keeps_running(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    pid_file = repo / "closed_streams.pid"
    cleanup_budget = (
        verification_module.TERMINATE_GRACE_SECONDS
        + verification_module.KILL_WAIT_SECONDS
        + verification_module.CLEANUP_DRAIN_SECONDS
    )
    cmd = _py_cmd(
        "import os, time; from pathlib import Path; "
        f"Path({str(pid_file)!r}).write_text(str(os.getpid())); "
        "os.close(1); os.close(2); time.sleep(10)",
        timeout_seconds=1,
    )
    approval = _approve_cmd(db, repo, cmd)
    started = time.monotonic()
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    elapsed = time.monotonic() - started
    assert res["checks"][0]["status"] == "TIMED_OUT"
    assert elapsed < 1.0 + cleanup_budget + 0.6
    child_pid = _wait_for_pid_file(pid_file, timeout=0.5)
    assert not _pid_alive(child_pid)
    db.close()
    eng.dispose()


def test_verification_overall_timeout_terminates_process_group(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    desc_pid_file = repo / "descendant.pid"
    # Parent spawns a descendant in the SAME process group that holds stdout open,
    # waits until descendant writes its PID, then parent exits immediately.
    parent_code = (
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        f"pf = Path({str(desc_pid_file)!r})\n"
        "child_code = (\n"
        "    'import os, time; from pathlib import Path; '\n"
        "    f'Path({str(pf)!r}).write_text(str(os.getpid())); time.sleep(10)'\n"
        ")\n"
        "subprocess.Popen([sys.executable, '-c', child_code])\n"
        "deadline = time.monotonic() + 0.8\n"
        "while time.monotonic() < deadline and not pf.exists():\n"
        "    time.sleep(0.02)\n"
    )
    cmd = _py_cmd(parent_code, timeout_seconds=1)
    approval = _approve_cmd(db, repo, cmd)
    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["checks"][0]["status"] == "TIMED_OUT"
    desc_pid = _wait_for_pid_file(desc_pid_file, timeout=0.5)
    assert not _pid_alive(desc_pid)
    db.close()
    eng.dispose()


def test_verification_output_limit_still_terminates_process_group(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    desc_pid_file = repo / "descendant_cap.pid"
    parent_code = (
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        f"pf = Path({str(desc_pid_file)!r})\n"
        "child_code = (\n"
        "    'import os, time; from pathlib import Path; '\n"
        "    f'Path({str(pf)!r}).write_text(str(os.getpid())); time.sleep(10)'\n"
        ")\n"
        "subprocess.Popen([sys.executable, '-c', child_code])\n"
        # Only as long as the child needs to start, which takes a while on a busy computer.
        "deadline = time.monotonic() + 8\n"
        "while time.monotonic() < deadline and not pf.exists():\n"
        "    time.sleep(0.02)\n"
        "sys.stdout.write('X' * 65536)\n"
        "sys.stdout.flush()\n"
        "time.sleep(10)\n"
    )
    cmd = _py_cmd(parent_code, timeout_seconds=20)
    approval = _approve_cmd(db, repo, cmd)
    res = VerificationRunner(db, max_output_bytes=4096).run_for_proposal(
        prop, working_dir=repo, commands=[cmd], approval_id=approval.id
    )
    assert res["checks"][0]["status"] == "OUTPUT_LIMIT_EXCEEDED"
    row = db.get(IntegrationCheck, res["checks"][0]["id"])
    assert len(row.stdout.encode("utf-8")) + len(row.stderr.encode("utf-8")) <= 4096
    desc_pid = _wait_for_pid_file(desc_pid_file, timeout=0.5)
    assert not _pid_alive(desc_pid)
    db.close()
    eng.dispose()


def test_verification_stream_drain_tasks_are_cleaned_up_after_timeout(tmp_path: Path) -> None:
    from app.security.env_policy import EnvProfile, SubprocessEnvSanitizer

    pid_file = tmp_path / "cancel_cleanup.pid"
    sanitized = SubprocessEnvSanitizer().sanitize(EnvProfile.VERIFICATION)

    async def _run_timeout_and_cancel() -> None:
        status, exit_code, _out, _err, rcode = await verification_module._execute_bounded_exec(
            sys.executable,
            ["-c", "import os, time; os.close(1); os.close(2); time.sleep(10)"],
            cwd=tmp_path,
            env=sanitized,
            timeout_seconds=1,
            max_output_bytes=4096,
        )
        assert status == "TIMED_OUT"
        assert exit_code is None
        assert rcode == REASON_TIMED_OUT
        leftover = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        assert leftover == []

        # Also verify external task cancellation propagates after terminating the child.
        task = asyncio.create_task(
            verification_module._execute_bounded_exec(
                sys.executable,
                [
                    "-c",
                    "import os, time; from pathlib import Path; "
                    f"Path({str(pid_file)!r}).write_text(str(os.getpid())); time.sleep(10)",
                ],
                cwd=tmp_path,
                env=sanitized,
                timeout_seconds=10,
                max_output_bytes=4096,
            )
        )
        child_pid = await asyncio.to_thread(_wait_for_pid_file, pid_file, 1.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not _pid_alive(child_pid)
        leftover_after_cancel = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        assert leftover_after_cancel == []

    asyncio.run(_run_timeout_and_cancel())


# ---------------------------------------------------------------------------
# Stage 0.2R1 — R3: Fail-closed verification aggregation for mixed results
# ---------------------------------------------------------------------------


def test_mixed_passed_and_skipped_verification_reports_all_passed_false(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cmd_a = _py_cmd("print('cmd_a_ok')", check_type="unit_tests")
    cmd_b = _py_cmd("print('cmd_b_unapproved')", check_type="lint")
    # Pre-approve ONLY cmd_a using the exact config digest for [cmd_a, cmd_b].
    _approve_cmd(db, repo, cmd_a, config_sha256=_explicit_sha([cmd_a, cmd_b]))

    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd_a, cmd_b]
    )
    assert res["all_passed"] is False
    assert len(res["checks"]) == 2
    by_type = {c["check_type"]: c for c in res["checks"]}
    assert by_type["unit_tests"]["status"] == "PASSED"
    assert by_type["unit_tests"]["executed"] is True
    assert by_type["unit_tests"]["exit_code"] == 0
    assert by_type["lint"]["status"] == "SKIPPED"
    assert by_type["lint"]["executed"] is False
    assert by_type["lint"]["exit_code"] is None
    # cmd_a holds an approval for the same repo/config/exe/cwd under scope unit_tests;
    # validate_for_execution must refuse cmd_b under scope lint.
    assert by_type["lint"]["reason_code"] == REASON_VERIFICATION_SCOPE_DENIED
    assert "lint" in res["failed_checks"]

    persisted = db.query(IntegrationCheck).filter(IntegrationCheck.proposal_id == prop.id).all()
    assert len(persisted) == 2
    assert {r.check_type: r.status for r in persisted} == {
        "unit_tests": "PASSED",
        "lint": "SKIPPED",
    }
    db.close()
    eng.dispose()


def test_mixed_passed_and_blocked_verification_reports_all_passed_false(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cmd_a = _py_cmd("print('cmd_a_ok')", check_type="unit_tests")
    cmd_b = VerificationCommand(
        check_type="security",
        argv=[sys.executable, "-c", "print('should_not_run')"],
        shell=True,
    )
    _approve_cmd(db, repo, cmd_a, config_sha256=_explicit_sha([cmd_a, cmd_b]))

    res = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd_a, cmd_b]
    )
    assert res["all_passed"] is False
    assert len(res["checks"]) == 2
    by_type = {c["check_type"]: c for c in res["checks"]}
    assert by_type["unit_tests"]["status"] == "PASSED"
    assert by_type["unit_tests"]["executed"] is True
    assert by_type["unit_tests"]["exit_code"] == 0
    assert by_type["security"]["status"] == "BLOCKED"
    assert by_type["security"]["executed"] is False
    assert by_type["security"]["exit_code"] is None
    assert by_type["security"]["reason_code"] == REASON_SHELL_EXECUTION_FORBIDDEN
    assert "security" in res["failed_checks"]

    persisted = db.query(IntegrationCheck).filter(IntegrationCheck.proposal_id == prop.id).all()
    assert len(persisted) == 2
    assert {r.check_type: r.status for r in persisted} == {
        "unit_tests": "PASSED",
        "security": "BLOCKED",
    }
    db.close()
    eng.dispose()


def test_all_configured_verification_commands_must_pass(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    cmd_a = _py_cmd("print('a_ok')", check_type="unit_tests")
    cmd_b = _py_cmd("print('b_ok')", check_type="lint")
    digest_pass = _explicit_sha([cmd_a, cmd_b])
    _approve_cmd(db, repo, cmd_a, config_sha256=digest_pass)
    _approve_cmd(db, repo, cmd_b, config_sha256=digest_pass)

    res_pass = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd_a, cmd_b]
    )
    assert res_pass["all_passed"] is True
    assert len(res_pass["checks"]) == 2
    assert all(
        c["status"] == "PASSED" and c["executed"] is True and c["exit_code"] == 0
        for c in res_pass["checks"]
    )
    assert res_pass["failed_checks"] == []

    # Same-category non-PASSED must NOT be overwritten by a later PASSED command.
    cmd_fail = _py_cmd("import sys; sys.exit(3)", check_type="lint")
    cmd_ok_same_cat = _py_cmd("print('ok')", check_type="lint")
    digest_mixed = _explicit_sha([cmd_fail, cmd_ok_same_cat])
    _approve_cmd(db, repo, cmd_fail, config_sha256=digest_mixed)
    _approve_cmd(db, repo, cmd_ok_same_cat, config_sha256=digest_mixed)

    res_mixed = VerificationRunner(db).run_for_proposal(
        prop, working_dir=repo, commands=[cmd_fail, cmd_ok_same_cat]
    )
    assert res_mixed["all_passed"] is False
    assert res_mixed["lint"] == "failed"
    assert "lint" in res_mixed["failed_checks"]
    db.close()
    eng.dispose()


def test_partial_verification_execution_cannot_authorize_proposal_merge(tmp_path: Path) -> None:
    import subprocess

    from app.database.models import ProposalStatus
    from app.services.workspace_service import WorkspaceService
    from app.workspaces.proposals import (
        IntegrationProposalService,
        InvalidProposalTransitionError,
    )

    repo = tmp_path / "git_repo"
    repo.mkdir()
    for args in (
        ("init", "-b", "main"),
        ("config", "user.email", "agentos@example.test"),
        ("config", "user.name", "AgentOS"),
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    (repo / "README.md").write_text("baseline\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "commit", "-m", "baseline"], cwd=repo, check=True, capture_output=True, text=True
    )

    eng = create_engine(f"sqlite:///{tmp_path / 'prop_r3.db'}")
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    project = Project(name="R3Proj", root_path=str(repo), default_branch="main")
    db.add(project)
    db.commit()
    task = Task(
        project_id=project.id, name="R3 task", description="desc", role_required="implementer"
    )
    db.add(task)
    db.commit()

    ws_service = WorkspaceService(db)
    ws = ws_service.create_or_resume(project, task)
    from app.workspaces.ownership import FileOwnershipManager, OwnershipScope

    FileOwnershipManager(db).claim(
        project_id=project.id,
        scope=OwnershipScope(
            task_id=task.id,
            workspace_id=ws.id,
            write_paths=["feature.py"],
        ),
    )
    wt = Path(ws.worktree_path)
    (wt / "feature.py").write_text("VALUE = 42\n", encoding="utf-8")
    ws_service.checkpoint_successful_changes(ws)

    cmd_a = _py_cmd("print('a_ok')", check_type="unit_tests")
    cmd_b = _py_cmd("print('b_unapproved')", check_type="lint")
    _approve_cmd(db, wt, cmd_a, config_sha256=_explicit_sha([cmd_a, cmd_b]))

    proposals = IntegrationProposalService(db)
    proposal = proposals.create_proposal(
        project_id=project.id,
        task_id=task.id,
        workspace_id=ws.id,
        run_verification=True,
        verification_commands=[cmd_a, cmd_b],
    )
    assert proposal.status == ProposalStatus.CHECKS_FAILED.value
    assert proposal.verification_json["all_passed"] is False
    assert len(proposal.verification_json["checks"]) == 2
    assert len(proposals.get_checks(proposal.id)) == 2
    with pytest.raises(InvalidProposalTransitionError):
        proposals.approve(proposal.id, actor="alice")
    with pytest.raises(InvalidProposalTransitionError):
        proposals.apply(proposal.id, actor="alice")

    # Explicit run_verification=False retains authorized bypass semantics.
    bypassed = proposals.refresh_proposal(proposal.id, run_verification=False)
    assert bypassed.status == ProposalStatus.READY_FOR_REVIEW.value
    assert bypassed.verification_json["all_passed"] is False
    db.close()
    eng.dispose()


# ---------------------------------------------------------------------------
# Stage 0.2R1-H1: Human approval authority hardening (Scenarios A–G)
# ---------------------------------------------------------------------------


def test_approval_cli_yes_without_tty_does_not_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario A: --yes with default actor 'cli' and no TTY must fail closed."""
    from typer.testing import CliRunner

    import app.cli as cli_module

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('h1-a')"))
    monkeypatch.setattr(cli_module, "db", lambda: db)
    monkeypatch.setattr(va_module, "sys", _fake_tty_sys(stdin_tty=False, stdout_tty=False))

    result = CliRunner().invoke(
        cli_module.app,
        ["verification-approvals", "approve", pending.id, "--yes"],
    )
    assert result.exit_code != 0
    normalized_output = " ".join(result.output.lower().split())
    assert REASON_INTERACTIVE_TERMINAL_REQUIRED in result.output
    assert "interactive human confirmation" in normalized_output
    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value
    assert (
        db.query(AuditLog)
        .filter(
            AuditLog.resource_id == pending.id,
            AuditLog.action == "verification_approval_granted",
        )
        .count()
        == 0
    )
    db.close()
    eng.dispose()


def test_approval_cli_yes_still_requires_interactive_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario C with --yes: TTY attached but declined (default No) must not grant."""
    from typer.testing import CliRunner

    import app.cli as cli_module
    from app.workspaces import verification_approval as va_module

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('h1-c')"))
    events: list[str] = []

    def _on_write(text: str) -> None:
        if NATIVE_PRIVILEGE_WARNING in text:
            events.append("warning")
        elif "Approval ID:" in text:
            events.append("approval_details")

    def _on_readline() -> str:
        events.append("prompt")
        return "\n"

    monkeypatch.setattr(cli_module, "db", lambda: db)
    monkeypatch.setattr(
        va_module,
        "sys",
        _fake_tty_sys(
            stdin_stream=_FakeTerminalStream(is_tty=True, on_readline=_on_readline),
            stdout_stream=_FakeTerminalStream(is_tty=True, on_write=_on_write),
        ),
    )

    result = CliRunner().invoke(
        cli_module.app,
        ["verification-approvals", "approve", pending.id, "--yes"],
    )
    assert result.exit_code != 0
    assert events == ["warning", "approval_details", "prompt"]
    assert events.count("warning") == 1
    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value
    assert (
        db.query(AuditLog)
        .filter(
            AuditLog.resource_id == pending.id,
            AuditLog.action == "verification_approval_granted",
        )
        .count()
        == 0
    )
    db.close()
    eng.dispose()


def test_approval_cli_yes_grants_only_after_explicit_tty_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario D with --yes: exact event order through capability issuance and grant."""
    from typer.testing import CliRunner

    import app.cli as cli_module
    from app.workspaces import verification_approval as va_module

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('h1-d')"))
    events: list[str] = []

    def _on_write(text: str) -> None:
        if NATIVE_PRIVILEGE_WARNING in text:
            events.append("warning")
        elif "Approval ID:" in text:
            events.append("approval_details")

    def _on_readline() -> str:
        events.append("prompt")
        return "y\n"

    monkeypatch.setattr(cli_module, "db", lambda: db)
    monkeypatch.setattr(
        va_module,
        "sys",
        _fake_tty_sys(
            stdin_stream=_FakeTerminalStream(is_tty=True, on_readline=_on_readline),
            stdout_stream=_FakeTerminalStream(is_tty=True, on_write=_on_write),
        ),
    )

    orig_issue = va_module._issue_human_confirmation

    def _recording_issue(approval_id: str) -> HumanApprovalConfirmation:
        events.append("confirmation_issued")
        return orig_issue(approval_id)

    monkeypatch.setattr(va_module, "_issue_human_confirmation", _recording_issue)
    orig_grant = VerificationApprovalService.grant_approval

    def _recording_grant(self, *args, **kwargs):
        events.append("grant")
        return orig_grant(self, *args, **kwargs)

    monkeypatch.setattr(VerificationApprovalService, "grant_approval", _recording_grant)

    result = CliRunner().invoke(
        cli_module.app,
        ["verification-approvals", "approve", pending.id, "--yes", "--actor", "alice"],
    )
    assert result.exit_code == 0, result.output
    assert events == [
        "warning",
        "approval_details",
        "prompt",
        "confirmation_issued",
        "grant",
    ]
    assert events.count("warning") == 1
    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.APPROVED.value
    assert (
        db.query(AuditLog)
        .filter(
            AuditLog.resource_id == pending.id,
            AuditLog.action == "verification_approval_granted",
        )
        .count()
        == 1
    )
    db.close()
    eng.dispose()


def test_approval_cli_default_actor_does_not_establish_human_authorization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default actor 'cli' cannot authorize non-interactively or when TTY declines."""
    from typer.testing import CliRunner

    import app.cli as cli_module
    from app.workspaces import verification_approval as va_module

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('h1-default-actor')"))
    monkeypatch.setattr(cli_module, "db", lambda: db)

    # Non-interactive with default actor 'cli'.
    monkeypatch.setattr(va_module, "sys", _fake_tty_sys(stdin_tty=False, stdout_tty=False))
    r_non_tty = CliRunner().invoke(
        cli_module.app,
        ["verification-approvals", "approve", pending.id, "--yes"],
    )
    assert r_non_tty.exit_code != 0
    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value

    # TTY attached with default actor 'cli', declined.
    monkeypatch.setattr(
        va_module, "sys", _fake_tty_sys(stdin_tty=True, stdout_tty=True, answer="n\n")
    )
    r_declined = CliRunner().invoke(
        cli_module.app,
        ["verification-approvals", "approve", pending.id, "--yes"],
    )
    assert r_declined.exit_code != 0
    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value
    assert (
        db.query(AuditLog)
        .filter(
            AuditLog.resource_id == pending.id,
            AuditLog.action == "verification_approval_granted",
        )
        .count()
        == 0
    )
    db.close()
    eng.dispose()


def test_approval_cli_actor_label_cannot_bypass_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario B: passing --actor alice --yes without TTY must still be denied."""
    from typer.testing import CliRunner

    import app.cli as cli_module

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('h1-b')"))
    monkeypatch.setattr(cli_module, "db", lambda: db)
    monkeypatch.setattr(va_module, "sys", _fake_tty_sys(stdin_tty=False, stdout_tty=False))

    result = CliRunner().invoke(
        cli_module.app,
        ["verification-approvals", "approve", pending.id, "--actor", "alice", "--yes"],
    )
    assert result.exit_code != 0
    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value
    assert (
        db.query(AuditLog)
        .filter(
            AuditLog.resource_id == pending.id,
            AuditLog.action == "verification_approval_granted",
        )
        .count()
        == 0
    )
    db.close()
    eng.dispose()


def test_grant_approval_rejects_missing_confirmation_capability(tmp_path: Path) -> None:
    """Scenario E: omitting or passing None confirmation must raise VerificationApprovalError."""
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    pending = _make_pending_approval(db, repo, _py_cmd("print('h1-e')"))
    svc = VerificationApprovalService(db)

    with pytest.raises(VerificationApprovalError):
        svc.grant_approval(pending.id, approved_by="cli", actor_type="human_cli")
    with pytest.raises(VerificationApprovalError):
        svc.grant_approval(
            pending.id, approved_by="cli", confirmation=None, actor_type="human_cli"
        )

    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value
    assert (
        db.query(AuditLog)
        .filter(
            AuditLog.resource_id == pending.id,
            AuditLog.action == "verification_approval_granted",
        )
        .count()
        == 0
    )
    db.close()
    eng.dispose()


def test_grant_approval_rejects_confirmation_for_different_approval(tmp_path: Path) -> None:
    """Scenario F: confirmation issued for approval A must not authorize approval B."""
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    approval_a = _make_pending_approval(db, repo, _py_cmd("print('a')", check_type="unit_tests"))
    approval_b = _make_pending_approval(db, repo, _py_cmd("print('b')", check_type="lint"))

    conf_a = _prompt_with_tty(approval_a, answer="y")
    assert conf_a is not None

    with pytest.raises(VerificationApprovalError):
        VerificationApprovalService(db).grant_approval(
            approval_b.id,
            approved_by="alice",
            confirmation=conf_a,
            actor_type="human_cli",
        )

    db.refresh(approval_a)
    db.refresh(approval_b)
    assert approval_a.status == VerificationApprovalStatus.PENDING.value
    assert approval_b.status == VerificationApprovalStatus.PENDING.value
    db.close()
    eng.dispose()


def test_grant_approval_rejects_forged_confirmation_capability(tmp_path: Path) -> None:
    """Forged, malformed, or serialized confirmation objects must fail closed."""
    import pickle

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    pending = _make_pending_approval(db, repo, _py_cmd("print('h1-forged')"))
    svc = VerificationApprovalService(db)

    forged = HumanApprovalConfirmation(
        approval_id=pending.id,
        _marker=object(),
    )
    for bad_conf in (forged, {"approval_id": pending.id}, pending.id, True):
        with pytest.raises(VerificationApprovalError) as exc_info:
            svc.grant_approval(
                pending.id,
                approved_by="alice",
                confirmation=bad_conf,  # type: ignore[arg-type]
                actor_type="human_cli",
            )
        assert exc_info.value.reason_code == REASON_INVALID_HUMAN_CONFIRMATION

    # Real capability must refuse pickling/serialization.
    real_conf = _prompt_with_tty(pending, answer="y")
    assert real_conf is not None
    with pytest.raises(TypeError):
        pickle.dumps(real_conf)

    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value
    assert (
        db.query(AuditLog)
        .filter(
            AuditLog.resource_id == pending.id,
            AuditLog.action == "verification_approval_granted",
        )
        .count()
        == 0
    )
    db.close()
    eng.dispose()


def test_confirmation_capability_cannot_be_reused(tmp_path: Path) -> None:
    """A confirmation capability is strictly one-time-use."""
    from app.workspaces.verification_approval import _consume_human_confirmation_atomic

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    pending = _make_pending_approval(db, repo, _py_cmd("print('h1-reuse')"))
    svc = VerificationApprovalService(db)

    conf = _prompt_with_tty(pending, answer="y")
    assert conf is not None
    granted = svc.grant_approval(
        pending.id, approved_by="alice", confirmation=conf, actor_type="human_cli"
    )
    assert granted.status == VerificationApprovalStatus.APPROVED.value

    # Re-consuming or attempting to reuse the consumed capability must fail.
    with pytest.raises(VerificationApprovalError) as exc_info:
        _consume_human_confirmation_atomic(conf, pending.id)
    assert exc_info.value.reason_code == REASON_HUMAN_CONFIRMATION_ALREADY_CONSUMED
    pending.status = VerificationApprovalStatus.PENDING.value
    db.commit()
    with pytest.raises(VerificationApprovalError) as exc_info2:
        svc.grant_approval(
            pending.id, approved_by="alice", confirmation=conf, actor_type="human_cli"
        )
    assert exc_info2.value.reason_code == REASON_HUMAN_CONFIRMATION_ALREADY_CONSUMED
    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value
    db.close()
    eng.dispose()


def test_verification_runner_does_not_grant_without_interactive_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario G: VerificationRunner must never implicitly grant or execute."""

    from app.workspaces import verification_approval as va_module

    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    sentinel = repo / "should_not_exist"
    cmd = _py_cmd(f"from pathlib import Path; Path({str(sentinel)!r}).write_text('ran')")
    pending = _make_pending_approval(db, repo, cmd)

    # interactive_tty=False with supplied actor string -> no grant, no spawn.
    res_non_interactive = VerificationRunner(db).run_for_proposal(
        prop,
        working_dir=repo,
        commands=[cmd],
        interactive_tty=False,
        human_actor="alice",
    )
    assert res_non_interactive["all_passed"] is False
    assert res_non_interactive["checks"][0]["status"] == "SKIPPED"
    assert res_non_interactive["checks"][0]["executed"] is False
    assert not sentinel.exists()
    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value

    # interactive_tty=True when stdin/stdout are non-TTY -> prompt returns None, no grant.
    monkeypatch.setattr(va_module, "sys", _fake_tty_sys(stdin_tty=False, stdout_tty=False))
    res_non_tty = VerificationRunner(db).run_for_proposal(
        prop,
        working_dir=repo,
        commands=[cmd],
        interactive_tty=True,
        human_actor="alice",
    )
    assert res_non_tty["all_passed"] is False
    assert res_non_tty["checks"][0]["status"] == "SKIPPED"
    assert res_non_tty["checks"][0]["executed"] is False
    assert not sentinel.exists()
    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value
    db.close()
    eng.dispose()


# ---------------------------------------------------------------------------
# Stage 0.2R1-H2: Atomic weakref capability registry & shared TTY boundary
# ---------------------------------------------------------------------------


def test_confirmation_capability_is_registered_only_when_issued(tmp_path: Path) -> None:
    """Directly constructed capabilities are rejected even with the module sentinel."""
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    pending = _make_pending_approval(db, repo, _py_cmd("print('h2-reg')"))
    unregistered = HumanApprovalConfirmation(
        approval_id=pending.id,
        _marker=va_module._CONFIRMATION_SENTINEL,
    )
    with pytest.raises(VerificationApprovalError) as exc1:
        va_module._consume_human_confirmation_atomic(unregistered, pending.id)
    assert exc1.value.reason_code == REASON_INVALID_HUMAN_CONFIRMATION

    with pytest.raises(VerificationApprovalError) as exc2:
        VerificationApprovalService(db).grant_approval(
            pending.id,
            approved_by="alice",
            confirmation=unregistered,
            actor_type="human_cli",
        )
    assert exc2.value.reason_code == REASON_INVALID_HUMAN_CONFIRMATION
    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value
    db.close()
    eng.dispose()


def test_confirmation_capability_cannot_be_forged_or_copied(tmp_path: Path) -> None:
    """Capabilities refuse copy/deepcopy and reject matching-field clones."""
    import copy

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    pending = _make_pending_approval(db, repo, _py_cmd("print('h2-copy')"))
    real = _prompt_with_tty(pending, answer="y")
    assert real is not None

    with pytest.raises(TypeError):
        copy.copy(real)
    with pytest.raises(TypeError):
        copy.deepcopy(real)

    clone = HumanApprovalConfirmation(
        approval_id=real.approval_id,
        _marker=real._marker,
    )
    assert clone != real  # Identity-based equality (eq=False).
    with pytest.raises(VerificationApprovalError) as exc_info:
        VerificationApprovalService(db).grant_approval(
            pending.id, approved_by="alice", confirmation=clone, actor_type="human_cli"
        )
    assert exc_info.value.reason_code == REASON_INVALID_HUMAN_CONFIRMATION
    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value
    db.close()
    eng.dispose()


def test_confirmation_capability_is_single_use_sequentially(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    pending = _make_pending_approval(db, repo, _py_cmd("print('h2-seq')"))
    svc = VerificationApprovalService(db)
    conf = _prompt_with_tty(pending, answer="y")
    assert conf is not None

    granted = svc.grant_approval(
        pending.id, approved_by="alice", confirmation=conf, actor_type="human_cli"
    )
    assert granted.status == VerificationApprovalStatus.APPROVED.value

    pending.status = VerificationApprovalStatus.PENDING.value
    db.commit()
    with pytest.raises(VerificationApprovalError) as exc_info:
        svc.grant_approval(
            pending.id, approved_by="alice", confirmation=conf, actor_type="human_cli"
        )
    assert exc_info.value.reason_code == REASON_HUMAN_CONFIRMATION_ALREADY_CONSUMED
    db.close()
    eng.dispose()


def test_confirmation_capability_consumption_is_atomic_under_concurrency(tmp_path: Path) -> None:
    import concurrent.futures
    import threading

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    pending = _make_pending_approval(db, repo, _py_cmd("print('h2-race')"))
    conf = _prompt_with_tty(pending, answer="y")
    assert conf is not None

    workers = 8
    barrier = threading.Barrier(workers)

    def _attempt() -> str:
        barrier.wait(timeout=5.0)
        try:
            va_module._consume_human_confirmation_atomic(conf, pending.id)
            return "CONSUMED"
        except VerificationApprovalError as exc:
            return exc.reason_code or "ERROR"

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = list(pool.map(lambda _i: _attempt(), range(workers)))

    assert outcomes.count("CONSUMED") == 1
    assert outcomes.count(REASON_HUMAN_CONFIRMATION_ALREADY_CONSUMED) == workers - 1
    db.close()
    eng.dispose()


def test_confirmation_registry_releases_collected_capabilities() -> None:
    import gc

    gc.collect()
    with va_module._CONFIRMATION_REGISTRY_LOCK:
        baseline = len(va_module._ISSUED_CONFIRMATIONS)

    def _issue_batch() -> None:
        for idx in range(50):
            _unused = va_module._issue_human_confirmation(f"unused-{idx}")
            consumed = va_module._issue_human_confirmation(f"consumed-{idx}")
            va_module._consume_human_confirmation_atomic(consumed, f"consumed-{idx}")
        del _unused, consumed

    _issue_batch()
    gc.collect()
    gc.collect()
    with va_module._CONFIRMATION_REGISTRY_LOCK:
        after = len(va_module._ISSUED_CONFIRMATIONS)
    assert after <= baseline


def test_confirmation_capability_is_bound_to_approval_id(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    app_a = _make_pending_approval(db, repo, _py_cmd("print('bind-a')", check_type="unit_tests"))
    app_b = _make_pending_approval(db, repo, _py_cmd("print('bind-b')", check_type="lint"))
    conf_a = _prompt_with_tty(app_a, answer="y")
    assert conf_a is not None

    with pytest.raises(VerificationApprovalError) as exc_info:
        VerificationApprovalService(db).grant_approval(
            app_b.id, approved_by="alice", confirmation=conf_a, actor_type="human_cli"
        )
    assert exc_info.value.reason_code == REASON_INVALID_HUMAN_CONFIRMATION
    db.refresh(app_a)
    db.refresh(app_b)
    assert app_a.status == VerificationApprovalStatus.PENDING.value
    assert app_b.status == VerificationApprovalStatus.PENDING.value
    db.close()
    eng.dispose()


def test_confirmation_capability_cannot_grant_expired_or_revoked_approval(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    svc = VerificationApprovalService(db)

    expired_app = _make_pending_approval(db, repo, _py_cmd("print('exp')", check_type="unit_tests"))
    expired_app.expires_at = datetime.now(UTC) - timedelta(seconds=5)
    db.commit()
    conf_exp = _prompt_with_tty(expired_app, answer="y")
    assert conf_exp is not None
    with pytest.raises(VerificationApprovalError) as exc_exp:
        svc.grant_approval(
            expired_app.id, approved_by="alice", confirmation=conf_exp, actor_type="human_cli"
        )
    assert exc_exp.value.reason_code == REASON_APPROVAL_EXPIRED
    db.refresh(expired_app)
    assert expired_app.status == VerificationApprovalStatus.EXPIRED.value

    revoked_app = _make_pending_approval(db, repo, _py_cmd("print('rev')", check_type="lint"))
    svc.revoke_approval(revoked_app.id, revoked_by="alice", reason="no longer needed")
    conf_rev = _prompt_with_tty(revoked_app, answer="y")
    assert conf_rev is not None
    with pytest.raises(VerificationApprovalError):
        svc.grant_approval(
            revoked_app.id, approved_by="alice", confirmation=conf_rev, actor_type="human_cli"
        )
    db.refresh(revoked_app)
    assert revoked_app.status == VerificationApprovalStatus.REVOKED.value
    db.close()
    eng.dispose()


def test_failed_grant_does_not_restore_consumed_capability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('h2-fail-commit')"))
    svc = VerificationApprovalService(db)
    conf = _prompt_with_tty(pending, answer="y")
    assert conf is not None

    orig_commit = db.commit

    def _boom() -> None:
        raise RuntimeError("simulated db failure")

    monkeypatch.setattr(db, "commit", _boom)
    with pytest.raises(RuntimeError, match="simulated db failure"):
        svc.grant_approval(
            pending.id, approved_by="alice", confirmation=conf, actor_type="human_cli"
        )

    db.rollback()
    monkeypatch.setattr(db, "commit", orig_commit)
    with pytest.raises(VerificationApprovalError) as exc_info:
        svc.grant_approval(
            pending.id, approved_by="alice", confirmation=conf, actor_type="human_cli"
        )
    assert exc_info.value.reason_code == REASON_HUMAN_CONFIRMATION_ALREADY_CONSUMED
    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value
    db.close()
    eng.dispose()


def test_only_one_concurrent_grant_and_audit_event_succeeds(tmp_path: Path) -> None:
    import concurrent.futures
    import threading

    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "concurrent_h2.db"
    eng = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    Base.metadata.create_all(eng)
    session_factory = sessionmaker(bind=eng)
    setup_db = session_factory()
    pending = _make_pending_approval(setup_db, repo, _py_cmd("print('h2-conc-grant')"))
    approval_id = pending.id
    conf = _prompt_with_tty(pending, answer="y")
    assert conf is not None
    setup_db.close()

    workers = 6
    barrier = threading.Barrier(workers)

    def _grant_worker() -> str:
        thread_db = session_factory()
        try:
            barrier.wait(timeout=5.0)
            VerificationApprovalService(thread_db).grant_approval(
                approval_id,
                approved_by="alice",
                confirmation=conf,
                actor_type="human_cli",
            )
            return "GRANTED"
        except VerificationApprovalError as exc:
            return exc.reason_code or "REJECTED"
        finally:
            thread_db.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda _i: _grant_worker(), range(workers)))

    assert results.count("GRANTED") == 1
    assert sum(1 for r in results if r != "GRANTED") == workers - 1

    verify_db = session_factory()
    record = verify_db.get(VerificationCommandApproval, approval_id)
    assert record is not None
    assert record.status == VerificationApprovalStatus.APPROVED.value
    audit_count = (
        verify_db.query(AuditLog)
        .filter(
            AuditLog.resource_id == approval_id,
            AuditLog.action == "verification_approval_granted",
        )
        .count()
    )
    assert audit_count == 1
    verify_db.close()
    eng.dispose()


def test_prompt_refuses_when_stdin_is_not_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('p1')"))
    in_stream = _FakeTerminalStream(is_tty=False, answer="y\n")
    out_stream = _FakeTerminalStream(is_tty=True)
    monkeypatch.setattr(
        va_module, "sys", _fake_tty_sys(stdin_stream=in_stream, stdout_stream=out_stream)
    )
    assert prompt_verification_approval(pending) is None
    assert in_stream.reads == 0
    assert out_stream.writes == []
    db.close()
    eng.dispose()


def test_prompt_refuses_when_stdout_is_not_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('p2')"))
    in_stream = _FakeTerminalStream(is_tty=True, answer="y\n")
    out_stream = _FakeTerminalStream(is_tty=False)
    monkeypatch.setattr(
        va_module, "sys", _fake_tty_sys(stdin_stream=in_stream, stdout_stream=out_stream)
    )
    assert prompt_verification_approval(pending) is None
    assert in_stream.reads == 0
    assert out_stream.writes == []
    db.close()
    eng.dispose()


def test_prompt_requires_both_stdin_and_stdout_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('p3')"))
    for stdin_ok, stdout_ok in ((False, False), (False, True), (True, False)):
        monkeypatch.setattr(
            va_module,
            "sys",
            _fake_tty_sys(stdin_tty=stdin_ok, stdout_tty=stdout_ok, answer="y\n"),
        )
        assert prompt_verification_approval(pending) is None
    monkeypatch.setattr(
        va_module, "sys", _fake_tty_sys(stdin_tty=True, stdout_tty=True, answer="y\n")
    )
    conf = prompt_verification_approval(pending)
    assert isinstance(conf, HumanApprovalConfirmation)
    db.close()
    eng.dispose()


def test_prompt_fails_closed_when_tty_check_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('p4')"))

    def _boom() -> bool:
        raise OSError("isatty failed")

    bad_streams = (
        SimpleNamespace(
            stdin=SimpleNamespace(isatty=_boom, readline=lambda: "y\n"),
            stdout=SimpleNamespace(isatty=lambda: True, write=len, flush=lambda: None),
        ),
        SimpleNamespace(
            stdin=SimpleNamespace(isatty=lambda: True, readline=lambda: "y\n"),
            stdout=SimpleNamespace(isatty=_boom, write=len, flush=lambda: None),
        ),
        SimpleNamespace(
            stdin=object(),
            stdout=SimpleNamespace(isatty=lambda: True, write=len, flush=lambda: None),
        ),
        SimpleNamespace(
            stdin=SimpleNamespace(isatty=lambda: True, readline=lambda: "y\n"),
            stdout=object(),
        ),
    )
    for fake in bad_streams:
        monkeypatch.setattr(va_module, "sys", fake)
        assert prompt_verification_approval(pending) is None
    db.close()
    eng.dispose()


def test_prompt_does_not_issue_capability_without_both_ttys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('p5')"))
    with va_module._CONFIRMATION_REGISTRY_LOCK:
        before = len(va_module._ISSUED_CONFIRMATIONS)
    for stdin_ok, stdout_ok in ((False, False), (False, True), (True, False)):
        monkeypatch.setattr(
            va_module,
            "sys",
            _fake_tty_sys(stdin_tty=stdin_ok, stdout_tty=stdout_ok, answer="y\n"),
        )
        assert prompt_verification_approval(pending) is None
    with va_module._CONFIRMATION_REGISTRY_LOCK:
        after = len(va_module._ISSUED_CONFIRMATIONS)
    assert after == before
    db.close()
    eng.dispose()


def test_prompt_issues_capability_only_after_affirmative_response_on_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('p6')"))
    for rejected in ("", "\n", "n\n", "no\n", "maybe\n", "yep\n"):
        monkeypatch.setattr(
            va_module,
            "sys",
            _fake_tty_sys(stdin_tty=True, stdout_tty=True, answer=rejected),
        )
        assert prompt_verification_approval(pending) is None
    for accepted in ("y\n", "yes\n", "Y\n", "YES\n"):
        monkeypatch.setattr(
            va_module,
            "sys",
            _fake_tty_sys(stdin_tty=True, stdout_tty=True, answer=accepted),
        )
        conf = prompt_verification_approval(pending)
        assert isinstance(conf, HumanApprovalConfirmation)
        assert conf.approval_id == pending.id
    db.close()
    eng.dispose()


def test_verification_runner_does_not_prompt_when_stdout_is_not_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    sentinel = repo / "stdout_non_tty_sentinel"
    cmd = _py_cmd(f"from pathlib import Path; Path({str(sentinel)!r}).write_text('ran')")
    pending = _make_pending_approval(db, repo, cmd)

    monkeypatch.setattr(va_module, "sys", _fake_tty_sys(stdin_tty=True, stdout_tty=False))
    res = VerificationRunner(db).run_for_proposal(
        prop,
        working_dir=repo,
        commands=[cmd],
        interactive_tty=True,
        human_actor="alice",
    )
    assert res["all_passed"] is False
    assert res["checks"][0]["status"] == "SKIPPED"
    assert not sentinel.exists()
    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value
    db.close()
    eng.dispose()


def test_verification_runner_interactive_tty_flag_cannot_override_real_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, prop = _make_ctx(tmp_path)
    sentinel = repo / "flag_override_sentinel"
    cmd = _py_cmd(f"from pathlib import Path; Path({str(sentinel)!r}).write_text('ran')")
    pending = _make_pending_approval(db, repo, cmd)

    monkeypatch.setattr(va_module, "sys", _fake_tty_sys(stdin_tty=False, stdout_tty=False))
    res = VerificationRunner(db).run_for_proposal(
        prop,
        working_dir=repo,
        commands=[cmd],
        interactive_tty=True,
        human_actor="alice",
    )
    assert res["all_passed"] is False
    assert res["checks"][0]["status"] == "SKIPPED"
    assert not sentinel.exists()
    db.refresh(pending)
    assert pending.status == VerificationApprovalStatus.PENDING.value
    db.close()
    eng.dispose()


def test_cli_approval_requires_both_ttys_even_with_yes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    import app.cli as cli_module

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('cli-both-ttys')"))
    monkeypatch.setattr(cli_module, "db", lambda: db)

    for stdin_ok, stdout_ok in ((True, False), (False, True), (False, False)):
        monkeypatch.setattr(
            va_module, "sys", _fake_tty_sys(stdin_tty=stdin_ok, stdout_tty=stdout_ok)
        )
        res = CliRunner().invoke(
            cli_module.app,
            ["verification-approvals", "approve", pending.id, "--yes", "--actor", "alice"],
        )
        assert res.exit_code != 0
        assert REASON_INTERACTIVE_TERMINAL_REQUIRED in res.output
        db.refresh(pending)
        assert pending.status == VerificationApprovalStatus.PENDING.value
    db.close()
    eng.dispose()


def test_cli_non_interactive_approval_leaves_database_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    import app.cli as cli_module

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('cli-db-unchanged')"))
    before_status = pending.status
    before_approved_by = pending.approved_by
    before_approved_at = pending.approved_at
    before_audit_count = db.query(AuditLog).count()

    monkeypatch.setattr(cli_module, "db", lambda: db)
    monkeypatch.setattr(va_module, "sys", _fake_tty_sys(stdin_tty=False, stdout_tty=False))
    res = CliRunner().invoke(
        cli_module.app,
        ["verification-approvals", "approve", pending.id, "--yes"],
    )
    assert res.exit_code != 0
    db.refresh(pending)
    assert pending.status == before_status
    assert pending.approved_by == before_approved_by
    assert pending.approved_at == before_approved_at
    assert db.query(AuditLog).count() == before_audit_count
    db.close()
    eng.dispose()


# ---------------------------------------------------------------------------
# Stage 0.2R1-H2-R2 — R2-01: Checked terminal stream interaction integrity
# ---------------------------------------------------------------------------


def test_prompt_signature_has_no_caller_controlled_input_or_output() -> None:
    import inspect

    from app.workspaces.verification_approval import display_native_privilege_warning

    prompt_params = list(inspect.signature(prompt_verification_approval).parameters)
    warn_params = list(inspect.signature(display_native_privilege_warning).parameters)
    assert prompt_params == ["approval"]
    assert warn_params == []


def test_prompt_reads_affirmative_confirmation_from_checked_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('r2-01-stdin')"))
    in_stream = _FakeTerminalStream(is_tty=True, answer="yes\n")
    out_stream = _FakeTerminalStream(is_tty=True)
    monkeypatch.setattr(
        va_module, "sys", _fake_tty_sys(stdin_stream=in_stream, stdout_stream=out_stream)
    )
    conf = prompt_verification_approval(pending)
    assert isinstance(conf, HumanApprovalConfirmation)
    assert conf.approval_id == pending.id
    assert in_stream.reads == 1
    db.close()
    eng.dispose()


def test_prompt_writes_warning_to_checked_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('r2-01-stdout')"))
    in_stream = _FakeTerminalStream(is_tty=True, answer="y\n")
    out_stream = _FakeTerminalStream(is_tty=True)
    monkeypatch.setattr(
        va_module, "sys", _fake_tty_sys(stdin_stream=in_stream, stdout_stream=out_stream)
    )
    conf = prompt_verification_approval(pending)
    assert conf is not None
    rendered = "".join(out_stream.writes)
    assert NATIVE_PRIVILEGE_WARNING in rendered
    assert pending.id in rendered
    assert pending.argv_redacted_preview in rendered
    assert "[y/N]:" in rendered
    db.close()
    eng.dispose()


def test_prompt_flushes_warning_before_reading_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('r2-01-flush')"))
    events: list[str] = []

    def _on_write(text: str) -> None:
        if NATIVE_PRIVILEGE_WARNING in text:
            events.append("write_warning")
        elif "[y/N]:" in text:
            events.append("write_prompt")

    in_stream = _FakeTerminalStream(
        is_tty=True, on_readline=lambda: (events.append("readline") or "y\n")
    )
    out_stream = _FakeTerminalStream(
        is_tty=True,
        on_write=_on_write,
        on_flush=lambda: events.append("flush"),
    )
    monkeypatch.setattr(
        va_module, "sys", _fake_tty_sys(stdin_stream=in_stream, stdout_stream=out_stream)
    )
    conf = prompt_verification_approval(pending)
    assert conf is not None
    assert events.index("write_warning") < events.index("flush")
    assert events.index("write_prompt") < events.index("readline")
    assert max(i for i, e in enumerate(events) if e == "flush") < events.index("readline")
    db.close()
    eng.dispose()


def test_prompt_does_not_issue_capability_when_output_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('r2-01-outfail')"))
    with va_module._CONFIRMATION_REGISTRY_LOCK:
        before = len(va_module._ISSUED_CONFIRMATIONS)

    def _write_boom(_text: str) -> None:
        raise OSError("stdout write failed")

    def _flush_boom() -> None:
        raise OSError("stdout flush failed")

    for bad_out in (
        _FakeTerminalStream(is_tty=True, on_write=_write_boom),
        _FakeTerminalStream(is_tty=True, on_flush=_flush_boom),
    ):
        in_stream = _FakeTerminalStream(is_tty=True, answer="y\n")
        monkeypatch.setattr(
            va_module, "sys", _fake_tty_sys(stdin_stream=in_stream, stdout_stream=bad_out)
        )
        assert prompt_verification_approval(pending) is None
        assert in_stream.reads == 0

    with va_module._CONFIRMATION_REGISTRY_LOCK:
        after = len(va_module._ISSUED_CONFIRMATIONS)
    assert after == before
    db.close()
    eng.dispose()


def test_prompt_does_not_issue_capability_when_input_read_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('r2-01-infail')"))
    with va_module._CONFIRMATION_REGISTRY_LOCK:
        before = len(va_module._ISSUED_CONFIRMATIONS)

    def _raise(exc: BaseException):
        def _fn() -> str:
            raise exc

        return _fn

    for failing_in in (
        _FakeTerminalStream(is_tty=True, answer=""),
        _FakeTerminalStream(is_tty=True, on_readline=_raise(EOFError("eof"))),
        _FakeTerminalStream(is_tty=True, on_readline=_raise(KeyboardInterrupt("ctrl-c"))),
        _FakeTerminalStream(is_tty=True, on_readline=_raise(OSError("io error"))),
    ):
        out_stream = _FakeTerminalStream(is_tty=True)
        monkeypatch.setattr(
            va_module, "sys", _fake_tty_sys(stdin_stream=failing_in, stdout_stream=out_stream)
        )
        assert prompt_verification_approval(pending) is None

    with va_module._CONFIRMATION_REGISTRY_LOCK:
        after = len(va_module._ISSUED_CONFIRMATIONS)
    assert after == before
    db.close()
    eng.dispose()


def test_cli_uses_checked_stdout_for_approval_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    import app.cli as cli_module

    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('r2-01-cli-stdout')"))
    out_stream = _FakeTerminalStream(is_tty=True)
    in_stream = _FakeTerminalStream(is_tty=True, answer="y\n")
    console_lines: list[str] = []

    monkeypatch.setattr(cli_module, "db", lambda: db)
    monkeypatch.setattr(
        cli_module.console,
        "print",
        lambda *args, **_kw: console_lines.append(" ".join(str(a) for a in args)),
    )
    monkeypatch.setattr(
        va_module, "sys", _fake_tty_sys(stdin_stream=in_stream, stdout_stream=out_stream)
    )
    res = CliRunner().invoke(
        cli_module.app,
        ["verification-approvals", "approve", pending.id, "--yes", "--actor", "alice"],
    )
    assert res.exit_code == 0, res.output
    assert NATIVE_PRIVILEGE_WARNING in "".join(out_stream.writes)
    assert not any(NATIVE_PRIVILEGE_WARNING in line for line in console_lines)
    db.close()
    eng.dispose()


def test_programmatic_prompt_call_cannot_supply_automatic_yes(tmp_path: Path) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    pending = _make_pending_approval(db, repo, _py_cmd("print('r2-01-no-inject')"))
    with pytest.raises(TypeError):
        prompt_verification_approval(pending, input_fn=lambda _p: "yes")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        prompt_verification_approval(pending, output_fn=lambda _s: None)  # type: ignore[call-arg]
    db.close()
    eng.dispose()


def test_non_tty_streams_never_issue_capability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('r2-01-nontty')"))
    with va_module._CONFIRMATION_REGISTRY_LOCK:
        before = len(va_module._ISSUED_CONFIRMATIONS)
    for stdin_ok, stdout_ok in ((False, False), (False, True), (True, False)):
        in_s = _FakeTerminalStream(is_tty=stdin_ok, answer="y\n")
        out_s = _FakeTerminalStream(is_tty=stdout_ok)
        monkeypatch.setattr(va_module, "sys", _fake_tty_sys(stdin_stream=in_s, stdout_stream=out_s))
        assert prompt_verification_approval(pending) is None
        assert in_s.reads == 0
        assert out_s.writes == []
    with va_module._CONFIRMATION_REGISTRY_LOCK:
        after = len(va_module._ISSUED_CONFIRMATIONS)
    assert after == before
    db.close()
    eng.dispose()


def test_declined_or_invalid_terminal_response_never_issues_capability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, db, _proj, _task, _prop = _make_ctx(tmp_path)
    monkeypatch.chdir(repo)  # Records of other projects cannot be reached.
    pending = _make_pending_approval(db, repo, _py_cmd("print('r2-01-decline')"))
    with va_module._CONFIRMATION_REGISTRY_LOCK:
        before = len(va_module._ISSUED_CONFIRMATIONS)
    for raw_answer in ("", "\n", "n\n", "no\n", "invalid\n", "ye\n"):
        monkeypatch.setattr(
            va_module,
            "sys",
            _fake_tty_sys(stdin_tty=True, stdout_tty=True, answer=raw_answer),
        )
        assert prompt_verification_approval(pending) is None
    with va_module._CONFIRMATION_REGISTRY_LOCK:
        after = len(va_module._ISSUED_CONFIRMATIONS)
    assert after == before
    db.close()
    eng.dispose()


# ---------------------------------------------------------------------------
# Stage 0.2R1-H2-R2 — R2-02: Transactional conditional approval transitions
# ---------------------------------------------------------------------------


def _make_file_db(tmp_path: Path, name: str):
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / name
    eng = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    Base.metadata.create_all(eng)
    session_factory = sessionmaker(bind=eng, expire_on_commit=False)
    return repo, eng, session_factory


def test_stale_grant_cannot_overwrite_concurrent_revoke(tmp_path: Path) -> None:
    repo, eng, session_factory = _make_file_db(tmp_path, "stale_revoke.db")
    s1 = session_factory()
    s2 = session_factory()

    pending = _make_pending_approval(s1, repo, _py_cmd("print('r2-02-rev')"))
    approval_id = pending.id
    conf = _prompt_with_tty(pending, answer="y")
    assert conf is not None
    # Keep stale PENDING object in s1 identity map while releasing SQLite read lock.
    s1.commit()

    # Separate session revokes and commits.
    VerificationApprovalService(s2).revoke_approval(
        approval_id, revoked_by="bob", reason="cancelled"
    )
    s2.close()

    # Force s1 to encounter stale ORM state right before conditional UPDATE executes.
    svc1 = VerificationApprovalService(s1)
    orig_get = s1.get
    stale_obj = pending
    first_call = True

    def _stale_get(model, ident, *args, **kwargs):
        nonlocal first_call
        if first_call and model is VerificationCommandApproval and ident == approval_id:
            first_call = False
            return stale_obj
        return orig_get(model, ident, *args, **kwargs)

    s1.get = _stale_get  # type: ignore[method-assign]
    with pytest.raises(VerificationApprovalError) as exc_info:
        svc1.grant_approval(
            approval_id, approved_by="alice", confirmation=conf, actor_type="human_cli"
        )
    s1.get = orig_get  # type: ignore[method-assign]
    assert exc_info.value.reason_code == REASON_APPROVAL_REVOKED

    verify_db = session_factory()
    final = verify_db.get(VerificationCommandApproval, approval_id)
    assert final is not None
    assert final.status == VerificationApprovalStatus.REVOKED.value
    assert (
        verify_db.query(AuditLog)
        .filter(
            AuditLog.resource_id == approval_id,
            AuditLog.action == "verification_approval_granted",
        )
        .count()
        == 0
    )
    s1.close()
    verify_db.close()
    eng.dispose()


def test_stale_grant_cannot_overwrite_concurrent_deny(tmp_path: Path) -> None:
    repo, eng, session_factory = _make_file_db(tmp_path, "stale_deny.db")
    s1 = session_factory()
    s2 = session_factory()

    pending = _make_pending_approval(s1, repo, _py_cmd("print('r2-02-deny')"))
    approval_id = pending.id
    conf = _prompt_with_tty(pending, answer="y")
    assert conf is not None
    s1.commit()

    VerificationApprovalService(s2).deny_approval(approval_id, denied_by="bob", reason="nope")
    s2.close()

    svc1 = VerificationApprovalService(s1)
    orig_get = s1.get
    stale_obj = pending
    first_call = True

    def _stale_get(model, ident, *args, **kwargs):
        nonlocal first_call
        if first_call and model is VerificationCommandApproval and ident == approval_id:
            first_call = False
            return stale_obj
        return orig_get(model, ident, *args, **kwargs)

    s1.get = _stale_get  # type: ignore[method-assign]
    with pytest.raises(VerificationApprovalError) as exc_info:
        svc1.grant_approval(
            approval_id, approved_by="alice", confirmation=conf, actor_type="human_cli"
        )
    s1.get = orig_get  # type: ignore[method-assign]
    assert exc_info.value.reason_code == REASON_APPROVAL_DENIED

    verify_db = session_factory()
    final = verify_db.get(VerificationCommandApproval, approval_id)
    assert final is not None
    assert final.status == VerificationApprovalStatus.DENIED.value
    assert (
        verify_db.query(AuditLog)
        .filter(
            AuditLog.resource_id == approval_id,
            AuditLog.action == "verification_approval_granted",
        )
        .count()
        == 0
    )
    s1.close()
    verify_db.close()
    eng.dispose()


def test_concurrent_grant_and_revoke_preserves_valid_terminal_order(tmp_path: Path) -> None:
    import threading

    # Interleaving A: revoke commits before grant's conditional UPDATE.
    repo_a, eng_a, sf_a = _make_file_db(tmp_path / "a", "order_a.db")
    setup_a = sf_a()
    pend_a = _make_pending_approval(setup_a, repo_a, _py_cmd("print('ord-a')"))
    id_a = pend_a.id
    conf_a = _prompt_with_tty(pend_a, answer="y")
    assert conf_a is not None
    setup_a.close()

    grant_loaded_a = threading.Event()
    revoke_done_a = threading.Event()
    outcomes_a: dict[str, str] = {}

    def _grant_a() -> None:
        db_g = sf_a()
        try:
            stale = db_g.get(VerificationCommandApproval, id_a)
            db_g.commit()
            grant_loaded_a.set()
            assert revoke_done_a.wait(timeout=5.0)
            orig_get = db_g.get
            first = True

            def _stale_get(model, ident, *args, **kwargs):
                nonlocal first
                if first and model is VerificationCommandApproval and ident == id_a:
                    first = False
                    return stale
                return orig_get(model, ident, *args, **kwargs)

            db_g.get = _stale_get  # type: ignore[method-assign]
            try:
                VerificationApprovalService(db_g).grant_approval(
                    id_a, approved_by="alice", confirmation=conf_a, actor_type="human_cli"
                )
                outcomes_a["grant"] = "GRANTED"
            except VerificationApprovalError as exc:
                outcomes_a["grant"] = exc.reason_code or "REJECTED"
            finally:
                db_g.get = orig_get  # type: ignore[method-assign]
        finally:
            db_g.close()

    def _revoke_a() -> None:
        db_r = sf_a()
        try:
            assert grant_loaded_a.wait(timeout=5.0)
            VerificationApprovalService(db_r).revoke_approval(id_a, revoked_by="bob")
            outcomes_a["revoke"] = "REVOKED"
            revoke_done_a.set()
        finally:
            db_r.close()

    t1 = threading.Thread(target=_grant_a)
    t2 = threading.Thread(target=_revoke_a)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert outcomes_a == {"revoke": "REVOKED", "grant": REASON_APPROVAL_REVOKED}
    ver_a = sf_a()
    assert ver_a.get(VerificationCommandApproval, id_a).status == "REVOKED"
    assert (
        ver_a.query(AuditLog)
        .filter(AuditLog.resource_id == id_a, AuditLog.action == "verification_approval_granted")
        .count()
        == 0
    )
    ver_a.close()
    eng_a.dispose()

    # Interleaving B: grant commits before revoke runs -> revoke must still win.
    repo_b, eng_b, sf_b = _make_file_db(tmp_path / "b", "order_b.db")
    setup_b = sf_b()
    pend_b = _make_pending_approval(setup_b, repo_b, _py_cmd("print('ord-b')"))
    id_b = pend_b.id
    conf_b = _prompt_with_tty(pend_b, answer="y")
    assert conf_b is not None
    setup_b.close()

    grant_done_b = threading.Event()
    outcomes_b: dict[str, str] = {}

    def _grant_b() -> None:
        db_g = sf_b()
        try:
            VerificationApprovalService(db_g).grant_approval(
                id_b, approved_by="alice", confirmation=conf_b, actor_type="human_cli"
            )
            outcomes_b["grant"] = "GRANTED"
            grant_done_b.set()
        finally:
            db_g.close()

    def _revoke_b() -> None:
        db_r = sf_b()
        try:
            assert grant_done_b.wait(timeout=5.0)
            VerificationApprovalService(db_r).revoke_approval(id_b, revoked_by="bob")
            outcomes_b["revoke"] = "REVOKED"
        finally:
            db_r.close()

    t3 = threading.Thread(target=_grant_b)
    t4 = threading.Thread(target=_revoke_b)
    t3.start()
    t4.start()
    t3.join(timeout=5.0)
    t4.join(timeout=5.0)
    assert outcomes_b == {"grant": "GRANTED", "revoke": "REVOKED"}
    ver_b = sf_b()
    assert ver_b.get(VerificationCommandApproval, id_b).status == "REVOKED"
    assert (
        ver_b.query(AuditLog)
        .filter(AuditLog.resource_id == id_b, AuditLog.action == "verification_approval_granted")
        .count()
        == 1
    )
    assert (
        ver_b.query(AuditLog)
        .filter(AuditLog.resource_id == id_b, AuditLog.action == "verification_approval_revoked")
        .count()
        == 1
    )
    ver_b.close()
    eng_b.dispose()


def test_expiry_transition_cannot_be_overwritten_by_stale_grant(tmp_path: Path) -> None:
    repo, eng, session_factory = _make_file_db(tmp_path, "stale_expire.db")
    s1 = session_factory()
    s2 = session_factory()

    now_before = datetime.now(UTC)
    pending = _make_pending_approval(s1, repo, _py_cmd("print('r2-02-exp')"))
    approval_id = pending.id
    conf = _prompt_with_tty(pending, answer="y")
    assert conf is not None
    s1.commit()

    # Separate session expires the record at a future time.
    expired_count = VerificationApprovalService(s2).expire_stale(
        now=now_before + timedelta(seconds=3600)
    )
    assert expired_count == 1
    s2.close()

    # Stale grant runs with earlier `now` and stale ORM object -> conditional UPDATE affects 0.
    svc1 = VerificationApprovalService(s1)
    orig_get = s1.get
    stale_obj = pending
    first_call = True

    def _stale_get(model, ident, *args, **kwargs):
        nonlocal first_call
        if first_call and model is VerificationCommandApproval and ident == approval_id:
            first_call = False
            return stale_obj
        return orig_get(model, ident, *args, **kwargs)

    s1.get = _stale_get  # type: ignore[method-assign]
    with pytest.raises(VerificationApprovalError) as exc_info:
        svc1.grant_approval(
            approval_id,
            approved_by="alice",
            confirmation=conf,
            actor_type="human_cli",
            now=now_before,
        )
    s1.get = orig_get  # type: ignore[method-assign]
    assert exc_info.value.reason_code == REASON_APPROVAL_EXPIRED

    verify_db = session_factory()
    assert verify_db.get(VerificationCommandApproval, approval_id).status == "EXPIRED"
    assert (
        verify_db.query(AuditLog)
        .filter(
            AuditLog.resource_id == approval_id,
            AuditLog.action == "verification_approval_granted",
        )
        .count()
        == 0
    )
    s1.close()
    verify_db.close()
    eng.dispose()


def test_failed_conditional_grant_has_no_success_audit_event(tmp_path: Path) -> None:
    repo, eng, session_factory = _make_file_db(tmp_path, "no_audit_on_fail.db")
    s1 = session_factory()
    s2 = session_factory()

    pending = _make_pending_approval(s1, repo, _py_cmd("print('r2-02-audit')"))
    approval_id = pending.id
    conf = _prompt_with_tty(pending, answer="y")
    assert conf is not None
    s1.commit()

    VerificationApprovalService(s2).revoke_approval(approval_id, revoked_by="bob")
    s2.close()

    orig_get = s1.get
    stale_obj = pending
    first_call = True

    def _stale_get(model, ident, *args, **kwargs):
        nonlocal first_call
        if first_call and model is VerificationCommandApproval and ident == approval_id:
            first_call = False
            return stale_obj
        return orig_get(model, ident, *args, **kwargs)

    s1.get = _stale_get  # type: ignore[method-assign]
    with pytest.raises(VerificationApprovalError):
        VerificationApprovalService(s1).grant_approval(
            approval_id, approved_by="alice", confirmation=conf, actor_type="human_cli"
        )
    s1.get = orig_get  # type: ignore[method-assign]

    verify_db = session_factory()
    assert (
        verify_db.query(AuditLog)
        .filter(
            AuditLog.resource_id == approval_id,
            AuditLog.action == "verification_approval_granted",
        )
        .count()
        == 0
    )
    s1.close()
    verify_db.close()
    eng.dispose()


def test_successful_grant_and_audit_are_transactionally_consistent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, eng, session_factory = _make_file_db(tmp_path, "tx_consistency.db")
    db = session_factory()
    pending = _make_pending_approval(db, repo, _py_cmd("print('r2-02-tx')"))
    approval_id = pending.id

    # Failure during commit rolls back BOTH status change AND grant audit event.
    conf_fail = _prompt_with_tty(pending, answer="y")
    assert conf_fail is not None

    def _commit_boom() -> None:
        raise RuntimeError("commit failed")

    monkeypatch.setattr(db, "commit", _commit_boom)
    with pytest.raises(RuntimeError, match="commit failed"):
        VerificationApprovalService(db).grant_approval(
            approval_id, approved_by="alice", confirmation=conf_fail, actor_type="human_cli"
        )
    db.rollback()
    monkeypatch.undo()

    verify_db = session_factory()
    assert verify_db.get(VerificationCommandApproval, approval_id).status == "PENDING"
    assert (
        verify_db.query(AuditLog)
        .filter(
            AuditLog.resource_id == approval_id,
            AuditLog.action == "verification_approval_granted",
        )
        .count()
        == 0
    )

    # Fresh confirmation succeeds atomically: both APPROVED and audit event persist.
    conf_ok = _prompt_with_tty(pending, answer="y")
    assert conf_ok is not None
    granted = VerificationApprovalService(db).grant_approval(
        approval_id, approved_by="alice", confirmation=conf_ok, actor_type="human_cli"
    )
    assert granted.status == VerificationApprovalStatus.APPROVED.value
    verify_db.expire_all()
    assert verify_db.get(VerificationCommandApproval, approval_id).status == "APPROVED"
    assert (
        verify_db.query(AuditLog)
        .filter(
            AuditLog.resource_id == approval_id,
            AuditLog.action == "verification_approval_granted",
        )
        .count()
        == 1
    )
    db.close()
    verify_db.close()
    eng.dispose()


def test_revoke_after_successful_grant_remains_supported(tmp_path: Path) -> None:
    repo, eng, session_factory = _make_file_db(tmp_path, "revoke_after_grant.db")
    db = session_factory()
    pending = _make_pending_approval(db, repo, _py_cmd("print('r2-02-rag')"))
    approval_id = pending.id
    conf = _prompt_with_tty(pending, answer="y")
    assert conf is not None

    svc = VerificationApprovalService(db)
    granted = svc.grant_approval(
        approval_id, approved_by="alice", confirmation=conf, actor_type="human_cli"
    )
    assert granted.status == VerificationApprovalStatus.APPROVED.value

    revoked = svc.revoke_approval(approval_id, revoked_by="bob", reason="post-grant revoke")
    assert revoked.status == VerificationApprovalStatus.REVOKED.value
    actions = {
        row.action
        for row in db.query(AuditLog).filter(AuditLog.resource_id == approval_id).all()
    }
    assert "verification_approval_granted" in actions
    assert "verification_approval_revoked" in actions
    db.close()
    eng.dispose()
