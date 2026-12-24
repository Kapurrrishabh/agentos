"""Sub-Milestone 4A/4B tests: permissions, resource admission, WorkforceManager, parallelism."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.resources import AdaptiveResourceManager, ExecutionCategory, ResourceLimits
from app.database.models import Base, Project, Task, TaskDependency, TaskStatus
from app.workforce.manager import ROLE_TIER, WorkforceManager, WorkforceRole
from app.workforce.parallel import ParallelWorkforceRunner, TaskExecutionSpec
from app.workforce.permissions import PermissionGuard, PermissionMode


def _make_db(tmp_path: Path):
    eng = create_engine(f"sqlite:///{tmp_path / 'wf.db'}")
    Base.metadata.create_all(eng)
    session = sessionmaker(bind=eng)()
    project = Project(id="p-wf", name="WF Test", root_path=str(tmp_path))
    session.add(project)
    session.commit()
    return eng, session, project


def test_permission_modes_and_immutable_guards() -> None:
    guard = PermissionGuard(PermissionMode.READ_ONLY)
    authority = guard.claim_control_plane_authority(origin="test")
    assert guard.check("file_read").allowed is True
    assert guard.check("file_write").allowed is False

    authority.set_mode(PermissionMode.PLAN)
    assert guard.check("plan").allowed is True
    assert guard.check("file_write").allowed is False

    authority.set_mode(PermissionMode.ASK)
    ask_res = guard.check("file_write", within_owned_paths=True)
    assert ask_res.allowed is False
    assert ask_res.requires_confirmation is True
    assert guard.check("file_write", within_owned_paths=True, explicit_approval=True).allowed

    authority.set_mode(PermissionMode.AUTO_EDIT)
    assert guard.check("file_write", actor_kind="senior_agent", within_owned_paths=True).allowed
    # Immutable guards cannot be bypassed even in AUTO_EDIT mode.
    assert not guard.check("file_write", within_owned_paths=False).allowed
    assert not guard.check("file_write", within_project_root=False).allowed
    assert not guard.check("shell_exec", actor_kind="inference_worker").allowed
    assert not guard.check("protected_branch_merge", explicit_approval=False).allowed
    assert not guard.check("credential_ops", actor_kind="senior_agent").allowed
    assert not guard.check_self_grant_forbidden("worker", "file_write").allowed
    with pytest.raises(PermissionError):
        guard.set_mode(PermissionMode.AUTO_EDIT, actor="worker")
    with pytest.raises(PermissionError):
        guard.set_mode(PermissionMode.AUTO_EDIT, actor="human_cli")


def test_resource_manager_pressure_rate_limits_and_ollama_unload() -> None:
    mem = {"free": 2048.0}
    rm = AdaptiveResourceManager(
        ResourceLimits(
            max_coding_agents=1,
            max_local_ollama_workers=1,
            max_loaded_ollama_models=1,
            max_hosted_inference_workers=2,
            min_free_memory_mb=512,
            pressure_memory_mb=768,
        ),
        memory_probe=lambda: mem["free"],
    )
    a1 = rm.admit(ExecutionCategory.LOCAL_OLLAMA, provider_type="ollama", model_id="gemma3:1b")
    assert a1.admitted is True
    # Second local Ollama worker denied (max=1).
    a2 = rm.admit(ExecutionCategory.LOCAL_OLLAMA, provider_type="ollama", model_id="gemma:2b")
    assert a2.admitted is False
    assert a2.backpressure is True
    rm.release(ExecutionCategory.LOCAL_OLLAMA, provider_type="ollama", model_id="gemma3:1b")

    # Switching models recommends unloading previous model.
    a3 = rm.admit(ExecutionCategory.LOCAL_OLLAMA, provider_type="ollama", model_id="gemma:2b")
    assert a3.admitted is True
    assert a3.unload_ollama_models == ["gemma3:1b"]
    rm.release(ExecutionCategory.LOCAL_OLLAMA, provider_type="ollama", model_id="gemma:2b")

    # Critical memory pressure blocks local Ollama & coding agents.
    mem["free"] = 300.0
    assert rm.should_unload_ollama_model() is True
    crit = rm.admit(ExecutionCategory.CODING_AGENT, provider_type="codex")
    assert crit.admitted is False
    assert crit.backpressure is True

    # Rate-limit cooldown blocks provider.
    mem["free"] = 2048.0
    rm.mark_rate_limited("groq", cooldown_seconds=30)
    rl = rm.admit(ExecutionCategory.HOSTED_INFERENCE, provider_type="groq")
    assert rl.admitted is False


def test_workforce_lifecycle_overlap_sequencing_messages_and_quality(tmp_path: Path) -> None:
    assert len(WorkforceRole) == 13
    assert len(ROLE_TIER) == 13

    eng, session, project = _make_db(tmp_path)
    wf = WorkforceManager(session)

    t1 = Task(
        project_id=project.id,
        name="Backend auth",
        description="Implement auth backend.",
        role_required="backend_developer",
        status=TaskStatus.READY.value,
    )
    t2 = Task(
        project_id=project.id,
        name="Auth refactor",
        description="Refactor token checks.",
        role_required="backend_developer",
        status=TaskStatus.READY.value,
    )
    session.add_all([t1, t2])
    session.commit()

    # Overlapping write paths automatically sequenced via TaskDependency.
    edges = wf.sequence_overlapping_tasks(
        {t1.id: ["backend/auth/"], t2.id: ["backend/auth/tokens.py"]}
    )
    assert edges == [(t1.id, t2.id)]
    assert session.query(TaskDependency).count() == 1

    w1 = wf.create_worker(
        project_id=project.id,
        role=WorkforceRole.BACKEND_DEVELOPER,
        provider_type="codex",
        task_id=t1.id,
        write_paths=["backend/auth/"],
    )
    w2 = wf.create_worker(
        project_id=project.id,
        role=WorkforceRole.TEST_ENGINEER,
        provider_type="ollama",
        model_id="gemma3:1b",
    )
    wf.assign_task(w1.worker_id, t1.id)
    # Concurrent overlapping assignment is rejected.
    with pytest.raises(RuntimeError, match="Overlapping"):
        wf.assign_task(w2.worker_id, t2.id, write_paths=["backend/auth/jwt.py"])

    wf.assign_task(w2.worker_id, t2.id, write_paths=["tests/"])
    msg = wf.send_message(
        from_worker_id=w1.worker_id,
        to_worker_id=w2.worker_id,
        message_type="artifact_ready",
        payload={"artifact": "auth.py"},
    )
    assert msg.id
    assert len(wf.list_messages(project.id)) == 1

    # Pause, resume, reassign, quality validation (reject empty/weak, accept valid).
    assert wf.pause_worker(w2.worker_id).status == "paused"
    assert wf.resume_worker(w2.worker_id).status == "running"
    assert wf.reassign_worker(w2.worker_id, new_provider_type="groq").provider_type == "groq"

    bad_check = wf.validate_and_accept_result(w2.worker_id, "ok", required_terms=["jwt"])
    assert bad_check.passed is False
    ok_check = wf.validate_and_accept_result(
        w2.worker_id,
        "Implemented unit tests covering jwt token rotation and expiration checks.",
        required_terms=["jwt"],
    )
    assert ok_check.passed is True
    assert wf.inspect_worker(w2.worker_id).artifacts

    assert wf.terminate_worker(w1.worker_id).status == "terminated"
    collected = wf.collect_results(project.id)
    assert len(collected["workers"]) == 2
    session.close()
    eng.dispose()


def test_real_concurrent_execution_and_dependency_order(tmp_path: Path) -> None:
    eng, session, project = _make_db(tmp_path)
    t_a = Task(
        project_id=project.id,
        name="A",
        description="Task A",
        role_required="worker",
        status=TaskStatus.READY.value,
    )
    t_b = Task(
        project_id=project.id,
        name="B",
        description="Task B",
        role_required="worker",
        status=TaskStatus.READY.value,
    )
    t_c = Task(
        project_id=project.id,
        name="C",
        description="Task C",
        role_required="worker",
        status=TaskStatus.READY.value,
    )
    session.add_all([t_a, t_b, t_c])
    session.commit()
    # C depends on A and B.
    session.add_all(
        [
            TaskDependency(task_id=t_c.id, depends_on_task_id=t_a.id),
            TaskDependency(task_id=t_c.id, depends_on_task_id=t_b.id),
        ]
    )
    session.commit()

    rm = AdaptiveResourceManager(
        ResourceLimits(max_hosted_inference_workers=2, max_per_provider=2),
        memory_probe=lambda: 2048.0,
    )
    runner = ParallelWorkforceRunner(session, resource_manager=rm)
    order: list[str] = []

    async def exec_fn(task: Task) -> str:
        order.append(f"start:{task.name}")
        await asyncio.sleep(0.05)
        order.append(f"end:{task.name}")
        return f"done:{task.name}"

    specs = {
        t_a.id: TaskExecutionSpec(task_id=t_a.id, category=ExecutionCategory.HOSTED_INFERENCE),
        t_b.id: TaskExecutionSpec(task_id=t_b.id, category=ExecutionCategory.HOSTED_INFERENCE),
        t_c.id: TaskExecutionSpec(task_id=t_c.id, category=ExecutionCategory.HOSTED_INFERENCE),
    }

    report = asyncio.run(runner.run_dag(project.id, specs, exec_fn))
    assert report.max_observed_concurrency == 2
    assert set(report.completed_task_ids) == {t_a.id, t_b.id, t_c.id}
    assert order.index("start:C") > order.index("end:A")
    assert order.index("start:C") > order.index("end:B")
    session.close()
    eng.dispose()
