import os
import resource
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import (
    Approval,
    Base,
    Project,
    Provider,
    ProviderEvent,
    ProviderTurn,
    Task,
    TaskCheckpoint,
    TaskDependency,
    Workspace,
)
from app.database.models import Session as SessionRow


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.getenv("AGENTOS_REAL_M4_TEST") != "1",
    reason="Set AGENTOS_REAL_M4_TEST=1 to run disposable real-provider DAG tests",
)
async def test_real_provider_disposable_repository_dag(tmp_path):
    from app.core.dag_scheduler import DAGScheduler
    from app.providers.manager import ProviderManager

    provider_name = os.getenv("AGENTOS_REAL_M4_PROVIDER", "copilot")
    if provider_name not in {"antigravity", "copilot", "codex"}:
        pytest.fail("AGENTOS_REAL_M4_PROVIDER must be antigravity, copilot or codex")
    if provider_name == "codex":
        pytest.fail("Codex real DAG is disabled pending diagnosis of its prior SIGKILL")
    repository = Path(tmp_path)
    subprocess.run(["git", "init"], cwd=repository, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "agentos@example.test"], cwd=repository, check=True
    )
    subprocess.run(["git", "config", "user.name", "AgentOS"], cwd=repository, check=True)
    (repository / "README.md").write_text("initial\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repository, check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repository, check=True)

    state_db_path = tmp_path.parent / f"{tmp_path.name}-agentos.db"
    engine = create_engine(f"sqlite:///{state_db_path}")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    project = Project(name="Real M4 Test", root_path=str(repository))
    db.add(project)
    db.commit()

    adapter = ProviderManager().get(provider_name)
    health = await adapter.health_check()
    if health.status != "HEALTHY":
        pytest.fail(f"Provider is not healthy: {health.status} {health.message or ''}")
    provider = Provider(
        provider_type=provider_name,
        display_name=provider_name.title(),
        executable_path=health.executable_path,
        health_status=health.status,
        authentication_status="AUTHENTICATED",
        concurrency_limit=1,
        enabled=True,
    )
    db.add(provider)
    db.commit()

    task_a = Task(
        project_id=project.id,
        name="Create calculator module",
        description=(
            "Create calculator.py with a function add(a, b) that returns a + b. "
            "Write only the requested source file; do not run shell commands."
        ),
        role_required="implementer",
        priority=200,
        status="READY",
        acceptance_criteria=["calculator.py defines add(a, b) and returns the sum"],
    )
    task_b = Task(
        project_id=project.id,
        name="Create calculator tests",
        description=(
            "Create test_calculator.py with pytest cases for calculator.add. "
            "Do not modify calculator.py and do not run shell commands."
        ),
        role_required="implementer",
        priority=100,
        status="PLANNED",
        acceptance_criteria=["Tests cover a positive pair and a negative operand"],
    )
    db.add_all([task_a, task_b])
    db.commit()
    db.add(TaskDependency(task_id=task_b.id, depends_on_task_id=task_a.id))
    db.commit()

    async def approve_disposable_worktree_write(approval, _params):
        return approval.action_type in {
            "workspace_file_write",
            "copilot_workspace_write_scope",
        }

    child_rss_before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    started_at = time.monotonic()
    results = await DAGScheduler(
        db,
        max_concurrency=1,
        max_retries=0,
        provider_types={provider_name},
        permission_approver=approve_disposable_worktree_write,
        allow_copilot_workspace_writes=provider_name == "copilot",
    ).run(project.id)
    duration_seconds = time.monotonic() - started_at
    child_rss_peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    if sys.platform == "darwin":
        child_rss_before_bytes = int(child_rss_before)
        child_rss_peak_bytes = int(child_rss_peak)
    else:
        child_rss_before_bytes = int(child_rss_before * 1024)
        child_rss_peak_bytes = int(child_rss_peak * 1024)

    assert results
    provider_id = provider.id
    task_a_id = task_a.id
    task_b_id = task_b.id
    db.close()
    db = sessionmaker(bind=engine)()
    db.expire_all()
    provider = db.get(Provider, provider_id)
    task_a = db.get(Task, task_a_id)
    task_b = db.get(Task, task_b_id)
    assert provider is not None
    assert task_a.status == "COMPLETED", task_a.error_message
    assert task_b.status == "COMPLETED", task_b.error_message
    assert task_a.assigned_provider_id == provider.id
    assert task_b.assigned_provider_id == provider.id
    assert task_a.completed_at <= task_b.started_at

    workspace_a = db.get(Workspace, task_a.workspace_id)
    workspace_b = db.get(Workspace, task_b.workspace_id)
    assert workspace_a is not None and workspace_b is not None
    assert workspace_a.branch_name != workspace_b.branch_name
    assert workspace_a.status == "completed"
    assert workspace_b.status == "completed"
    module_path = Path(workspace_a.worktree_path) / "calculator.py"
    test_path = Path(workspace_b.worktree_path) / "test_calculator.py"
    assert module_path.is_file()
    assert test_path.is_file()
    assert "def add" in module_path.read_text(encoding="utf-8")
    assert "calculator" in test_path.read_text(encoding="utf-8")

    test_result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "test_calculator.py"],
        cwd=workspace_b.worktree_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert test_result.returncode == 0, test_result.stdout + test_result.stderr

    main_status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    main_branch = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert main_status == ""
    assert main_branch in {"main", "master"}

    for task in (task_a, task_b):
        provider_session = (
            db.query(SessionRow)
            .filter(SessionRow.task_id == task.id, SessionRow.provider_id == provider.id)
            .one()
        )
        assert provider_session.provider_session_id
        assert provider_session.task_id == task.id
        assert provider_session.workspace_id == task.workspace_id
        turn = db.query(ProviderTurn).filter(ProviderTurn.session_id == provider_session.id).one()
        assert turn.id
        assert turn.status == "completed"
        assert turn.final_output
        if provider_name == "codex":
            assert turn.provider_turn_id
        event_types = {
            event.event_type
            for event in db.query(ProviderEvent)
            .filter(ProviderEvent.session_id == provider_session.id)
            .all()
        }
        assert "session.started" in event_types
        assert "execution.completed" in event_types

    if provider_name == "copilot":
        approvals = db.query(Approval).filter(Approval.task_id.in_([task_a.id, task_b.id])).all()
        scope_approvals = [
            approval
            for approval in approvals
            if approval.action_type == "copilot_workspace_write_scope"
        ]
        assert {approval.task_id for approval in scope_approvals} == {task_a.id, task_b.id}
        for approval in scope_approvals:
            session = db.get(SessionRow, approval.session_id)
            task = db.get(Task, approval.task_id)
            assert session is not None and task is not None
            assert session.task_id == task.id
            assert session.workspace_id == task.workspace_id
            assert approval.approval_status == "approved"

    db.add(
        TaskCheckpoint(
            task_id=task_b.id,
            checkpoint_type="real_smoke_resource_telemetry",
            payload_json={
                "provider": provider_name,
                "worker_limit": 1,
                "duration_seconds": duration_seconds,
                "max_child_rss_before_bytes": child_rss_before_bytes,
                "max_child_rss_bytes": child_rss_peak_bytes,
                "test_exit_code": test_result.returncode,
            },
        )
    )
    db.commit()
