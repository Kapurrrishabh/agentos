"""Regression tests for Gate 1 G1-11 / B18: immutable append-only audit_logs."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from app.database.models import AuditLog, Project
from app.inference.schemas.request import RoutingMode
from app.paths import resolve_app_paths
from app.security.policy_config import PolicyConfig
from app.security.policy_service import PolicyService
from app.tui.shell import AgentOSTerminal

BACKEND_DIR = Path(__file__).resolve().parents[2]
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"
ALEMBIC_DIR = BACKEND_DIR / "alembic"
HEAD_REV = "f3c8a1d5b926"
PREV_REV = "b8c6d3e5f709"


def _upgrade_disposable_db(
    db_path: Path, revision: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTOS_DATABASE_URL", f"sqlite:///{db_path}")
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    command.upgrade(cfg, revision)


def _downgrade_disposable_db(
    db_path: Path, revision: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTOS_DATABASE_URL", f"sqlite:///{db_path}")
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    command.downgrade(cfg, revision)


def _insert_sql_audit_row(db_path: Path, row_id: str, action: str = "test.insert") -> None:
    con = sqlite3.connect(str(db_path))
    try:
        con.execute(
            "INSERT INTO audit_logs "
            "(id, actor_type, actor_id, action, resource_type, resource_id, "
            "result, metadata_json, created_at) "
            "VALUES (?, 'system', 'sys-1', ?, 'project', 'proj-1', 'ok', '{}', datetime('now'))",
            (row_id, action),
        )
        con.commit()
    finally:
        con.close()


def test_audit_log_insert_succeeds_after_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "audit_insert.db"
    _upgrade_disposable_db(db_path, HEAD_REV, monkeypatch)

    _insert_sql_audit_row(db_path, "audit-sql-1", action="sql.insert")

    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            s.add(
                AuditLog(
                    id="audit-orm-1",
                    actor_type="human_cli",
                    actor_id="user-1",
                    action="orm.insert",
                    resource_type="project",
                    resource_id="proj-1",
                    result="ok",
                    metadata_json={"k": "v"},
                )
            )
            s.commit()
            ids = {r[0] for r in s.query(AuditLog.id).all()}
            assert ids == {"audit-sql-1", "audit-orm-1"}
    finally:
        eng.dispose()


def test_audit_log_update_is_rejected_by_sqlite_trigger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "audit_no_update.db"
    _upgrade_disposable_db(db_path, HEAD_REV, monkeypatch)
    _insert_sql_audit_row(db_path, "audit-1", action="original.action")

    # Direct SQL UPDATE fails closed with AUDIT_LOG_APPEND_ONLY.
    con = sqlite3.connect(str(db_path))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="AUDIT_LOG_APPEND_ONLY"):
            con.execute("UPDATE audit_logs SET action = 'tampered' WHERE id = 'audit-1'")
        con.rollback()
    finally:
        con.close()

    # SQLAlchemy ORM mutation + commit fails closed with AUDIT_LOG_APPEND_ONLY.
    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            row = s.get(AuditLog, "audit-1")
            assert row is not None
            row.action = "tampered-orm"
            with pytest.raises(IntegrityError, match="AUDIT_LOG_APPEND_ONLY"):
                s.commit()
            s.rollback()
        with Session(eng) as s:
            check = s.get(AuditLog, "audit-1")
            assert check is not None
            assert check.action == "original.action"
    finally:
        eng.dispose()


def test_audit_log_delete_is_rejected_by_sqlite_trigger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "audit_no_delete.db"
    _upgrade_disposable_db(db_path, HEAD_REV, monkeypatch)
    _insert_sql_audit_row(db_path, "audit-del-1", action="keep.me")

    # Direct SQL DELETE fails closed with AUDIT_LOG_APPEND_ONLY.
    con = sqlite3.connect(str(db_path))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="AUDIT_LOG_APPEND_ONLY"):
            con.execute("DELETE FROM audit_logs WHERE id = 'audit-del-1'")
        con.rollback()
    finally:
        con.close()

    # SQLAlchemy ORM delete + commit fails closed with AUDIT_LOG_APPEND_ONLY.
    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            row = s.get(AuditLog, "audit-del-1")
            assert row is not None
            s.delete(row)
            with pytest.raises(IntegrityError, match="AUDIT_LOG_APPEND_ONLY"):
                s.commit()
            s.rollback()
        with Session(eng) as s:
            assert s.get(AuditLog, "audit-del-1") is not None
    finally:
        eng.dispose()


def test_audit_log_append_only_triggers_survive_session_reopen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "audit_reopen.db"
    _upgrade_disposable_db(db_path, HEAD_REV, monkeypatch)
    _insert_sql_audit_row(db_path, "audit-persist-1", action="initial")

    # Reopen completely fresh engine and raw sqlite3 connection.
    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            s.add(
                AuditLog(
                    id="audit-persist-2",
                    actor_type="system",
                    action="second",
                    resource_type="project",
                    resource_id="proj-1",
                    result="ok",
                    metadata_json={},
                )
            )
            s.commit()
    finally:
        eng.dispose()

    con = sqlite3.connect(str(db_path))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="AUDIT_LOG_APPEND_ONLY"):
            con.execute("UPDATE audit_logs SET result = 'fail' WHERE id = 'audit-persist-1'")
        con.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="AUDIT_LOG_APPEND_ONLY"):
            con.execute("DELETE FROM audit_logs WHERE id = 'audit-persist-2'")
        con.rollback()
        count = con.execute("SELECT count(*) FROM audit_logs").fetchone()[0]
        assert count == 2
        triggers = {
            r[0]
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_logs'"
            ).fetchall()
        }
        assert triggers == {
            "trg_audit_logs_no_replace",
            "trg_audit_logs_no_update",
            "trg_audit_logs_no_delete",
        }
    finally:
        con.close()


def test_audit_log_policy_rows_do_not_change_runtime_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    _upgrade_disposable_db(paths.database_path, HEAD_REV, monkeypatch)

    repo = tmp_path / "repo"
    repo.mkdir()
    eng = create_engine(f"sqlite:///{paths.database_path}")
    try:
        with Session(eng) as s:
            proj = Project(id="proj-pol", name="Pol", root_path=str(repo))
            s.add(proj)
            s.add(
                AuditLog(
                    id="audit-fake-mode",
                    actor_type="inference_worker",
                    action="routing_mode_changed",
                    resource_type="policy",
                    resource_id="global",
                    result="ok",
                    metadata_json={"mode": "local_only"},
                )
            )
            s.commit()

            # Case 1: NO persisted policy.json yet — audit row MUST NOT alter routing mode.
            term_no_file = AgentOSTerminal(db=s, project_root=repo)
            assert term_no_file._load_routing_mode() == RoutingMode.FREE_ONLY

            # Case 2: Persisted policy.json exists — audit row still has zero effect.
            PolicyService(paths).save(PolicyConfig(routing_mode="FREE_ONLY"))
            term_with_file = AgentOSTerminal(db=s, project_root=repo)
            assert term_with_file._load_routing_mode() == RoutingMode.FREE_ONLY
    finally:
        eng.dispose()


def test_audit_log_migration_preserves_existing_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "audit_upgrade_preserve.db"
    _upgrade_disposable_db(db_path, PREV_REV, monkeypatch)
    _insert_sql_audit_row(db_path, "legacy-1", action="pre.upgrade.1")
    _insert_sql_audit_row(db_path, "legacy-2", action="pre.upgrade.2")

    # Upgrade seeded DB from b8c6d3e5f709 -> c9d7e4f6a810.
    _upgrade_disposable_db(db_path, HEAD_REV, monkeypatch)
    con = sqlite3.connect(str(db_path))
    try:
        rows = con.execute(
            "SELECT id, action FROM audit_logs ORDER BY id"
        ).fetchall()
        assert rows == [("legacy-1", "pre.upgrade.1"), ("legacy-2", "pre.upgrade.2")]
        with pytest.raises(sqlite3.IntegrityError, match="AUDIT_LOG_APPEND_ONLY"):
            con.execute("UPDATE audit_logs SET action = 'x' WHERE id = 'legacy-1'")
        con.rollback()
        with pytest.raises(sqlite3.IntegrityError, match="AUDIT_LOG_APPEND_ONLY"):
            con.execute("DELETE FROM audit_logs WHERE id = 'legacy-2'")
        con.rollback()
    finally:
        con.close()

    # Downgrade drops only the triggers; rows remain untouched.
    _downgrade_disposable_db(db_path, PREV_REV, monkeypatch)
    con = sqlite3.connect(str(db_path))
    try:
        rows = con.execute(
            "SELECT id, action FROM audit_logs ORDER BY id"
        ).fetchall()
        assert rows == [("legacy-1", "pre.upgrade.1"), ("legacy-2", "pre.upgrade.2")]
        triggers = con.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_logs'"
        ).fetchall()
        assert triggers == []
    finally:
        con.close()

    # Re-upgrade restores triggers and keeps existing rows.
    _upgrade_disposable_db(db_path, HEAD_REV, monkeypatch)
    con = sqlite3.connect(str(db_path))
    try:
        rows = con.execute(
            "SELECT id, action FROM audit_logs ORDER BY id"
        ).fetchall()
        assert rows == [("legacy-1", "pre.upgrade.1"), ("legacy-2", "pre.upgrade.2")]
        with pytest.raises(sqlite3.IntegrityError, match="AUDIT_LOG_APPEND_ONLY"):
            con.execute("DELETE FROM audit_logs WHERE id = 'legacy-1'")
        con.rollback()
    finally:
        con.close()


def test_audit_log_migration_offline_sql_contains_both_triggers(tmp_path: Path) -> None:
    unused_db = tmp_path / "offline_unused_g111.db"
    env = dict(os.environ)
    env["AGENTOS_DATABASE_URL"] = f"sqlite:///{unused_db}"
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI), "upgrade", "head", "--sql"],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}"
    assert "trg_audit_logs_no_replace" in proc.stdout
    assert "trg_audit_logs_no_update" in proc.stdout
    assert "trg_audit_logs_no_delete" in proc.stdout
    assert "IF NOT EXISTS" not in proc.stdout.split("c9d7e4f6a810", 1)[1]
    assert proc.stdout.count("AUDIT_LOG_APPEND_ONLY") >= 3
    assert not unused_db.exists()


def test_audit_log_insert_or_replace_cannot_replace_existing_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "audit_no_ior.db"
    _upgrade_disposable_db(db_path, HEAD_REV, monkeypatch)
    _insert_sql_audit_row(db_path, "audit-ior-1", action="original.ior")

    con = sqlite3.connect(str(db_path))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="AUDIT_LOG_APPEND_ONLY"):
            con.execute(
                "INSERT OR REPLACE INTO audit_logs "
                "(id, actor_type, actor_id, action, resource_type, resource_id, "
                "result, metadata_json, created_at) "
                "VALUES ('audit-ior-1', 'system', 'sys-2', 'replaced', 'project', "
                "'proj-1', 'ok', '{}', datetime('now'))"
            )
        con.rollback()
        row = con.execute("SELECT action FROM audit_logs WHERE id = 'audit-ior-1'").fetchone()
        assert row == ("original.ior",)
    finally:
        con.close()


def test_audit_log_replace_into_cannot_replace_existing_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "audit_no_replace_into.db"
    _upgrade_disposable_db(db_path, HEAD_REV, monkeypatch)
    _insert_sql_audit_row(db_path, "audit-ri-1", action="original.ri")

    con = sqlite3.connect(str(db_path))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="AUDIT_LOG_APPEND_ONLY"):
            con.execute(
                "REPLACE INTO audit_logs "
                "(id, actor_type, actor_id, action, resource_type, resource_id, "
                "result, metadata_json, created_at) "
                "VALUES ('audit-ri-1', 'system', 'sys-2', 'replaced', 'project', "
                "'proj-1', 'ok', '{}', datetime('now'))"
            )
        con.rollback()
        row = con.execute("SELECT action FROM audit_logs WHERE id = 'audit-ri-1'").fetchone()
        assert row == ("original.ri",)
    finally:
        con.close()


def test_audit_log_upsert_update_cannot_mutate_existing_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "audit_no_upsert.db"
    _upgrade_disposable_db(db_path, HEAD_REV, monkeypatch)
    _insert_sql_audit_row(db_path, "audit-up-1", action="original.upsert")

    con = sqlite3.connect(str(db_path))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="AUDIT_LOG_APPEND_ONLY"):
            con.execute(
                "INSERT INTO audit_logs "
                "(id, actor_type, actor_id, action, resource_type, resource_id, "
                "result, metadata_json, created_at) "
                "VALUES ('audit-up-1', 'system', 'sys-2', 'new', 'project', "
                "'proj-1', 'ok', '{}', datetime('now')) "
                "ON CONFLICT(id) DO UPDATE SET action = 'mutated'"
            )
        con.rollback()
        row = con.execute("SELECT action FROM audit_logs WHERE id = 'audit-up-1'").fetchone()
        assert row == ("original.upsert",)
    finally:
        con.close()


def test_b18_migration_fails_closed_on_trigger_name_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "audit_collision.db"
    _upgrade_disposable_db(db_path, PREV_REV, monkeypatch)
    _insert_sql_audit_row(db_path, "audit-col-1", action="keep.original")

    con = sqlite3.connect(str(db_path))
    try:
        # Install a weaker pre-existing trigger using the same name.
        con.execute(
            """
            CREATE TRIGGER trg_audit_logs_no_update
            BEFORE UPDATE ON audit_logs
            BEGIN
                SELECT 1;
            END;
            """
        )
        con.commit()
    finally:
        con.close()

    with pytest.raises(Exception, match="already exists"):
        _upgrade_disposable_db(db_path, HEAD_REV, monkeypatch)

    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rev = con.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        row = con.execute("SELECT action FROM audit_logs WHERE id = 'audit-col-1'").fetchone()
        assert rev == PREV_REV
        assert row == ("keep.original",)
    finally:
        con.close()
