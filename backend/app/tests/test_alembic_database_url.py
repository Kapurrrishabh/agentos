"""Tests verifying AGENTOS_DATABASE_URL override precedence and isolation in Alembic."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
EXPECTED_HEAD = "f3c8a1d5b926"


def _write_temp_alembic_ini(tmp_path: Path, default_db: Path) -> Path:
    ini_path = tmp_path / "alembic.ini"
    ini_path.write_text(
        "\n".join(
            [
                "[alembic]",
                f"script_location = {BACKEND_DIR / 'alembic'}",
                f"prepend_sys_path = {BACKEND_DIR}",
                "path_separator = os",
                f"sqlalchemy.url = sqlite:///{default_db}",
                "",
                "[loggers]",
                "keys = root,sqlalchemy,alembic",
                "",
                "[handlers]",
                "keys = console",
                "",
                "[formatters]",
                "keys = generic",
                "",
                "[logger_root]",
                "level = WARN",
                "handlers = console",
                "qualname = root",
                "",
                "[logger_sqlalchemy]",
                "level = WARN",
                "handlers =",
                "qualname = sqlalchemy.engine",
                "",
                "[logger_alembic]",
                "level = INFO",
                "handlers =",
                "qualname = alembic",
                "",
                "[handler_console]",
                "class = StreamHandler",
                "args = (sys.stderr,)",
                "level = NOTSET",
                "formatter = generic",
                "",
                "[formatter_generic]",
                "format = %(levelname)-5.5s [%(name)s] %(message)s",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return ini_path


def _run_alembic(
    ini_path: Path,
    args: list[str],
    *,
    env_override_url: str | None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if env_override_url is None:
        env.pop("AGENTOS_DATABASE_URL", None)
    else:
        env["AGENTOS_DATABASE_URL"] = env_override_url
    return subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ini_path), *args],
        cwd=str(BACKEND_DIR),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def _table_names(db_path: Path) -> set[str]:
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        return {row[0] for row in rows}
    finally:
        conn.close()


def _integrity_check(db_path: Path) -> str:
    conn = sqlite3.connect(db_path)
    try:
        return str(conn.execute("PRAGMA integrity_check").fetchone()[0])
    finally:
        conn.close()


def test_env_override_migrates_only_override_db_and_preserves_default(tmp_path: Path) -> None:
    default_db = tmp_path / "default.db"
    override_db = tmp_path / "override.db"
    ini_path = _write_temp_alembic_ini(tmp_path, default_db)

    # Seed sentinel table in default DB to prove it stays completely untouched.
    conn = sqlite3.connect(default_db)
    conn.execute("CREATE TABLE sentinel_keep (id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO sentinel_keep (id) VALUES (42)")
    conn.commit()
    conn.close()

    override_url = f"sqlite:///{override_db}"

    upgrade = _run_alembic(ini_path, ["upgrade", "head"], env_override_url=override_url)
    assert upgrade.returncode == 0, upgrade.stderr

    current = _run_alembic(ini_path, ["current"], env_override_url=override_url)
    assert current.returncode == 0, current.stderr
    assert EXPECTED_HEAD in current.stdout
    assert "(head)" in current.stdout

    heads = _run_alembic(ini_path, ["heads"], env_override_url=override_url)
    assert heads.returncode == 0, heads.stderr
    assert EXPECTED_HEAD in heads.stdout

    # Override DB migrated cleanly.
    override_tables = _table_names(override_db)
    assert "alembic_version" in override_tables
    assert "provider_credentials" in override_tables
    assert "verification_command_approvals" in override_tables
    assert _integrity_check(override_db) == "ok"

    # Default DB completely untouched by the override migration.
    default_tables = _table_names(default_db)
    assert default_tables == {"sentinel_keep"}
    conn = sqlite3.connect(default_db)
    assert conn.execute("SELECT id FROM sentinel_keep").fetchall() == [(42,)]
    conn.close()
    assert _integrity_check(default_db) == "ok"


def test_fallback_to_configured_url_when_env_unset_or_blank(tmp_path: Path) -> None:
    default_db = tmp_path / "fallback_default.db"
    ini_path = _write_temp_alembic_ini(tmp_path, default_db)

    # Blank AGENTOS_DATABASE_URL must fall back to configured sqlalchemy.url.
    upgrade = _run_alembic(ini_path, ["upgrade", "head"], env_override_url="   ")
    assert upgrade.returncode == 0, upgrade.stderr

    current = _run_alembic(ini_path, ["current"], env_override_url=None)
    assert current.returncode == 0, current.stderr
    assert EXPECTED_HEAD in current.stdout

    assert "provider_credentials" in _table_names(default_db)
    assert _integrity_check(default_db) == "ok"


def test_offline_sql_uses_env_override_and_never_leaks_password(tmp_path: Path) -> None:
    default_db = tmp_path / "default_unused.db"
    offline_db = tmp_path / "offline_target.db"
    ini_path = _write_temp_alembic_ini(tmp_path, default_db)

    # One revision is enough here; test_stage1_paths_db_import_packaging.py runs all of them.
    offline = _run_alembic(
        ini_path,
        ["upgrade", "3b9182ebb27b:4d1713ecb7b2", "--sql"],
        env_override_url=f"sqlite:///{offline_db}",
    )
    assert offline.returncode == 0, offline.stderr
    assert "SQLiteImpl" in offline.stderr
    assert "CREATE TABLE provider_turns" in offline.stdout
    assert not default_db.exists()
    assert not offline_db.exists()

    # Invalid URL containing a secret password must fail without printing the password.
    secret_pw = "SUPER_SECRET_DB_PASSWORD_999"
    bad_url = f"not-a-valid-dialect://user:{secret_pw}@localhost:5432/db"
    failed = _run_alembic(
        ini_path,
        ["upgrade", "3b9182ebb27b:4d1713ecb7b2", "--sql"],
        env_override_url=bad_url,
    )
    assert failed.returncode != 0
    combined = f"{failed.stdout}\n{failed.stderr}"
    assert secret_pw not in combined
    assert "AGENTOS_DATABASE_URL" in combined

    # Non-SQLite backend must fail closed even in offline mode without leaking embedded password.
    pg_url = f"postgresql://agentos_user:{secret_pw}@localhost:5432/agentos"
    pg_offline = _run_alembic(
        ini_path,
        ["upgrade", "3b9182ebb27b:4d1713ecb7b2", "--sql"],
        env_override_url=pg_url,
    )
    assert pg_offline.returncode != 0
    pg_combined = f"{pg_offline.stdout}\n{pg_offline.stderr}"
    assert "UNSUPPORTED_DATABASE_BACKEND" in pg_combined
    assert secret_pw not in pg_combined


def test_alembic_env_url_rejects_non_sqlite_backend(tmp_path: Path) -> None:
    default_db = tmp_path / "unused.db"
    ini_path = _write_temp_alembic_ini(tmp_path, default_db)
    proc = _run_alembic(
        ini_path,
        ["current"],
        env_override_url="postgresql://user:pass@localhost:5432/agentos",
    )
    assert proc.returncode != 0
    assert "UNSUPPORTED_DATABASE_BACKEND" in f"{proc.stdout}\n{proc.stderr}"
    assert not default_db.exists()


def test_alembic_env_url_rejects_relative_sqlite_path(tmp_path: Path) -> None:
    default_db = tmp_path / "unused.db"
    ini_path = _write_temp_alembic_ini(tmp_path, default_db)
    proc = _run_alembic(
        ini_path,
        ["current"],
        env_override_url="sqlite:///./relative_forbidden.db",
    )
    assert proc.returncode != 0
    assert "INVALID_DATABASE_URL" in f"{proc.stdout}\n{proc.stderr}"
    assert not (BACKEND_DIR / "relative_forbidden.db").exists()


def test_alembic_env_url_honors_environment_precedence(tmp_path: Path) -> None:
    ini_db = tmp_path / "ini_db.db"
    env_db = tmp_path / "env_db.db"
    ini_path = _write_temp_alembic_ini(tmp_path, ini_db)
    proc = _run_alembic(
        ini_path,
        ["upgrade", "head"],
        env_override_url=f"sqlite:///{env_db}",
    )
    assert proc.returncode == 0, proc.stderr
    assert env_db.exists()
    assert not ini_db.exists()


def test_alembic_env_url_uses_canonical_default_when_config_blank(tmp_path: Path) -> None:
    home = tmp_path / "agentos_home"
    blank_ini = tmp_path / "blank_alembic.ini"
    blank_ini.write_text(
        "\n".join(
            [
                "[alembic]",
                f"script_location = {BACKEND_DIR / 'alembic'}",
                f"prepend_sys_path = {BACKEND_DIR}",
                "path_separator = os",
                "sqlalchemy.url =",
                "",
                "[loggers]",
                "keys = root",
                "[handlers]",
                "keys = console",
                "[formatters]",
                "keys = generic",
                "[logger_root]",
                "level = WARN",
                "handlers = console",
                "[handler_console]",
                "class = StreamHandler",
                "args = (sys.stderr,)",
                "formatter = generic",
                "[formatter_generic]",
                "format = %(levelname)-5.5s %(message)s",
                "",
            ]
        ),
        encoding="utf-8",
    )
    env = dict(os.environ)
    env.pop("AGENTOS_DATABASE_URL", None)
    env["AGENTOS_HOME"] = str(home)
    home.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(blank_ini), "upgrade", "head"],
        cwd=str(tmp_path),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert (home / "agentos.db").exists()
    assert not (tmp_path / "agentos.db").exists()


def test_alembic_url_error_does_not_expose_credentials(tmp_path: Path) -> None:
    default_db = tmp_path / "unused.db"
    ini_path = _write_temp_alembic_ini(tmp_path, default_db)
    secret = "TOP_SECRET_CRED_VALUE_XYZ_987"
    for bad_url in (
        f"postgresql://admin:{secret}@db.internal:5432/prod",
        f"mysql://root:{secret}@localhost/agentos",
        f"not-a-url://user:{secret}@host/db",
    ):
        proc = _run_alembic(ini_path, ["current"], env_override_url=bad_url)
        assert proc.returncode != 0
        combined = f"{proc.stdout}\n{proc.stderr}"
        assert secret not in combined
