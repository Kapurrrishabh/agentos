"""Tests for LadybugDB graph store, AST indexer, Markdown coordinator, bootstrap, and CLI."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from typer.testing import CliRunner

from alembic import command
from app import cli
from app.database.models import Base, MemoryOutbox, Project, Task
from app.memory.coordinator import (
    MemoryConflictError,
    MemoryCoordinator,
    MemorySecurityError,
    MemoryUpdateProposalInput,
)
from app.memory.graph_store import ProjectGraphStore
from app.memory.indexer import ProjectIndexer
from app.memory.markdown_store import MarkdownMemoryStore
from app.memory.projector import Projector
from app.memory.session_bootstrap import SessionBootstrapEngine


def make_db(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


def test_ladybug_ast_indexer_incremental_and_reopen(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    auth_file = repo / "src" / "auth.py"
    auth_file.write_text(
        "class TokenService:\n    def verify(self, tok):\n        return bool(tok)\n"
    )
    (repo / "src" / "api.py").write_text(
        "from auth import TokenService\n\ndef login():\n    return TokenService()\n"
    )
    (repo / "tests" / "test_auth.py").write_text(
        "from auth import TokenService\n\ndef test_ok():\n    assert True\n"
    )
    (repo / ".env").write_text("SECRET=should_never_be_indexed\n")

    eng, db = make_db(tmp_path / "graph.db")
    project = Project(name="GraphDemo", root_path=str(repo), default_branch="main")
    db.add(project)
    db.commit()
    task = Task(
        project_id=project.id, name="Add token check", description="T", role_required="implementer"
    )
    db.add(task)
    db.commit()

    store = ProjectGraphStore(repo)
    indexer = ProjectIndexer(db, store)
    r1 = indexer.index_project(project)
    assert r1["indexed_files"] == 3  # .env ignored!
    assert r1["skipped_unchanged"] == 0

    importers = store.query_importers(project.id, "src/auth.py")
    assert any(i["path"] == "src/api.py" for i in importers)
    tests = store.query_tests_for_module(project.id, "src/auth.py")
    assert any(t["path"] == "tests/test_auth.py" for t in tests)

    # Second run skips unchanged files incrementally
    r2 = indexer.index_project(project)
    assert r2["indexed_files"] == 0
    assert r2["skipped_unchanged"] == 3

    # Modifying one file re-indexes only that file
    auth_file.write_text(
        "class TokenService:\n    def verify(self, tok):\n        return len(tok) > 3\n"
    )
    r3 = indexer.index_project(project)
    assert r3["indexed_files"] == 1
    assert r3["skipped_unchanged"] == 2

    # Close & reopen LadybugDB verifies disk persistence
    expected_nodes = store.stats()["nodes"]
    store.close()
    reopened = ProjectGraphStore(repo)
    assert reopened.stats()["nodes"] == expected_nodes
    assert reopened.query_by_text(project.id, "TokenService")
    reopened.close()
    db.close()
    eng.dispose()


def test_markdown_coordinator_locks_conflicts_secrets_and_outbox(tmp_path: Path):
    repo = tmp_path / "mdrepo"
    repo.mkdir()
    eng, db = make_db(tmp_path / "md.db")
    project = Project(name="MdProj", root_path=str(repo), default_branch="main")
    db.add(project)
    db.commit()
    task = Task(
        project_id=project.id, name="Doc decision", description="D", role_required="implementer"
    )
    db.add(task)
    db.commit()

    md = MarkdownMemoryStore(repo, project_id=project.id)
    created = md.initialize(write_native_rules=True)
    assert "AGENTS.md" in created
    assert "GEMINI.md" in created
    assert ".github/copilot-instructions.md" in created

    coord = MemoryCoordinator(db)
    # Secret-leak rejected
    with pytest.raises(MemorySecurityError):
        coord.submit_proposal(
            MemoryUpdateProposalInput(
                project_id=project.id,
                target_file=".agentos/memory/DECISIONS.md",
                proposed_content="key is sk-1234567890abcdefghijklmnop",
            )
        )

    # Path traversal rejected
    with pytest.raises(ValueError):
        coord.submit_proposal(
            MemoryUpdateProposalInput(
                project_id=project.id,
                target_file="../outside.md",
                proposed_content="escape",
            )
        )

    _orig, base_hash = md.read_with_hash(".agentos/memory/DECISIONS.md")
    p1 = coord.submit_proposal(
        MemoryUpdateProposalInput(
            project_id=project.id,
            task_id=task.id,
            worker_run_id="run-1",
            target_file=".agentos/memory/DECISIONS.md",
            expected_hash=base_hash,
            proposed_content="## ADR: Use LadybugDB\nVerified on ARM64 Python 3.13.",
            evidence="probe passed",
        )
    )
    p2_stale = coord.submit_proposal(
        MemoryUpdateProposalInput(
            project_id=project.id,
            task_id=task.id,
            worker_run_id="run-2",
            target_file=".agentos/memory/DECISIONS.md",
            expected_hash=base_hash,
            proposed_content="Conflicting concurrent edit",
            evidence="stale",
        )
    )

    merged = coord.merge_proposal(p1.id)
    assert merged.status == "merged"
    assert db.query(MemoryOutbox).filter(MemoryOutbox.projection_state == "pending").count() == 1

    # Stale second proposal detects hash mismatch and preserves proposal
    with pytest.raises(MemoryConflictError):
        coord.merge_proposal(p2_stale.id)
    db.refresh(p2_stale)
    assert p2_stale.status == "conflict"
    assert md.resolve_safe_path(p2_stale.proposal_file).is_file()
    assert not (repo / ".agentos").exists()

    # Outbox sync projects merged decision into LadybugDB
    report = Projector(db, project).run()
    assert (report.processed, report.failed) == (1, 0)
    gstore = ProjectGraphStore(repo, project_id=project.id)
    assert gstore.query_by_text(project.id, "decision")

    # Session bootstrap builds a token-bounded ContextBundle preserving security & criteria
    task.acceptance_criteria = ["MUST verify token signature"]
    db.add(task)
    db.commit()
    bundle = SessionBootstrapEngine(db).build_bundle(
        project_id=project.id,
        task_id=task.id,
        provider_id="ollama",
        max_input_tokens=600,
        graph_store=gstore,
    )
    assert "Never expose API keys" in bundle.security_constraints
    assert "MUST verify token signature" in bundle.acceptance_criteria
    assert bundle.bundle_checksum
    assert (md.context_dir / "bootstrap_manifest.json").is_file()
    assert not (repo / ".agentos").exists()
    gstore.close()
    db.close()
    eng.dispose()


def test_v3_alembic_migration_and_cli_commands(monkeypatch, tmp_path: Path):
    backend_dir = Path(__file__).resolve().parents[2]
    db_path = tmp_path / "alembic_v3.db"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")

    command.upgrade(cfg, "head")
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    tables_up = set(inspect(eng).get_table_names())
    for table in ("model_eligibilities", "memory_proposals", "memory_outbox", "graph_sync_states"):
        assert table in tables_up

    command.downgrade(cfg, "e5f3a9b2c406")
    assert "memory_outbox" not in set(inspect(eng).get_table_names())
    command.upgrade(cfg, "head")

    SessionFactory = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(cli, "SessionLocal", SessionFactory)

    repo = tmp_path / "cli_repo"
    repo.mkdir()
    (repo / "hello.py").write_text("def greet():\n    return 'hi'\n")
    db = SessionFactory()
    project = Project(name="V3CLI", root_path=str(repo), default_branch="main")
    db.add(project)
    db.commit()
    task = Task(project_id=project.id, name="Greet", description="G", role_required="implementer")
    db.add(task)
    db.commit()
    tid = task.id
    db.close()
    monkeypatch.chdir(repo)

    runner = CliRunner()
    for args in (
        ["graph", "index"],
        ["graph", "status"],
        ["graph", "query", "greet"],
        ["memory", "status"],
        ["memory", "inspect"],
        ["memory", "propose", "Use strict FREE_ONLY default"],
        ["memory", "sync"],
        ["memory", "history"],
        ["context", "inspect", tid],
        ["routing", "mode", "free-only"],
        ["providers", "configure", "sambanova"],
        ["providers", "configure", "openrouter"],
        ["providers", "configure", "cloudflare"],
        ["providers", "configure", "nvidia_nim"],
    ):
        res = runner.invoke(cli.app, args)
        assert res.exit_code == 0, f"{args} failed: {res.output}"
    eng.dispose()
