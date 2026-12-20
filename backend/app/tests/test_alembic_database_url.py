"""Tests verifying AGENTOS_DATABASE_URL override precedence and isolation in Alembic."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
EXPECTED_HEAD = "a7b5c2d4e608"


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

    # Use a historical revision range that does not call `sa.inspect(bind)` in offline mode.
    # (Later revisions starting at c9d2a730f114 inspect live connections; do not alter history.)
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

    # Valid offline PostgreSQL URL proves offline mode switches dialect from AGENTOS_DATABASE_URL
    # and never leaks the embedded password in SQL or logs.
    pg_url = f"postgresql://agentos_user:{secret_pw}@localhost:5432/agentos"
    pg_offline = _run_alembic(
        ini_path,
        ["upgrade", "3b9182ebb27b:4d1713ecb7b2", "--sql"],
        env_override_url=pg_url,
    )
    assert pg_offline.returncode == 0, pg_offline.stderr
    assert "PostgresqlImpl" in pg_offline.stderr
    assert "CREATE TABLE provider_turns" in pg_offline.stdout
    assert secret_pw not in f"{pg_offline.stdout}\n{pg_offline.stderr}"
