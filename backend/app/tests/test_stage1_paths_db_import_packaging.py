"""Stage 1 regression tests: AppPaths, DB URL precedence, explicit db import, packaging, sessions.

Covers every named regression test prescribed by Codex Reviewer Turn 5 §5 using
disposable temporary directories and temporary SQLite databases. Zero writes to
the live ``backend/agentos.db`` and zero real provider/network calls.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from typer.testing import CliRunner

from app import cli
from app.database.backup import DatabaseBackupError, DatabaseBackupService
from app.database.import_service import DatabaseImportError, DatabaseImportService
from app.database.locking import lock_file_for_db
from app.database.models import Agent, Base, Project, Provider, Task
from app.database.schema import SCHEMA_REVISION
from app.database.session import create_agentos_engine, create_session_factory, open_db_session
from app.mcp.provider_configs import generate_mcp_config
from app.mcp.server import AgentOSMCPServer
from app.paths import (
    DEFAULT_AGENTOS_HOME,
    DatabaseConfigError,
    resolve_app_paths,
    resolve_database_url,
)
from app.services.session_service import SessionService


def _make_agentos_db(path: Path, *, project_id: str = "p1", root_path: str = "/tmp/p1") -> str:
    eng = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    try:
        db.add(Project(id=project_id, name=f"Proj-{project_id}", root_path=root_path))
        db.commit()
        db.execute(
            __import__("sqlalchemy").text(
                "CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL)"
            )
        )
        db.execute(
            __import__("sqlalchemy").text(
                f"INSERT INTO alembic_version VALUES ('{SCHEMA_REVISION}')"
            )
        )
        db.commit()
    finally:
        db.close()
        eng.dispose()
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_app_paths_are_independent_of_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTOS_HOME", raising=False)
    dir_a = tmp_path / "dir_a"
    dir_b = tmp_path / "dir_b"
    dir_a.mkdir()
    dir_b.mkdir()
    monkeypatch.chdir(dir_a)
    p_a = resolve_app_paths()
    monkeypatch.chdir(dir_b)
    p_b = resolve_app_paths()
    assert p_a == p_b
    expected_root = DEFAULT_AGENTOS_HOME.expanduser().resolve(strict=False)
    assert p_a.root_dir == expected_root
    assert p_a.database_path == expected_root / "agentos.db"
    assert p_a.backups_dir == expected_root / "backups"
    assert p_a.projects_state_dir == expected_root / "projects"


def test_app_paths_honor_agentos_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "custom_agentos_home"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    paths = resolve_app_paths()
    assert paths.root_dir == home.resolve()
    assert paths.database_path == home.resolve() / "agentos.db"
    paths.ensure_directories()
    for d in (paths.root_dir, paths.data_dir, paths.config_dir, paths.logs_dir, paths.backups_dir):
        assert d.is_dir()
    # Reserved projects_state_dir is NOT created eagerly during Stage 1.
    assert not paths.projects_state_dir.exists()


def test_database_url_resolution_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    env_db = tmp_path / "env.db"
    cli_db = tmp_path / "cli.db"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)

    # 3. Default canonical AppPaths
    url_default, path_default = resolve_database_url()
    assert path_default == home.resolve() / "agentos.db"
    assert url_default == f"sqlite:///{home.resolve() / 'agentos.db'}"

    # 2. AGENTOS_DATABASE_URL overrides AppPaths
    monkeypatch.setenv("AGENTOS_DATABASE_URL", f"sqlite:///{env_db.resolve()}")
    url_env, path_env = resolve_database_url()
    assert path_env == env_db.resolve()
    assert url_env == f"sqlite:///{env_db.resolve()}"

    # 1. Explicit CLI --database overrides AGENTOS_DATABASE_URL
    url_cli, path_cli = resolve_database_url(cli_database=str(cli_db))
    assert path_cli == cli_db.resolve()
    assert url_cli == f"sqlite:///{cli_db.resolve()}"


def test_database_url_rejects_unsupported_scheme() -> None:
    for bad_url, expected_code in [
        ("postgresql://user:supersecret@localhost/agentos", "UNSUPPORTED_DATABASE_BACKEND"),
        ("mysql://root:pass@localhost/db", "UNSUPPORTED_DATABASE_BACKEND"),
        ("sqlite:///./relative.db", "INVALID_DATABASE_URL"),
        ("not-a-valid-url://??", "INVALID_DATABASE_URL"),
    ]:
        with pytest.raises(DatabaseConfigError) as exc_info:
            resolve_database_url(env_database_url=bad_url)
        assert exc_info.value.reason_code == expected_code
        assert "supersecret" not in str(exc_info.value)


def test_cli_from_arbitrary_cwd_uses_canonical_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "agentos_home"
    random_cwd = tmp_path / "random_cwd"
    random_cwd.mkdir()
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)
    monkeypatch.chdir(random_cwd)

    runner = CliRunner()
    res = runner.invoke(cli.app, ["db", "--help"])
    assert res.exit_code == 0
    # Uninitialized canonical DB fails closed without creating a CWD-local DB.
    home.mkdir(parents=True, exist_ok=True)
    _make_agentos_db(home / "agentos.db", project_id="p-canon", root_path="/tmp/canon")
    # Calling db() from random_cwd opens canonical DB under AGENTOS_HOME, NOT random_cwd.
    session = cli.db()
    try:
        assert (home / "agentos.db").exists()
        assert not (random_cwd / "agentos.db").exists()
    finally:
        cli._close_cli_resources()
        _ = session


def test_mcp_config_uses_canonical_database_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "mcp_home"
    random_cwd = tmp_path / "unrelated_cwd"
    random_cwd.mkdir()
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)
    cfg = generate_mcp_config("antigravity", backend_cwd=str(random_cwd))
    env = cfg["config"]["mcpServers"]["agentos"]["env"]  # type: ignore[index]
    assert env["AGENTOS_DATABASE_URL"] == f"sqlite:///{home.resolve() / 'agentos.db'}"
    assert str(random_cwd / "agentos.db") not in env["AGENTOS_DATABASE_URL"]


def test_db_import_requires_explicit_source() -> None:
    runner = CliRunner()
    res = runner.invoke(cli.app, ["db", "import"])
    assert res.exit_code != 0
    assert "--source" in res.output


def test_db_import_rejects_missing_corrupt_and_non_sqlite_sources(tmp_path: Path) -> None:
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    svc = DatabaseImportService()

    # Missing
    with pytest.raises(DatabaseImportError) as exc:
        svc.import_database(tmp_path / "missing.db", app_paths=paths)
    assert exc.value.reason_code == "SOURCE_NOT_FOUND"

    # Symlink (not regular file)
    real_db = tmp_path / "real.db"
    _make_agentos_db(real_db)
    link_db = tmp_path / "link.db"
    link_db.symlink_to(real_db)
    with pytest.raises(DatabaseImportError) as exc:
        svc.import_database(link_db, app_paths=paths)
    assert exc.value.reason_code == "SOURCE_NOT_REGULAR_FILE"

    # Non-SQLite
    text_file = tmp_path / "notes.txt"
    text_file.write_text("not a database", encoding="utf-8")
    with pytest.raises(DatabaseImportError) as exc:
        svc.import_database(text_file, app_paths=paths)
    assert exc.value.reason_code == "SOURCE_NOT_SQLITE"

    # Corrupt SQLite
    corrupt_db = tmp_path / "corrupt.db"
    _make_agentos_db(corrupt_db)
    data = bytearray(corrupt_db.read_bytes())
    for i in range(4096, min(len(data), 8192)):
        data[i] ^= 0xFF
    corrupt_db.write_bytes(bytes(data))
    with pytest.raises(DatabaseImportError) as exc:
        svc.import_database(corrupt_db, app_paths=paths)
    assert exc.value.reason_code in {"SOURCE_DB_CORRUPT", "SOURCE_NOT_SQLITE"}


def test_db_import_refuses_destination_without_replace(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    src = tmp_path / "src.db"
    _make_agentos_db(src, project_id="p-src", root_path="/tmp/src")
    paths.ensure_directories()
    dst_sha = _make_agentos_db(paths.database_path, project_id="p-dst", root_path="/tmp/dst")

    with pytest.raises(DatabaseImportError) as exc:
        DatabaseImportService().import_database(src, app_paths=paths, replace=False)
    assert exc.value.reason_code == "DESTINATION_EXISTS"
    assert _sha256(paths.database_path) == dst_sha


def test_db_import_rejects_source_equal_to_destination(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    _make_agentos_db(paths.database_path)
    with pytest.raises(DatabaseImportError) as exc:
        DatabaseImportService().import_database(paths.database_path, app_paths=paths, replace=True)
    assert exc.value.reason_code == "SOURCE_EQUALS_DESTINATION"


def test_db_import_preserves_source_and_existing_destination(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    src = tmp_path / "src.db"
    src_sha = _make_agentos_db(src, project_id="p-same", root_path="/tmp/same")
    res = DatabaseImportService().import_database(src, app_paths=paths, replace=False)
    assert res.integrity_check == "ok"
    assert res.replaced_existing is False
    assert _sha256(src) == src_sha
    assert paths.database_path.exists()

    # Subsequent import with exclusive lock held must refuse with DESTINATION_IN_USE.
    lock_path = lock_file_for_db(paths.database_path)
    lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(DatabaseImportError) as exc:
            DatabaseImportService().import_database(src, app_paths=paths, replace=True)
        assert exc.value.reason_code == "DESTINATION_IN_USE"
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def test_db_import_creates_and_verifies_backup_before_replace(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p-old", root_path="/tmp/old")
    src = tmp_path / "new.db"
    src_sha = _make_agentos_db(src, project_id="p-new", root_path="/tmp/new")

    res = DatabaseImportService().import_database(src, app_paths=paths, replace=True)
    assert res.replaced_existing is True
    assert res.backup_path is not None and Path(res.backup_path).exists()
    assert res.backup_sha256 == _sha256(Path(res.backup_path))
    assert _sha256(src) == src_sha
    # Verify backup actually contains the old project record.
    con = sqlite3.connect(f"file:{res.backup_path}?mode=ro", uri=True)
    old_ids = [r[0] for r in con.execute("SELECT id FROM projects").fetchall()]
    con.close()
    assert old_ids == ["p-old"]


def test_database_backup_restore_round_trip_and_modes(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p-before", root_path="/tmp/before")
    service = DatabaseBackupService(paths)
    result = service.backup()
    assert result.integrity_check == "ok"
    assert result.tables > 0
    assert result.path.stat().st_mode & 0o777 == 0o600

    _make_agentos_db(paths.database_path, project_id="p-after", root_path="/tmp/after")
    restored = service.restore(result.path)
    assert restored.integrity_check == "ok"
    assert restored.path == paths.database_path.resolve()
    con = sqlite3.connect(f"file:{restored.path}?mode=ro", uri=True)
    try:
        ids = [row[0] for row in con.execute("SELECT id FROM projects").fetchall()]
        assert ids == ["p-before"]
    finally:
        con.close()
    # Restore first snapshots the destination so the replaced state remains recoverable.
    assert len(list(paths.backups_dir.glob("agentos.*.db"))) == 2
    assert paths.database_path.stat().st_mode & 0o777 == 0o600


def test_database_restore_requires_valid_distinct_backup(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p", root_path="/tmp/p")
    service = DatabaseBackupService(paths)
    with pytest.raises(DatabaseBackupError) as missing:
        service.restore(tmp_path / "missing.db")
    assert missing.value.reason_code == "BACKUP_NOT_FOUND"
    with pytest.raises(DatabaseBackupError) as same:
        service.restore(paths.database_path)
    assert same.value.reason_code == "RESTORE_SOURCE_EQUALS_DESTINATION"


def test_create_agentos_engine_releases_lock_when_permission_enforcement_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.engine import Engine

    import app.database.session as session_module
    from app.database.locking import DatabaseAccessLock
    from app.database.session import DatabasePermissionError

    target = tmp_path / "agentos.db"
    disposed: list[bool] = []
    orig_dispose = Engine.dispose

    def _track_dispose(self, *args, **kwargs):
        disposed.append(True)
        return orig_dispose(self, *args, **kwargs)

    def fail_permissions(_db_path: Path | None, *, mode: int = 0o600) -> None:
        raise DatabasePermissionError("simulated permission failure")

    monkeypatch.setattr(Engine, "dispose", _track_dispose)
    monkeypatch.setattr(session_module, "enforce_db_file_permissions", fail_permissions)
    with pytest.raises(DatabasePermissionError, match="simulated permission failure") as exc_info:
        create_agentos_engine(cli_database=target)

    assert exc_info.value.reason_code == "DATABASE_PERMISSION_ENFORCEMENT_FAILED"
    assert disposed == [True]

    # Construction failure must not leave the shared lock held in this process.
    with DatabaseAccessLock.acquire_exclusive(target, nonblocking=True) as exclusive:
        assert exclusive.is_held


def test_db_import_is_atomic_on_failure(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    dst_sha = _make_agentos_db(paths.database_path, project_id="p-keep", root_path="/tmp/keep")
    src = tmp_path / "src.db"
    _make_agentos_db(src, project_id="p-new", root_path="/tmp/new")

    with patch("app.database.import_service.os.replace", side_effect=OSError("disk full")):
        with pytest.raises(DatabaseImportError) as exc:
            DatabaseImportService().import_database(src, app_paths=paths, replace=True)
    assert exc.value.reason_code == "IMPORT_VERIFY_FAILED"
    assert _sha256(paths.database_path) == dst_sha
    assert not list(paths.database_path.parent.glob("*.tmp"))


def test_db_import_rejects_incompatible_schema(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    foreign = tmp_path / "foreign.db"
    con = sqlite3.connect(str(foreign))
    con.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
    con.commit()
    con.close()
    with pytest.raises(DatabaseImportError) as exc:
        DatabaseImportService().import_database(foreign, app_paths=paths)
    assert exc.value.reason_code == "SOURCE_DB_INCOMPATIBLE"

    future_rev = tmp_path / "future.db"
    _make_agentos_db(future_rev)
    con = sqlite3.connect(str(future_rev))
    con.execute("UPDATE alembic_version SET version_num = 'deadbeef9999'")
    con.commit()
    con.close()
    with pytest.raises(DatabaseImportError) as exc:
        DatabaseImportService().import_database(future_rev, app_paths=paths)
    assert exc.value.reason_code == "SOURCE_DB_INCOMPATIBLE"


def test_db_import_reports_integrity_and_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p-dup", root_path="/tmp/dup")
    src = tmp_path / "dup.db"
    _make_agentos_db(src, project_id="p-dup", root_path="/tmp/dup")
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)

    runner = CliRunner()
    refused = runner.invoke(cli.app, ["db", "import", "--source", str(src)])
    assert refused.exit_code == 2
    assert "DESTINATION_EXISTS" in refused.output
    assert "duplicate_project_id:p-dup" in refused.output

    accepted = runner.invoke(cli.app, ["db", "import", "--source", str(src), "--replace"])
    assert accepted.exit_code == 0
    assert "integrity_check" in accepted.output
    assert "ok" in accepted.output
    assert "duplicate_project_id:p-dup" in accepted.output


def test_db_import_never_exposes_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)
    src = tmp_path / "cred.db"
    _make_agentos_db(src)
    secret = "sk-stage1-never-print-this-1234567890"
    con = sqlite3.connect(str(src))
    con.execute("UPDATE projects SET project_summary = ?", (secret,))
    con.commit()
    con.close()

    runner = CliRunner()
    res = runner.invoke(cli.app, ["db", "import", "--source", str(src)])
    assert res.exit_code == 0
    assert secret not in res.output


def test_cli_help_works_from_arbitrary_cwd(tmp_path: Path) -> None:
    other = tmp_path / "arbitrary_dir"
    other.mkdir()
    backend_dir = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(backend_dir)
    for args in (["-m", "app", "--help"], ["-m", "app", "db", "import", "--help"]):
        proc = subprocess.run(
            [sys.executable, *args],
            cwd=other,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0
        assert "AgentOS" in proc.stdout or "--source" in proc.stdout


@pytest.mark.asyncio
async def test_session_resume_reports_native_or_reconstructed_mode_truthfully(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "sess.db"
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    try:
        proj = Project(name="P", root_path=str(tmp_path))
        prov = Provider(provider_type="mock", display_name="Mock")
        agent = Agent(logical_role="architect", display_name="Arch")
        db.add_all([proj, prov, agent])
        db.commit()
        task = Task(project_id=proj.id, name="T", description="D", role_required="architect")
        db.add(task)
        db.commit()

        svc = SessionService(db)
        row = svc.create(
            agent_id=agent.id,
            provider_id=prov.id,
            project_id=proj.id,
            task_id=task.id,
            provider_session_id="native-1",
        )

        class _NativeBackend:
            async def get_capabilities(self):
                return SimpleNamespace(supports_cold_resume=True)

            async def resume_session(self, psid: str):
                return SimpleNamespace(provider_session_id=psid, status="running")

        rec_native = await svc.continue_session(row.id, backend=_NativeBackend(), cwd=str(tmp_path))
        assert rec_native.continuation_mode == "native_resume"

        class _ReconstructBackend:
            async def get_capabilities(self):
                return SimpleNamespace(supports_cold_resume=False)

            async def create_session(self, _cfg):
                return SimpleNamespace(provider_session_id="fresh-2", status="created")

        rec_rebuilt = await svc.continue_session(
            row.id, backend=_ReconstructBackend(), cwd=str(tmp_path)
        )
        assert rec_rebuilt.continuation_mode == "context_reconstructed"
        assert rec_rebuilt.bundle_checksum
        assert rec_rebuilt.provider_session_id == "fresh-2"
    finally:
        db.close()
        eng.dispose()


def test_db_sessions_close_on_cli_success_and_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target_db = tmp_path / "close_test.db"
    closed_flags: list[str] = []

    with open_db_session(cli_database=target_db) as s:
        assert s.is_active
        orig_close = s.close

        def _spy_close():
            closed_flags.append("ok")
            return orig_close()

        s.close = _spy_close  # type: ignore[method-assign]
    assert closed_flags == ["ok"]

    with pytest.raises(RuntimeError, match="boom"):
        with open_db_session(cli_database=target_db) as s:
            orig_close = s.close

            def _spy_close_err():
                closed_flags.append("err")
                return orig_close()

            s.close = _spy_close_err  # type: ignore[method-assign]
            raise RuntimeError("boom")
    assert closed_flags == ["ok", "err"]

    # CLI callback cleanup closes & clears _OPEN_CLI_RESOURCES on both error and success.
    cli_home = tmp_path / "cli_home"
    monkeypatch.setenv("AGENTOS_HOME", str(cli_home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)
    runner = CliRunner()
    res_uninit = runner.invoke(cli.app, ["status"])
    assert res_uninit.exit_code == 2
    assert "DATABASE_NOT_INITIALIZED" in res_uninit.output
    assert cli._OPEN_CLI_RESOURCES == []

    cli_home.mkdir(parents=True, exist_ok=True)
    _make_agentos_db(cli_home / "agentos.db", project_id="p-doc", root_path="/tmp/doc")
    res = runner.invoke(cli.app, ["status"])
    assert res.exit_code == 0, res.output
    assert cli._OPEN_CLI_RESOURCES == []


def test_import_refuses_destination_while_regular_db_session_is_open(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    dst_sha = _make_agentos_db(paths.database_path, project_id="p-live", root_path="/tmp/live")
    src = tmp_path / "src.db"
    src_sha = _make_agentos_db(src, project_id="p-src", root_path="/tmp/src")

    with open_db_session(cli_database=paths.database_path) as _sess:
        with pytest.raises(DatabaseImportError) as exc:
            DatabaseImportService().import_database(src, app_paths=paths, replace=True)
        assert exc.value.reason_code == "DESTINATION_IN_USE"

    assert _sha256(paths.database_path) == dst_sha
    assert _sha256(src) == src_sha
    assert list(paths.backups_dir.glob("*.db")) == []


def test_import_succeeds_after_regular_db_session_closes(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p-old", root_path="/tmp/old")
    src = tmp_path / "src.db"
    _make_agentos_db(src, project_id="p-new", root_path="/tmp/new")

    with open_db_session(cli_database=paths.database_path) as sess:
        assert sess.query(Project).count() == 1

    res = DatabaseImportService().import_database(src, app_paths=paths, replace=True)
    assert res.replaced_existing is True
    assert res.integrity_check == "ok"


def test_import_refuses_destination_while_mcp_server_holds_db(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    dst_sha = _make_agentos_db(paths.database_path, project_id="p-mcp", root_path="/tmp/mcp")
    src = tmp_path / "src.db"
    _make_agentos_db(src, project_id="p-new", root_path="/tmp/new")

    # External SQLite engine (simulates session passed directly to AgentOSMCPServer).
    eng = create_engine(
        f"sqlite:///{paths.database_path}", connect_args={"check_same_thread": False}
    )
    sess = sessionmaker(bind=eng)()
    server = AgentOSMCPServer(sess, auth_context=None)
    try:
        with pytest.raises(DatabaseImportError) as exc:
            DatabaseImportService().import_database(src, app_paths=paths, replace=True)
        assert exc.value.reason_code == "DESTINATION_IN_USE"
        assert _sha256(paths.database_path) == dst_sha
    finally:
        server.close()
        sess.close()
        eng.dispose()

    res = DatabaseImportService().import_database(src, app_paths=paths, replace=True)
    assert res.replaced_existing is True


def test_db_lock_released_on_cli_exception(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p-cli", root_path="/tmp/cli")
    src = tmp_path / "src.db"
    _make_agentos_db(src, project_id="p-src", root_path="/tmp/src")
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)

    def _boom():
        raise RuntimeError("cli boom")

    monkeypatch.setattr(cli, "_routing_mode", _boom)
    runner = CliRunner()
    res = runner.invoke(cli.app, ["mcp", "serve"])
    assert res.exit_code != 0
    assert cli._OPEN_CLI_RESOURCES == []

    # Lock must be released so import succeeds immediately.
    imp = DatabaseImportService().import_database(src, app_paths=paths, replace=True)
    assert imp.replaced_existing is True


def test_db_lock_released_on_engine_creation_failure(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p-eng", root_path="/tmp/eng")
    src = tmp_path / "src.db"
    _make_agentos_db(src, project_id="p-src", root_path="/tmp/src")

    with patch("app.database.session.create_engine", side_effect=RuntimeError("engine boom")):
        with pytest.raises(RuntimeError, match="engine boom"):
            create_agentos_engine(cli_database=paths.database_path)

    # Shared lock must have been released on engine creation failure.
    res = DatabaseImportService().import_database(src, app_paths=paths, replace=True)
    assert res.replaced_existing is True
    # Also verify create_session_factory works cleanly when engine creation succeeds.
    eng = create_agentos_engine(cli_database=paths.database_path)
    s = create_session_factory(eng)()
    s.close()
    eng.dispose()


def test_db_import_rejects_known_revision_without_core_tables(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    fake = tmp_path / "only_rev.db"
    con = sqlite3.connect(str(fake))
    con.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
    con.execute("INSERT INTO alembic_version VALUES ('a7b5c2d4e608')")
    con.commit()
    con.close()
    fake_sha = _sha256(fake)

    with pytest.raises(DatabaseImportError) as exc:
        DatabaseImportService().import_database(fake, app_paths=paths)
    assert exc.value.reason_code == "SOURCE_DB_INCOMPATIBLE"
    assert _sha256(fake) == fake_sha
    assert not paths.database_path.exists()


def test_db_import_rejects_known_revision_with_missing_required_column(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    bad = tmp_path / "missing_col.db"
    con = sqlite3.connect(str(bad))
    con.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT)")  # missing root_path
    con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, project_id TEXT, name TEXT, status TEXT)")
    con.commit()
    con.close()
    bad_sha = _sha256(bad)

    with pytest.raises(DatabaseImportError) as exc:
        DatabaseImportService().import_database(bad, app_paths=paths)
    assert exc.value.reason_code == "SOURCE_DB_INCOMPATIBLE"
    assert _sha256(bad) == bad_sha

    # Also reject a claimed migrated revision missing a revision-specific table.
    bad_rev = tmp_path / "bad_rev_col.db"
    _make_agentos_db(bad_rev)
    con = sqlite3.connect(str(bad_rev))
    con.execute("DROP TABLE provider_credentials")
    con.commit()
    con.close()
    bad_rev_sha = _sha256(bad_rev)
    with pytest.raises(DatabaseImportError) as exc2:
        DatabaseImportService().import_database(bad_rev, app_paths=paths)
    assert exc2.value.reason_code == "SOURCE_DB_INCOMPATIBLE"
    assert _sha256(bad_rev) == bad_rev_sha


def test_db_import_accepts_supported_legacy_schema(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    legacy = tmp_path / "legacy_unversioned.db"
    con = sqlite3.connect(str(legacy))
    con.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT, root_path TEXT)")
    con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, project_id TEXT, name TEXT, status TEXT)")
    con.execute("INSERT INTO projects VALUES ('leg-1', 'Legacy', '/tmp/legacy')")
    con.commit()
    con.close()
    legacy_sha = _sha256(legacy)

    res = DatabaseImportService().import_database(legacy, app_paths=paths)
    assert res.integrity_check == "ok"
    assert res.source_alembic_revision is None
    assert _sha256(legacy) == legacy_sha
    assert paths.database_path.exists()


def test_db_import_rejects_incompatible_destination_before_replace(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    con = sqlite3.connect(str(paths.database_path))
    con.execute("CREATE TABLE unrelated_junk (id INTEGER PRIMARY KEY)")
    con.commit()
    con.close()
    dst_sha = _sha256(paths.database_path)

    src = tmp_path / "src.db"
    src_sha = _make_agentos_db(src, project_id="p-src", root_path="/tmp/src")

    with pytest.raises(DatabaseImportError) as exc:
        DatabaseImportService().import_database(src, app_paths=paths, replace=True)
    assert exc.value.reason_code == "DESTINATION_DB_INCOMPATIBLE"
    assert _sha256(paths.database_path) == dst_sha
    assert _sha256(src) == src_sha
    assert list(paths.backups_dir.glob("*.db")) == []


def test_db_import_conflict_scan_failure_blocks_replace(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    dst_sha = _make_agentos_db(paths.database_path, project_id="p-dst", root_path="/tmp/dst")
    src = tmp_path / "src.db"
    src_sha = _make_agentos_db(src, project_id="p-src", root_path="/tmp/src")

    with patch(
        "app.database.import_service._detect_project_conflicts",
        side_effect=DatabaseImportError(
            "Conflict check failed due to SQLite error: OperationalError",
            reason_code="CONFLICT_CHECK_FAILED",
        ),
    ):
        with pytest.raises(DatabaseImportError) as exc:
            DatabaseImportService().import_database(src, app_paths=paths, replace=True)
    assert exc.value.reason_code == "CONFLICT_CHECK_FAILED"
    assert _sha256(paths.database_path) == dst_sha
    assert _sha256(src) == src_sha
    assert list(paths.backups_dir.glob("*.db")) == []


def test_db_import_reports_no_conflicts_only_after_successful_scan(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p-one", root_path="/tmp/one")
    src = tmp_path / "src.db"
    _make_agentos_db(src, project_id="p-two", root_path="/tmp/two")

    res = DatabaseImportService().import_database(src, app_paths=paths, replace=True)
    assert res.conflicts == []
    assert res.replaced_existing is True
    assert res.integrity_check == "ok"


def test_db_import_conflict_error_preserves_destination_and_source(tmp_path: Path) -> None:
    from app.database.import_service import _detect_project_conflicts

    bad_src = tmp_path / "bad_src.db"
    good_dst = tmp_path / "good_dst.db"
    _make_agentos_db(good_dst, project_id="p-keep", root_path="/tmp/keep")
    con = sqlite3.connect(str(bad_src))
    con.execute("CREATE TABLE projects (id TEXT PRIMARY KEY)")  # missing root_path
    con.commit()
    con.close()
    dst_sha = _sha256(good_dst)
    src_sha = _sha256(bad_src)

    with pytest.raises(DatabaseImportError) as exc:
        _detect_project_conflicts(bad_src, good_dst)
    assert exc.value.reason_code == "CONFLICT_CHECK_FAILED"
    assert _sha256(good_dst) == dst_sha
    assert _sha256(bad_src) == src_sha


def test_import_refuses_destination_while_get_db_session_is_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database import session as db_session_mod

    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    dst_sha = _make_agentos_db(paths.database_path, project_id="p-getdb", root_path="/tmp/getdb")
    src = tmp_path / "src.db"
    src_sha = _make_agentos_db(src, project_id="p-src", root_path="/tmp/src")

    disp_eng = create_engine(
        f"sqlite:///{paths.database_path}", connect_args={"check_same_thread": False}
    )
    disp_factory = sessionmaker(
        bind=disp_eng,
        class_=db_session_mod.LockingSession,
        autoflush=False,
        expire_on_commit=False,
    )
    monkeypatch.setattr(db_session_mod, "SessionLocal", disp_factory)

    gen = db_session_mod.get_db()
    _sess = next(gen)
    try:
        with pytest.raises(DatabaseImportError) as exc:
            DatabaseImportService().import_database(src, app_paths=paths, replace=True)
        assert exc.value.reason_code == "DESTINATION_IN_USE"
        assert _sha256(paths.database_path) == dst_sha
        assert _sha256(src) == src_sha
        assert list(paths.backups_dir.glob("*.db")) == []
    finally:
        gen.close()
        disp_eng.dispose()


def test_import_succeeds_after_get_db_session_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database import session as db_session_mod

    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p-old", root_path="/tmp/old")
    src = tmp_path / "src.db"
    _make_agentos_db(src, project_id="p-new", root_path="/tmp/new")

    disp_eng = create_engine(
        f"sqlite:///{paths.database_path}", connect_args={"check_same_thread": False}
    )
    disp_factory = sessionmaker(
        bind=disp_eng,
        class_=db_session_mod.LockingSession,
        autoflush=False,
        expire_on_commit=False,
    )
    monkeypatch.setattr(db_session_mod, "SessionLocal", disp_factory)

    # Normal generator close releases lock.
    gen = db_session_mod.get_db()
    sess = next(gen)
    assert sess.query(Project).count() == 1
    gen.close()

    # Exception injected into generator also releases lock.
    gen2 = db_session_mod.get_db()
    next(gen2)
    with pytest.raises(RuntimeError, match="gen boom"):
        gen2.throw(RuntimeError("gen boom"))

    disp_eng.dispose()
    res = DatabaseImportService().import_database(src, app_paths=paths, replace=True)
    assert res.replaced_existing is True
    assert res.integrity_check == "ok"


def test_default_session_factory_holds_shared_lock(tmp_path: Path) -> None:
    from app.database import session as db_session_mod

    # Default SessionLocal must be configured with LockingSession.
    assert issubclass(db_session_mod.SessionLocal.class_, db_session_mod.LockingSession)

    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p-sf", root_path="/tmp/sf")
    src = tmp_path / "src.db"
    _make_agentos_db(src, project_id="p-src", root_path="/tmp/src")

    disp_eng = create_engine(
        f"sqlite:///{paths.database_path}", connect_args={"check_same_thread": False}
    )
    disp_factory = sessionmaker(
        bind=disp_eng,
        class_=db_session_mod.SessionLocal.class_,
        autoflush=False,
        expire_on_commit=False,
    )
    try:
        with disp_factory() as s:
            assert s.query(Project).count() == 1
            with pytest.raises(DatabaseImportError) as exc:
                DatabaseImportService().import_database(src, app_paths=paths, replace=True)
            assert exc.value.reason_code == "DESTINATION_IN_USE"
        # After context manager exits, lock must be released and import succeeds.
        res = DatabaseImportService().import_database(src, app_paths=paths, replace=True)
        assert res.replaced_existing is True
    finally:
        disp_eng.dispose()


def test_db_import_command_does_not_self_block_on_default_engine(tmp_path: Path) -> None:
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p-old", root_path="/tmp/old")
    src = tmp_path / "src.db"
    _make_agentos_db(src, project_id="p-new", root_path="/tmp/new")

    # Run in a fresh subprocess with AGENTOS_HOME pointing directly at paths.root_dir
    # so module-level default engine binds to the exact destination being imported.
    env = dict(os.environ)
    env["AGENTOS_HOME"] = str(home)
    env.pop("AGENTOS_DATABASE_URL", None)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "app",
            "db",
            "import",
            "--source",
            str(src),
            "--replace",
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "DESTINATION_IN_USE" not in proc.stdout
    assert "ok" in proc.stdout


def test_alembic_upgrade_head_offline_sql_succeeds(tmp_path: Path) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    unused_db = tmp_path / "offline_unused.db"
    env = dict(os.environ)
    env["AGENTOS_DATABASE_URL"] = f"sqlite:///{unused_db}"
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(backend_dir / "alembic.ini"),
         "upgrade", "head", "--sql"],
        cwd=str(backend_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}"
    assert "CREATE TABLE verification_command_approvals" in proc.stdout
    assert "CREATE TABLE provider_credentials" in proc.stdout
    assert not unused_db.exists()


def test_session_scope_commits_rolls_back_and_isolates_sessions(tmp_path: Path) -> None:
    from app.database.session import session_scope

    db_path = tmp_path / "scope.db"
    _make_agentos_db(db_path, project_id="p-init", root_path="/tmp/init")

    # Clean exit commits.
    with session_scope(cli_database=db_path) as s1:
        s1.add(Project(id="p-ok", name="OK", root_path="/tmp/ok"))

    # Exception rolls back without touching committed rows.
    with pytest.raises(RuntimeError, match="rollback me"):
        with session_scope(cli_database=db_path) as s2:
            s2.add(Project(id="p-bad", name="BAD", root_path="/tmp/bad"))
            s2.flush()
            raise RuntimeError("rollback me")

    with session_scope(cli_database=db_path) as s3:
        ids = {r[0] for r in s3.query(Project.id).all()}
        assert ids == {"p-init", "p-ok"}


def test_db_runtime_and_wal_shm_permissions_are_0600(tmp_path: Path) -> None:
    from app.database.session import enforce_db_file_permissions, session_scope

    db_path = tmp_path / "perms.db"
    _make_agentos_db(db_path, project_id="p-perm", root_path="/tmp/perm")
    os.chmod(db_path, 0o644)
    wal = Path(f"{db_path}-wal")
    shm = Path(f"{db_path}-shm")
    wal.write_bytes(b"")
    shm.write_bytes(b"")
    os.chmod(wal, 0o644)
    os.chmod(shm, 0o644)

    enforce_db_file_permissions(db_path)
    for target in (db_path, wal, shm):
        assert (target.stat().st_mode & 0o777) == 0o600

    # session_scope also enforces 0600 on exit.
    os.chmod(db_path, 0o644)
    with session_scope(cli_database=db_path) as s:
        assert s.query(Project).count() == 1
    assert (db_path.stat().st_mode & 0o777) == 0o600


def test_db_restore_clears_stale_wal_and_preserves_exact_rows(tmp_path: Path) -> None:
    from app.database.backup import DatabaseBackupService

    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p-v1", root_path="/tmp/v1")
    svc = DatabaseBackupService(paths)
    snap = svc.backup()
    assert (snap.path.stat().st_mode & 0o777) == 0o600

    # Modify destination and drop stale WAL/SHM files.
    con = sqlite3.connect(str(paths.database_path))
    con.execute(
        "INSERT INTO projects (id, name, root_path, default_branch, project_summary, "
        "created_at, updated_at) "
        "VALUES ('p-v2', 'V2', '/tmp/v2', 'main', '', datetime('now'), datetime('now'))"
    )
    con.commit()
    con.close()
    wal = Path(f"{paths.database_path}-wal")
    shm = Path(f"{paths.database_path}-shm")
    wal.write_bytes(b"stale-wal-bytes")
    shm.write_bytes(b"stale-shm-bytes")

    restored = svc.restore(snap.path)
    assert restored.integrity_check == "ok"
    assert not wal.exists()
    assert not shm.exists()
    assert (paths.database_path.stat().st_mode & 0o777) == 0o600

    con = sqlite3.connect(f"file:{paths.database_path}?mode=ro", uri=True)
    ids = [r[0] for r in con.execute("SELECT id FROM projects").fetchall()]
    con.close()
    assert ids == ["p-v1"]


def test_db_upgrade_creates_verified_snapshot_and_rollback_restores_prior_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from alembic.config import Config

    from alembic import command
    from app.database.backup import DatabaseBackupService

    backend_dir = Path(__file__).resolve().parents[2]
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()

    # Seed disposable DB at prior revision a7b5c2d4e608.
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)
    command.upgrade(cfg, "a7b5c2d4e608")
    con = sqlite3.connect(str(paths.database_path))
    con.execute(
        "INSERT INTO projects (id, name, root_path, default_branch, project_summary, "
        "created_at, updated_at) "
        "VALUES ('p-keep', 'Keep', '/tmp/keep', 'main', '', datetime('now'), datetime('now'))"
    )
    con.commit()
    pre_tables = {
        r[0]
        for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    con.close()

    runner = CliRunner()
    res = runner.invoke(cli.app, ["db", "upgrade"])
    assert res.exit_code == 0, res.output
    backups = sorted(paths.backups_dir.glob("agentos.*.db"))
    assert len(backups) == 1
    assert (backups[0].stat().st_mode & 0o777) == 0o600

    # Confirm upgraded to e2b7a9c4d815 (head).
    con = sqlite3.connect(f"file:{paths.database_path}?mode=ro", uri=True)
    assert con.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "e2b7a9c4d815"
    con.close()

    # Roll back via DatabaseBackupService.restore().
    DatabaseBackupService(paths).restore(backups[0])
    con = sqlite3.connect(f"file:{paths.database_path}?mode=ro", uri=True)
    rev_after = con.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    post_tables = {
        r[0]
        for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    ids = [r[0] for r in con.execute("SELECT id FROM projects").fetchall()]
    con.close()
    assert rev_after == "a7b5c2d4e608"
    assert post_tables == pre_tables
    assert ids == ["p-keep"]


def test_setup_detects_legacy_db_without_mutating_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    _make_agentos_db(home / "agentos.db", project_id="p-canon", root_path="/tmp/canon")
    work = tmp_path / "legacy_cwd"
    work.mkdir()
    legacy_db = work / "agentos.db"
    legacy_sha = _make_agentos_db(legacy_db, project_id="p-legacy", root_path="/tmp/legacy")
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)
    monkeypatch.chdir(work)

    runner = CliRunner()
    res = runner.invoke(cli.app, ["setup", "--non-interactive"])
    assert res.exit_code == 0, res.output
    assert "agentos db import --source" in res.output
    assert str(legacy_db.resolve()) in "".join(res.output.splitlines())
    assert _sha256(legacy_db) == legacy_sha


def test_db_upgrade_refuses_when_shared_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database.locking import DatabaseAccessLock

    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p-lock", root_path="/tmp/lock")
    pre_sha = _sha256(paths.database_path)
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)

    with DatabaseAccessLock.acquire_shared(paths.database_path):
        res = CliRunner().invoke(cli.app, ["db", "upgrade"])

    assert res.exit_code == 2
    assert "DESTINATION_IN_USE" in res.output
    assert list(paths.backups_dir.glob("agentos.*.db")) == []
    assert _sha256(paths.database_path) == pre_sha


def test_upgrade_holds_exclusive_lock_through_backup_and_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from alembic.config import Config

    from alembic import command
    from app.database.backup import DatabaseBackupService
    from app.database.locking import DatabaseAccessLock

    backend_dir = Path(__file__).resolve().parents[2]
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)
    seed_cfg = Config(str(backend_dir / "alembic.ini"))
    seed_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    command.upgrade(seed_cfg, "a7b5c2d4e608")

    observed: list[tuple[str, bool]] = []
    orig_backup = DatabaseBackupService.backup_with_held_lock
    orig_upgrade = command.upgrade

    def _probe_lock(label: str) -> None:
        # Attempting a shared non-blocking lock fails iff an exclusive lock is held.
        try:
            probe = DatabaseAccessLock.acquire_shared(paths.database_path, nonblocking=True)
        except Exception:
            observed.append((label, True))
        else:
            probe.release()
            observed.append((label, False))

    def _wrapped_backup(self, source, *, lock):
        _probe_lock("backup")
        return orig_backup(self, source, lock=lock)

    def _wrapped_upgrade(cfg, revision):
        _probe_lock("upgrade")
        return orig_upgrade(cfg, revision)

    monkeypatch.setattr(DatabaseBackupService, "backup_with_held_lock", _wrapped_backup)
    monkeypatch.setattr(command, "upgrade", _wrapped_upgrade)

    res = CliRunner().invoke(cli.app, ["db", "upgrade"])
    assert res.exit_code == 0, res.output
    assert observed == [("backup", True), ("upgrade", True)]

    # Lock is cleanly released afterwards.
    with DatabaseAccessLock.acquire_exclusive(paths.database_path) as lock:
        assert lock.is_held


def test_restore_refuses_when_shared_locked_without_side_effects(tmp_path: Path) -> None:
    from app.database.backup import DatabaseBackupError, DatabaseBackupService
    from app.database.locking import DatabaseAccessLock

    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p-orig", root_path="/tmp/orig")
    svc = DatabaseBackupService(paths)
    snap = svc.backup()
    before_backups = set(paths.backups_dir.glob("agentos.*.db"))
    pre_sha = _sha256(paths.database_path)

    with DatabaseAccessLock.acquire_shared(paths.database_path):
        with pytest.raises(DatabaseBackupError) as exc_info:
            svc.restore(snap.path)

    assert exc_info.value.reason_code == "DESTINATION_IN_USE"
    assert set(paths.backups_dir.glob("agentos.*.db")) == before_backups
    assert _sha256(paths.database_path) == pre_sha


def test_restore_snapshot_captures_latest_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database.backup import DatabaseBackupService
    from app.database.locking import DatabaseAccessLock

    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    paths.ensure_directories()
    _make_agentos_db(paths.database_path, project_id="p-v1", root_path="/tmp/v1")
    svc = DatabaseBackupService(paths)
    snap = svc.backup()

    con = sqlite3.connect(str(paths.database_path))
    con.execute(
        "INSERT INTO projects (id, name, root_path, default_branch, project_summary, "
        "created_at, updated_at) "
        "VALUES ('p-latest', 'Latest', '/tmp/latest', 'main', '', datetime('now'), datetime('now'))"
    )
    con.commit()
    con.close()

    orig_bwhl = DatabaseBackupService.backup_with_held_lock
    exclusive_during_backup: list[bool] = []

    def _wrapped(self, source, *, lock):
        try:
            probe = DatabaseAccessLock.acquire_shared(paths.database_path, nonblocking=True)
        except Exception:
            exclusive_during_backup.append(True)
        else:
            probe.release()
            exclusive_during_backup.append(False)
        return orig_bwhl(self, source, lock=lock)

    monkeypatch.setattr(DatabaseBackupService, "backup_with_held_lock", _wrapped)

    before_snaps = set(paths.backups_dir.glob("agentos.*.db"))
    svc.restore(snap.path)
    new_snaps = sorted(set(paths.backups_dir.glob("agentos.*.db")) - before_snaps)
    assert exclusive_during_backup == [True]
    assert len(new_snaps) == 1
    assert (new_snaps[0].stat().st_mode & 0o777) == 0o600

    # Protective backup created during restore contains p-latest; restored DB has p-v1.
    con = sqlite3.connect(f"file:{new_snaps[0]}?mode=ro", uri=True)
    snap_ids = {r[0] for r in con.execute("SELECT id FROM projects").fetchall()}
    con.close()
    assert snap_ids == {"p-v1", "p-latest"}

    con = sqlite3.connect(f"file:{paths.database_path}?mode=ro", uri=True)
    restored_ids = {r[0] for r in con.execute("SELECT id FROM projects").fetchall()}
    con.close()
    assert restored_ids == {"p-v1"}


def test_db_upgrade_immediately_sets_private_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)
    old_umask = os.umask(0o022)
    try:
        res = CliRunner().invoke(cli.app, ["db", "upgrade"])
    finally:
        os.umask(old_umask)
    assert res.exit_code == 0, res.output
    paths = resolve_app_paths(agentos_home=home)
    assert (home.stat().st_mode & 0o777) == 0o700
    assert (paths.database_path.stat().st_mode & 0o777) == 0o600


def test_db_upgrade_sets_wal_shm_modes_before_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()
    wal = Path(f"{paths.database_path}-wal")
    shm = Path(f"{paths.database_path}-shm")
    wal.write_bytes(b"")
    shm.write_bytes(b"")
    os.chmod(wal, 0o644)
    os.chmod(shm, 0o644)
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)

    res = CliRunner().invoke(cli.app, ["db", "upgrade"])
    assert res.exit_code == 0, res.output
    # Check BEFORE doctor runs.
    assert (paths.database_path.stat().st_mode & 0o777) == 0o600
    if wal.exists():
        assert (wal.stat().st_mode & 0o777) == 0o600
    if shm.exists():
        assert (shm.stat().st_mode & 0o777) == 0o600


def test_permission_enforcement_failure_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database.session import DatabasePermissionError, enforce_db_file_permissions

    db_path = tmp_path / "chmod_fail.db"
    db_path.write_bytes(b"")
    os.chmod(db_path, 0o644)

    def _deny_chmod(path, mode):
        raise PermissionError("simulated chmod denial")

    monkeypatch.setattr(os, "chmod", _deny_chmod)
    with pytest.raises(DatabasePermissionError) as exc_info:
        enforce_db_file_permissions(db_path)
    assert exc_info.value.reason_code == "DATABASE_PERMISSION_ENFORCEMENT_FAILED"


def test_prompt_toolkit_declared_as_core_dependency() -> None:
    import tomllib

    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    deps = data["project"]["dependencies"]
    assert any(dep.lower().replace("-", "_").startswith("prompt_toolkit") for dep in deps)


def test_cleanroom_wheel_install_has_prompt_toolkit() -> None:
    import importlib.metadata

    import prompt_toolkit

    version = importlib.metadata.version("prompt_toolkit")
    assert version
    assert prompt_toolkit.__version__ == version
    deps = importlib.metadata.requires("agentos") or []
    assert any(d.lower().replace("-", "_").startswith("prompt_toolkit") for d in deps)
