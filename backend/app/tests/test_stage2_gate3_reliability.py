"""Comprehensive Stage 2 / Gate 3 QA & Runtime Reliability tests (G3-01..G3-09)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from alembic import command
from app import cli
from app.core.resources import (
    AdaptiveResourceManager,
    ExecutionCategory,
    ResourceLimits,
    async_free_memory_mb,
    parse_vm_stat_free_and_reclaimable_mb,
)
from app.database.events import MEMORY_MERGED, make_event
from app.database.models import (
    Agent,
    MemoryOutbox,
    MemoryProposal,
    Message,
    Project,
    ProposalStatus,
    Provider,
    Task,
    TaskDependency,
    TaskStatus,
    Workspace,
    WorkspaceLock,
)
from app.database.models import Session as SessionRow
from app.database.session import session_scope
from app.memory.coordinator import MemoryCoordinator, MemoryUpdateProposalInput
from app.memory.markdown_store import MarkdownMemoryStore
from app.memory.projector import Projector
from app.observability.logger import LogPathError, StructuredLogger, follow_jsonl_logs
from app.paths import resolve_app_paths, resolve_project_state_dir
from app.security.redaction import SecretRedactor
from app.services.message_service import MessageService
from app.services.workspace_service import WorkspaceService
from app.tui.shell import AgentOSTerminal
from app.workforce.manager import WorkforceManager, WorkforceRole
from app.workforce.parallel import ParallelWorkforceRunner, TaskExecutionSpec
from app.workspaces.integration import GitIntegrationError, GitIntegrationManager
from app.workspaces.locks import WorkspaceLockManager
from app.workspaces.ownership import FileOwnershipManager, OwnershipScope
from app.workspaces.proposals import IntegrationProposalService

BACKEND_DIR = Path(__file__).resolve().parents[2]
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"
ALEMBIC_DIR = BACKEND_DIR / "alembic"


def _init_migrated_db(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTOS_DATABASE_URL", f"sqlite:///{db_path}")
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    command.upgrade(cfg, "head")


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@agentos.local")
    _git(repo, "config", "user.name", "AgentOS Test")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("# User Managed Rules\n", encoding="utf-8")
    _git(repo, "add", "README.md", "AGENTS.md")
    _git(repo, "commit", "-m", "initial commit")


# =============================================================================
# G3-01 — Concurrent DB isolation
# =============================================================================


async def test_session_scope_10_concurrent_read_write_tasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "concurrent_10.db"
    _init_migrated_db(db_path, monkeypatch)

    with session_scope(cli_database=db_path) as s:
        s.add(Project(id="p-conc", name="Conc", root_path=str(tmp_path / "repo")))

    async def worker(idx: int) -> str:
        def _op() -> str:
            with session_scope(cli_database=db_path) as ws:
                ws.add(
                    Task(
                        id=f"task-{idx}",
                        project_id="p-conc",
                        name=f"Task {idx}",
                        description="concurrent",
                        role_required="worker",
                    )
                )
            with session_scope(cli_database=db_path) as rs:
                return str(rs.query(Task).count())

        return await asyncio.to_thread(_op)

    results = await asyncio.gather(*(worker(i) for i in range(12)))
    assert len(results) == 12

    with session_scope(cli_database=db_path) as check:
        ids = {r[0] for r in check.query(Task.id).all()}
        assert ids == {f"task-{i}" for i in range(12)}


async def test_concurrent_updates_preserve_all_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "concurrent_upd.db"
    _init_migrated_db(db_path, monkeypatch)

    with session_scope(cli_database=db_path) as s:
        s.add(Project(id="p-upd", name="Upd", root_path=str(tmp_path / "repo")))
        for i in range(10):
            s.add(
                Task(
                    id=f"u-{i}",
                    project_id="p-upd",
                    name=f"U{i}",
                    description="init",
                    role_required="worker",
                )
            )

    async def update_one(idx: int) -> None:
        def _do() -> None:
            with session_scope(cli_database=db_path) as s:
                row = s.get(Task, f"u-{idx}")
                assert row is not None
                row.description = f"updated-{idx}"
                s.add(row)

        await asyncio.to_thread(_do)

    await asyncio.gather(*(update_one(i) for i in range(10)))

    with session_scope(cli_database=db_path) as check:
        got = {r.id: r.description for r in check.query(Task).all()}
        assert got == {f"u-{i}": f"updated-{i}" for i in range(10)}


# =============================================================================
# G3-02 — DAG ordering and cancellation
# =============================================================================


async def test_dag_dependency_starts_after_prerequisite_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "dag_order.db"
    _init_migrated_db(db_path, monkeypatch)
    events: list[tuple[str, str]] = []

    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            s.add(Project(id="p-dag", name="DAG", root_path=str(tmp_path / "repo")))
            s.add(
                Task(
                    id="t-parent",
                    project_id="p-dag",
                    name="P",
                    description="P",
                    role_required="w",
                )
            )
            s.add(
                Task(id="t-child", project_id="p-dag", name="C", description="C", role_required="w")
            )
            s.add(TaskDependency(task_id="t-child", depends_on_task_id="t-parent"))
            s.commit()

            runner = ParallelWorkforceRunner(s)

            async def _exec(task: Task) -> str:
                events.append((task.id, "start"))
                await asyncio.sleep(0.02)
                events.append((task.id, "end"))
                return "ok"

            report = await asyncio.wait_for(runner.run_dag("p-dag", {}, _exec), timeout=5.0)
            assert report.completed_task_ids == ["t-parent", "t-child"]
            assert events == [
                ("t-parent", "start"),
                ("t-parent", "end"),
                ("t-child", "start"),
                ("t-child", "end"),
            ]
    finally:
        eng.dispose()


async def test_dag_cancel_stops_only_task_and_dependents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "dag_cancel.db"
    _init_migrated_db(db_path, monkeypatch)
    started_a = asyncio.Event()

    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            s.add(Project(id="p-can", name="Can", root_path=str(tmp_path / "repo")))
            for tid in ("a", "a_child", "b"):
                s.add(
                    Task(id=tid, project_id="p-can", name=tid, description=tid, role_required="w")
                )
            s.add(TaskDependency(task_id="a_child", depends_on_task_id="a"))
            s.commit()

            runner = ParallelWorkforceRunner(
                s,
                AdaptiveResourceManager(
                    ResourceLimits(max_hosted_inference_workers=4, max_per_provider=4)
                ),
            )

            async def _exec(task: Task) -> str:
                if task.id == "a":
                    started_a.set()
                    await asyncio.sleep(10.0)
                await asyncio.sleep(0.05)
                return "ok"

            async def _canceller() -> None:
                await asyncio.wait_for(started_a.wait(), timeout=2.0)
                assert runner.cancel_task("a") is True

            dag_task = asyncio.create_task(runner.run_dag("p-can", {}, _exec))
            await _canceller()
            report = await asyncio.wait_for(dag_task, timeout=5.0)
            assert "b" in report.completed_task_ids
            assert "a" in report.cancelled_task_ids
            assert "a_child" in report.cancelled_task_ids
    finally:
        eng.dispose()


async def test_dag_cancel_propagates_cancelled_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "dag_prop.db"
    _init_migrated_db(db_path, monkeypatch)
    started = asyncio.Event()

    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            s.add(Project(id="p-prop", name="Prop", root_path=str(tmp_path / "repo")))
            s.add(
                Task(id="t1", project_id="p-prop", name="t1", description="t1", role_required="w")
            )
            s.commit()

            runner = ParallelWorkforceRunner(s)

            async def _slow(task: Task) -> str:
                started.set()
                await asyncio.sleep(10.0)
                return "never"

            dag_task = asyncio.create_task(runner.run_dag("p-prop", {}, _slow))
            await asyncio.wait_for(started.wait(), timeout=2.0)
            dag_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(dag_task, timeout=2.0)
    finally:
        eng.dispose()


# =============================================================================
# G3-03 — Resume & restart recovery
# =============================================================================


def test_restart_preserves_worker_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "restart_wid.db"
    _init_migrated_db(db_path, monkeypatch)

    eng1 = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng1) as s:
            s.add(Project(id="p-rw", name="RW", root_path=str(tmp_path / "repo")))
            s.commit()
            w = WorkforceManager(s).create_worker(
                project_id="p-rw",
                role=WorkforceRole.BACKEND_DEVELOPER,
                provider_type="antigravity",
            )
            original_wid = w.worker_id
    finally:
        eng1.dispose()

    eng2 = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng2) as s:
            mgr2 = WorkforceManager(s)
            restored = mgr2.rehydrate_from_db("p-rw")
            assert [r.worker_id for r in restored] == [original_wid]
    finally:
        eng2.dispose()


def test_restart_preserves_provider_category(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "restart_cat.db"
    _init_migrated_db(db_path, monkeypatch)

    eng1 = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng1) as s:
            s.add(Project(id="p-cat", name="Cat", root_path=str(tmp_path / "repo")))
            s.commit()
            mgr = WorkforceManager(s)
            w_code = mgr.create_worker(
                project_id="p-cat",
                role=WorkforceRole.BACKEND_DEVELOPER,
                provider_type="codex",
            )
            w_inf = mgr.create_worker(
                project_id="p-cat",
                role=WorkforceRole.GENERAL_INFERENCE_WORKER,
                provider_type="ollama",
            )
    finally:
        eng1.dispose()

    eng2 = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng2) as s:
            mgr2 = WorkforceManager(s)
            mgr2.rehydrate_from_db("p-cat")
            assert mgr2.get_provider_category(w_code.worker_id) == "coding_agent"
            assert mgr2.get_provider_category(w_inf.worker_id) == "inference"
    finally:
        eng2.dispose()


def test_restart_marks_orphan_running_tasks_interrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "orphan.db"
    _init_migrated_db(db_path, monkeypatch)

    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            s.add(Project(id="p-orp", name="Orp", root_path=str(tmp_path / "repo")))
            s.add(
                Task(
                    id="t-run",
                    project_id="p-orp",
                    name="Run",
                    description="orphan",
                    role_required="w",
                    status=TaskStatus.RUNNING.value,
                )
            )
            s.add(
                Task(
                    id="t-done",
                    project_id="p-orp",
                    name="Done",
                    description="ok",
                    role_required="w",
                    status=TaskStatus.COMPLETED.value,
                )
            )
            s.commit()

            orphans = WorkforceManager(s).recover_orphaned_running_tasks("p-orp")
            assert [t.id for t in orphans] == ["t-run"]
            assert s.get(Task, "t-run").status == TaskStatus.INTERRUPTED.value
            assert s.get(Task, "t-done").status == TaskStatus.COMPLETED.value
    finally:
        eng.dispose()


def test_resume_session_id_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    _init_migrated_db(paths.database_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    eng = create_engine(f"sqlite:///{paths.database_path}")
    try:
        with Session(eng) as s:
            s.add(Project(id="p-res", name="Res", root_path=str(repo)))
            s.add(
                Task(
                    id="t-int",
                    project_id="p-res",
                    name="Int",
                    description="interrupted task",
                    role_required="coder",
                    status=TaskStatus.INTERRUPTED.value,
                )
            )
            s.commit()
            w = WorkforceManager(s).create_worker(
                project_id="p-res",
                role=WorkforceRole.BACKEND_DEVELOPER,
                provider_type="antigravity",
                task_id="t-int",
            )
            term = AgentOSTerminal(db=s, project_root=repo)
            handled = term._handle_slash(f"/resume {w.session_id}")
            assert handled is True
            s.refresh(s.get(Task, "t-int"))
            assert s.get(Task, "t-int").status == TaskStatus.READY.value
    finally:
        eng.dispose()


# =============================================================================
# G3-04 — Clean target repository
# =============================================================================


def test_workflow_writes_generated_state_outside_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    store = MarkdownMemoryStore(repo, project_id="p-clean")
    store.initialize()
    state_dir = resolve_project_state_dir("p-clean", create=False)
    assert state_dir.is_relative_to(home)
    assert not (repo / ".agentos").exists()


def test_workflow_preserves_user_agents_md(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    before = (repo / "AGENTS.md").read_text(encoding="utf-8")

    store = MarkdownMemoryStore(repo, project_id="p-agents")
    store.initialize()
    after = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert after == before


def test_full_merge_leaves_clean_git_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    _init_migrated_db(paths.database_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    eng = create_engine(f"sqlite:///{paths.database_path}")
    try:
        with Session(eng) as s:
            proj = Project(id="p-mrg", name="Mrg", root_path=str(repo), default_branch="main")
            task = Task(
                id="t-mrg",
                project_id="p-mrg",
                name="M",
                description="M",
                role_required="coder",
                status=TaskStatus.VERIFYING.value,
            )
            s.add_all([proj, task])
            s.commit()

            ws_svc = WorkspaceService(s)
            ws = ws_svc.create_or_resume(proj, task)
            wt = Path(ws.worktree_path)
            (wt / "feature.py").write_text("VALUE = 42\n", encoding="utf-8")
            _git(wt, "add", "feature.py")
            _git(wt, "commit", "-m", "add feature")
            FileOwnershipManager(s).claim(
                project_id=proj.id,
                scope=OwnershipScope(
                    task_id=task.id,
                    workspace_id=ws.id,
                    write_paths=["feature.py"],
                ),
            )
            ps = IntegrationProposalService(s)
            prop = ps.create_proposal(
                project_id=proj.id,
                task_id=task.id,
                workspace_id=ws.id,
                target_branch="main",
                run_verification=False,
            )
            ps.approve(prop.id, actor="human_cli", accept_unverified=True)
            ps.apply(prop.id, actor="human_cli", allow_protected=True)
            ws_svc.gc_worktrees(proj)
            assert _git(repo, "status", "--porcelain") == ""
    finally:
        eng.dispose()


# =============================================================================
# G3-05 — Merge retry & task completion
# =============================================================================


def _make_approved_proposal(s: Session, repo: Path, task_id: str):
    proj = s.get(Project, "p-prop5")
    if proj is None:
        proj = Project(id="p-prop5", name="P5", root_path=str(repo), default_branch="main")
        s.add(proj)
        s.commit()
    task = Task(
        id=task_id,
        project_id=proj.id,
        name=task_id,
        description=task_id,
        role_required="coder",
        status=TaskStatus.VERIFYING.value,
    )
    s.add(task)
    s.commit()
    ws = WorkspaceService(s).create_or_resume(proj, task)
    wt = Path(ws.worktree_path)
    fname = f"{task_id}.py"
    (wt / fname).write_text("X = 1\n", encoding="utf-8")
    _git(wt, "add", fname)
    _git(wt, "commit", "-m", f"add {fname}")
    FileOwnershipManager(s).claim(
        project_id=proj.id,
        scope=OwnershipScope(
            task_id=task.id,
            workspace_id=ws.id,
            write_paths=[fname],
        ),
    )
    ps = IntegrationProposalService(s)
    prop = ps.create_proposal(
        project_id=proj.id,
        task_id=task.id,
        workspace_id=ws.id,
        target_branch="main",
        run_verification=False,
    )
    ps.approve(prop.id, actor="human_cli", accept_unverified=True)
    return ps, prop, task, proj, ws


def test_dirty_preflight_is_retryable_after_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "preflight.db"
    _init_migrated_db(db_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            ps, prop, task, _proj, _ws = _make_approved_proposal(s, repo, "t-pf")
            # Dirty target repo before apply. A file that Git does not know would not matter.
            tracked = next(path for path in sorted(repo.iterdir()) if path.is_file())
            before = tracked.read_text(encoding="utf-8")
            tracked.write_text("dirty\n", encoding="utf-8")
            with pytest.raises(GitIntegrationError, match="PREFLIGHT_FAILED"):
                ps.apply(prop.id, actor="human_cli", allow_protected=True)
            s.refresh(prop)
            assert prop.status == ProposalStatus.PREFLIGHT_FAILED.value
            assert s.get(Task, task.id).status == TaskStatus.VERIFYING.value

            # Clean up target repo and retry apply cleanly without re-creating proposal.
            tracked.write_text(before, encoding="utf-8")
            merged = ps.apply(prop.id, actor="human_cli", allow_protected=True)
            assert merged.status == ProposalStatus.MERGED.value
            assert s.get(Task, task.id).status == TaskStatus.COMPLETED.value
    finally:
        eng.dispose()


def test_successful_merge_completes_verifying_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "merge_ok.db"
    _init_migrated_db(db_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            ps, prop, task, _proj, _ws = _make_approved_proposal(s, repo, "t-mok")
            assert task.status == TaskStatus.VERIFYING.value
            merged = ps.apply(prop.id, actor="human_cli", allow_protected=True)
            assert merged.status == ProposalStatus.MERGED.value
            assert s.get(Task, task.id).status == TaskStatus.COMPLETED.value
            assert s.get(Task, task.id).completed_at is not None
    finally:
        eng.dispose()


def test_merge_failure_does_not_claim_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "merge_fail.db"
    _init_migrated_db(db_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            ps, prop, task, _proj, _ws = _make_approved_proposal(s, repo, "t-mfail")
            with patch.object(
                GitIntegrationManager,
                "apply_merge",
                side_effect=GitIntegrationError("simulated merge failure"),
            ):
                with pytest.raises(GitIntegrationError, match="simulated merge failure"):
                    ps.apply(prop.id, actor="human_cli", allow_protected=True)
            s.refresh(prop)
            assert prop.status == ProposalStatus.MERGE_FAILED.value
            assert s.get(Task, task.id).status == TaskStatus.VERIFYING.value
            assert s.get(Task, task.id).completed_at is None
    finally:
        eng.dispose()


# =============================================================================
# G3-06 — Worktree cleanup & root guard
# =============================================================================


def test_worktree_gc_removes_merged_and_cancelled_worktrees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "wt_gc.db"
    _init_migrated_db(db_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            proj = Project(id="p-gc", name="GC", root_path=str(repo), default_branch="main")
            t_done = Task(
                id="t-done-gc",
                project_id="p-gc",
                name="d",
                description="d",
                role_required="c",
                status=TaskStatus.COMPLETED.value,
            )
            t_can = Task(
                id="t-can-gc",
                project_id="p-gc",
                name="c",
                description="c",
                role_required="c",
                status=TaskStatus.CANCELLED.value,
            )
            s.add_all([proj, t_done, t_can])
            s.commit()

            svc = WorkspaceService(s)
            ws1 = svc.create_or_resume(proj, t_done)
            ws2 = svc.create_or_resume(proj, t_can)
            branch1 = ws1.branch_name
            res = svc.gc_worktrees(proj)
            assert set(res["cleaned"]) == {ws1.id, ws2.id}
            assert not Path(ws1.worktree_path).exists()
            assert not Path(ws2.worktree_path).exists()

            # Branch recreation works cleanly after GC deleted the old branch.
            _git(repo, "branch", branch1)
            assert _git(repo, "branch", "--list", branch1) != ""
    finally:
        eng.dispose()


def test_worktree_gc_prunes_stale_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "wt_prune.db"
    _init_migrated_db(db_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            proj = Project(id="p-pr", name="Pr", root_path=str(repo), default_branch="main")
            t = Task(
                id="t-pr",
                project_id="p-pr",
                name="p",
                description="p",
                role_required="c",
                status=TaskStatus.CANCELLED.value,
            )
            s.add_all([proj, t])
            s.commit()
            svc = WorkspaceService(s)
            ws = svc.create_or_resume(proj, t)
            # Simulate abrupt directory disappearance leaving stale git metadata.
            svc.safe_rmtree_worktree(
                Path(ws.worktree_path), worktree_root=svc.managed_worktree_root(proj.id)
            )
            res = svc.gc_worktrees(proj)
            assert res["cleaned"] == [ws.id]
            wt_list = _git(repo, "worktree", "list", "--porcelain")
            assert ws.worktree_path not in wt_list
    finally:
        eng.dispose()


def test_rmtree_refuses_path_outside_canonical_root(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    root = WorkspaceService.managed_worktree_root("p-guard", create=True)
    root.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    with pytest.raises(PermissionError, match="WORKTREE_PATH_OUTSIDE_ROOT"):
        WorkspaceService.safe_rmtree_worktree(outside, worktree_root=root)
    assert outside.exists()


# =============================================================================
# G3-07 — 8 GB Mac probe & backpressure
# =============================================================================


def test_vm_stat_parses_4k_and_16k_page_sizes() -> None:
    vm_4k = (
        "Mach Virtual Memory Statistics: (page size of 4096 bytes)\n"
        "Pages free:                                1024.\n"
        "Pages inactive:                            1024.\n"
    )
    vm_16k = (
        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
        "Pages free:                                1024.\n"
        "Pages inactive:                            1024.\n"
    )
    assert parse_vm_stat_free_and_reclaimable_mb(vm_4k) == 8.0
    assert parse_vm_stat_free_and_reclaimable_mb(vm_16k) == 32.0


def test_resource_probe_counts_reclaimable_pages() -> None:
    vm_sample = (
        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
        "Pages free:                                 100.\n"
        "Pages inactive:                             200.\n"
        "Pages speculative:                          300.\n"
        "Pages purgeable:                            400.\n"
    )
    # 1000 * 16384 / (1024*1024) = 15.625 -> 15.6 MB
    assert parse_vm_stat_free_and_reclaimable_mb(vm_sample) == 15.6


async def test_resource_probe_is_async() -> None:
    val = await asyncio.wait_for(async_free_memory_mb(timeout=2.0), timeout=3.0)
    if os.uname().sysname == "Darwin":
        assert val is not None and val > 0.0


def test_resource_lease_cannot_double_release() -> None:
    mgr = AdaptiveResourceManager(
        ResourceLimits(max_hosted_inference_workers=2, max_per_provider=2)
    )
    dec1, lease1 = mgr.admit_lease(
        ExecutionCategory.HOSTED_INFERENCE, provider_type="groq", project_id="p1"
    )
    assert dec1.admitted and lease1 is not None
    dec2, lease2 = mgr.admit_lease(
        ExecutionCategory.HOSTED_INFERENCE, provider_type="groq", project_id="p1"
    )
    assert dec2.admitted and lease2 is not None
    assert lease1.release() is True
    # Second release must be a safe no-op and must NOT decrement lease2's active slot.
    assert lease1.release() is False
    snap = mgr.snapshot()
    assert snap.active_by_category[ExecutionCategory.HOSTED_INFERENCE.value] == 1
    assert lease2.release() is True
    assert mgr.snapshot().active_by_category[ExecutionCategory.HOSTED_INFERENCE.value] == 0


async def test_backpressure_waits_or_reports_explicitly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "bp.db"
    _init_migrated_db(db_path, monkeypatch)

    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            s.add(Project(id="p-bp", name="BP", root_path=str(tmp_path / "repo")))
            s.add(
                Task(id="t-bp", project_id="p-bp", name="bp", description="bp", role_required="w")
            )
            s.commit()
            mgr = AdaptiveResourceManager(
                ResourceLimits(min_free_memory_mb=512),
                memory_probe=lambda: 100.0,
            )
            runner = ParallelWorkforceRunner(s, mgr)
            specs = {
                "t-bp": TaskExecutionSpec(
                    task_id="t-bp",
                    category=ExecutionCategory.LOCAL_OLLAMA,
                    provider_type="ollama",
                )
            }

            async def _never(task: Task) -> str:
                return "ok"

            report = await runner.run_dag(
                "p-bp", specs, _never, poll_interval_seconds=0.01, backpressure_timeout_seconds=0.05
            )
            assert report.backpressure_timed_out is True
            assert "t-bp" in report.deferred_due_to_resources
            assert any("memory pressure" in e.lower() for e in report.backpressure_events)
    finally:
        eng.dispose()


# =============================================================================
# G3-08 — Outbox, workspace locks, messages
# =============================================================================


def test_domain_write_and_outbox_commit_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    _init_migrated_db(paths.database_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    eng = create_engine(f"sqlite:///{paths.database_path}")
    try:
        with Session(eng) as s:
            s.add(Project(id="p-ob", name="OB", root_path=str(repo)))
            s.commit()
            coord = MemoryCoordinator(s)
            prop = coord.submit_proposal(
                MemoryUpdateProposalInput(
                    project_id="p-ob",
                    target_file=".agentos/memory/project/facts.md",
                    proposed_content="Fact: atomic outbox",
                    evidence="unit test",
                )
            )
            coord.merge_proposal(prop.id)
            assert s.get(MemoryProposal, prop.id).status == "merged"
            outbox_rows = (
                s.query(MemoryOutbox)
                .filter(MemoryOutbox.source_record_id == prop.id)
                .all()
            )
            assert len(outbox_rows) == 1
            assert outbox_rows[0].projection_state == "pending"
    finally:
        eng.dispose()


def _no_graph(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("the graph is locked")


def test_outbox_replay_is_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    _init_migrated_db(paths.database_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    eng = create_engine(f"sqlite:///{paths.database_path}")
    try:
        with Session(eng) as s:
            s.add(Project(id="p-rep", name="Rep", root_path=str(repo)))
            s.commit()
            s.add(make_event("p-rep", MEMORY_MERGED, "memory_proposal", "src-1", "k1"))
            s.commit()
            projector = Projector(s, s.get(Project, "p-rep"))
            assert (projector.run().processed, projector.run().processed) == (1, 0)
    finally:
        eng.dispose()


def test_outbox_without_graph_store_is_not_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    paths.ensure_directories()
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    _init_migrated_db(paths.database_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    eng = create_engine(f"sqlite:///{paths.database_path}")
    try:
        with Session(eng) as s:
            s.add(Project(id="p-nodrop", name="ND", root_path=str(repo)))
            s.commit()
            evt = make_event("p-nodrop", MEMORY_MERGED, "memory_proposal", "src-nd", "k2")
            s.add(evt)
            s.commit()
            monkeypatch.setattr("app.memory.projector.ProjectGraphStore", _no_graph)
            report = Projector(s, s.get(Project, "p-nodrop")).run()
            assert (report.processed, report.waiting, report.failed) == (0, 1, 0)
            s.refresh(evt)
            assert evt.projection_state == "pending"
            assert evt.last_error == "graph_store_unavailable"
    finally:
        eng.dispose()


def test_workspace_lock_does_not_commit_caller_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "lock_txn.db"
    _init_migrated_db(db_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()

    eng = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(eng) as s:
            proj = Project(id="p-lt", name="LT", root_path=str(repo))
            t = Task(id="t-lt", project_id="p-lt", name="t", description="t", role_required="c")
            ws = Workspace(
                id="ws-lt",
                project_id="p-lt",
                task_id="t-lt",
                branch_name="b",
                worktree_path=str(tmp_path / "wt"),
            )
            s.add_all([proj, t, ws])
            s.commit()

            # Start a caller-owned transaction adding an uncommitted task.
            s.add(
                Task(
                    id="t-caller-uncommitted",
                    project_id="p-lt",
                    name="uncommitted",
                    description="must roll back",
                    role_required="c",
                )
            )
            s.flush()
            assert s.in_transaction()

            lock = WorkspaceLockManager(s).acquire(
                project_id="p-lt",
                workspace_id="ws-lt",
                task_id="t-lt",
                resource_path="app.py",
                lock_type="write",
            )
            lock_id = lock.id
            # Rolling back caller's transaction MUST roll back BOTH the task and the lock.
            s.rollback()

        with Session(eng) as check:
            assert check.get(Task, "t-caller-uncommitted") is None
            assert check.get(WorkspaceLock, lock_id) is None
    finally:
        eng.dispose()


async def test_message_delivery_claim_is_atomic_under_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "msg_atomic.db"
    _init_migrated_db(db_path, monkeypatch)
    deliver_calls = 0

    class _FakeAdapter:
        async def resume_session(self, _sid: str) -> None:
            return None

        async def send_message(self, _sid: str, _pkt: str):
            nonlocal deliver_calls
            deliver_calls += 1
            await asyncio.sleep(0.05)
            return SimpleNamespace(output="ack")

    class _FakePM:
        def get(self, _ptype: str):
            return _FakeAdapter()

    with session_scope(cli_database=db_path) as s:
        s.add(Project(id="p-msg", name="Msg", root_path=str(tmp_path / "repo")))
        prov = Provider(id="prov-m", provider_type="mock", display_name="Mock")
        ag = Agent(id="ag-m", logical_role="coder", display_name="Coder")
        s.add_all([prov, ag])
        s.flush()
        s1 = SessionRow(
            id="s-from",
            project_id="p-msg",
            agent_id=ag.id,
            provider_id=prov.id,
            provider_session_id="ps-1",
            status="active",
        )
        s2 = SessionRow(
            id="s-to",
            project_id="p-msg",
            agent_id=ag.id,
            provider_id=prov.id,
            provider_session_id="ps-2",
            status="active",
        )
        s.add_all([s1, s2])
        s.flush()
        msg = Message(
            id="msg-1",
            project_id="p-msg",
            from_session_id=s1.id,
            to_session_id=s2.id,
            message_type="request",
            payload_json={"hi": "there"},
            delivery_status="pending",
        )
        s.add(msg)

    async def attempt() -> str:
        with session_scope(cli_database=db_path) as ds:
            try:
                await MessageService(ds).deliver("msg-1", provider_manager=_FakePM())  # type: ignore[arg-type]
                return "delivered"
            except ValueError:
                return "already_claimed"

    outcomes = await asyncio.gather(attempt(), attempt(), attempt())
    assert outcomes.count("delivered") == 1
    assert outcomes.count("already_claimed") == 2
    assert deliver_calls == 1


# =============================================================================
# G3-09 — Structured rotating redacted JSONL logs & --follow
# =============================================================================


def test_structured_log_record_is_jsonl(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    logger = StructuredLogger(paths, max_bytes=512, backup_count=2)
    logger.log("task.started", level="info", component="scheduler", fields={"task_id": "t1"})
    lines = logger.log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert parsed["event"] == "task.started"
    assert parsed["level"] == "INFO"
    assert parsed["component"] == "scheduler"
    assert parsed["fields"] == {"task_id": "t1"}
    assert "timestamp" in parsed


def test_log_file_mode_is_0600(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    logger = StructuredLogger(paths, max_bytes=300, backup_count=2)
    for i in range(8):
        logger.log(f"event.{i}", fields={"pad": "x" * 60})
    assert (paths.logs_dir.stat().st_mode & 0o777) == 0o700
    assert (logger.log_path.stat().st_mode & 0o777) == 0o600
    rotated = logger.log_path.with_name("agentos.jsonl.1")
    assert rotated.exists()
    assert (rotated.stat().st_mode & 0o777) == 0o600


def test_structured_logger_rejects_symlink_without_writing_through(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    logger = StructuredLogger(paths)
    external = tmp_path / "external.log"
    external.write_text("preserve this file\n", encoding="utf-8")
    os.chmod(external, 0o644)
    logger.log_path.symlink_to(external)

    with pytest.raises(LogPathError) as exc_info:
        logger.log("must-not-be-written")

    assert exc_info.value.reason_code == "LOG_PATH_UNSAFE"
    assert external.read_text(encoding="utf-8") == "preserve this file\n"
    assert (external.stat().st_mode & 0o777) == 0o644


def test_logs_redact_registered_and_patterned_secrets(tmp_path: Path) -> None:
    paths = resolve_app_paths(agentos_home=tmp_path / "home")
    redactor = SecretRedactor()
    custom_secret = "CUSTOM_SUPER_SECRET_VALUE_987654"
    redactor.register(custom_secret)
    logger = StructuredLogger(paths, redactor=redactor)
    logger.log(
        f"auth failed with {custom_secret}",
        fields={
            "api_key": "sk-proj-1234567890abcdefghijklmnop",
            "custom": custom_secret,
        },
    )
    raw = logger.log_path.read_text(encoding="utf-8")
    assert custom_secret not in raw
    assert "sk-proj-1234567890abcdefghijklmnop" not in raw
    assert "[REDACTED]" in raw


def test_logs_follow_streams_new_entries_and_exits_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    paths = resolve_app_paths(agentos_home=home)
    logger = StructuredLogger(paths)
    logger.log("first.event")

    def _writer() -> None:
        time.sleep(0.1)
        logger.log("second.event")

    t = threading.Thread(target=_writer, daemon=True)
    t.start()
    lines = list(
        follow_jsonl_logs(
            logger.log_path,
            start_at_end=False,
            poll_interval=0.02,
            max_events=2,
            max_seconds=2.0,
        )
    )
    t.join(timeout=2.0)
    assert len(lines) == 2
    assert "first.event" in lines[0]
    assert "second.event" in lines[1]

    # Verify CLI `agentos logs --follow --max-events 2` works end-to-end.
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    res = CliRunner().invoke(
        cli.app, ["logs", "--follow", "--max-events", "2", "--max-seconds", "1.0"]
    )
    assert res.exit_code == 0, res.output
    assert "first.event" in res.output
    assert "second.event" in res.output
