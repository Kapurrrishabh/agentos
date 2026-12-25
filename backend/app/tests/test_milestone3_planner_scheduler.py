import asyncio

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.dag_scheduler import CycleDetectedError, DAGScheduler
from app.database.models import (
    Base,
    Project,
    Task,
    TaskCheckpoint,
    TaskDependency,
    TaskStatus,
)
from app.services.planner_service import EngineeringPlan, PlannedTask, PlannerService


def make_db(tmp_path):
    from pathlib import Path

    path = Path(tmp_path)
    engine = create_engine(f"sqlite:///{path / 'milestone3.db'}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def test_planner_creates_validated_parallel_plan(tmp_path):
    db = make_db(tmp_path)
    project = Project(name="Test", root_path="/tmp")
    db.add(project)
    db.commit()

    plan = PlannerService(db).create_plan("Build API and add frontend")

    assert len(plan.tasks) == 4
    assert plan.tasks[2].parallelizable is True
    assert {dependency for task in plan.tasks for dependency in task.dependencies}


def test_planner_rejects_cycle_and_invalid_dependency():
    with pytest.raises(ValidationError):
        EngineeringPlan(
            objective="Cycle",
            tasks=[
                PlannedTask(
                    id="A", name="A", description="A", role="implementer", dependencies=["B"]
                ),
                PlannedTask(
                    id="B", name="B", description="B", role="implementer", dependencies=["A"]
                ),
            ],
        )

    with pytest.raises(ValidationError):
        EngineeringPlan(
            objective="Unknown dependency",
            tasks=[
                PlannedTask(
                    id="A", name="A", description="A", role="implementer", dependencies=["missing"]
                )
            ],
        )


@pytest.mark.asyncio
async def test_scheduler_bounds_parallel_tasks_and_releases_dependencies(tmp_path):
    db = make_db(tmp_path)
    project = Project(name="Test", root_path="/tmp")
    db.add(project)
    db.commit()

    plan = PlannerService(db).create_plan("Build API and add frontend")
    tasks = PlannerService(db).persist(project, plan)

    active = 0
    peak = 0

    async def mock_executor(task: Task, provider) -> str:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return f"completed {task.id}"

    scheduler = DAGScheduler(db, max_concurrency=2, executor=mock_executor)
    _mock_provider(db)
    results = await scheduler.run(project.id)

    assert len(results) == len(tasks)
    assert peak == 2
    assert all(task.status == TaskStatus.COMPLETED.value for task in tasks)
    assert db.query(TaskCheckpoint).count() >= len(tasks) * 2


@pytest.mark.asyncio
async def test_dag_scheduler_does_not_swallow_non_cancel_base_exception(tmp_path):
    class StopExecution(BaseException):
        pass

    db = make_db(tmp_path)
    project = Project(name="Base exception", root_path="/tmp")
    db.add(project)
    db.commit()
    tasks = PlannerService(db).persist(
        project,
        EngineeringPlan(
            objective="Propagate stop",
            tasks=[
                PlannedTask(
                    id="stop-task",
                    name="Stop task",
                    description="Propagate cancellation-like BaseException",
                    role="implementer",
                    dependencies=[],
                )
            ],
        ),
    )

    async def stop_executor(_task: Task, _provider) -> str:
        raise StopExecution("must propagate")

    scheduler = DAGScheduler(db, max_concurrency=1, executor=stop_executor)
    _mock_provider(db)
    with pytest.raises(StopExecution, match="must propagate"):
        await scheduler.run(project.id)
    assert tasks[0].status == TaskStatus.RUNNING.value


def _mock_provider(db):
    from app.core.provider_registry import db_get_or_create_provider

    return db_get_or_create_provider(db, provider_type="mock-a", display_name="Mock Provider A")


@pytest.mark.asyncio
async def test_scheduler_retries_failed_task_and_persists_recovery(tmp_path):
    db = make_db(tmp_path)
    project = Project(name="Test", root_path="/tmp")
    db.add(project)
    db.commit()

    plan = EngineeringPlan(
        objective="Recover",
        tasks=[
            PlannedTask(
                id="T1",
                name="One task",
                description="Attempt work",
                role="implementer",
                dependencies=[],
                priority=100,
            )
        ],
    )
    tasks = PlannerService(db).persist(project, plan)
    attempts: dict[str, int] = {}

    async def flaky_executor(task: Task, provider) -> str:
        attempts[task.id] = attempts.get(task.id, 0) + 1
        if attempts[task.id] == 1:
            raise RuntimeError("transient mock failure")
        return "recovered"

    scheduler = DAGScheduler(db, max_concurrency=1, executor=flaky_executor)
    _mock_provider(db)
    await scheduler.run(project.id)

    task = tasks[0]
    db.refresh(task)
    assert task.status == TaskStatus.COMPLETED.value
    assert task.retry_count == 1
    assert attempts[task.id] == 2
    assert db.query(TaskCheckpoint).filter(TaskCheckpoint.task_id == task.id).count() >= 3


@pytest.mark.asyncio
async def test_scheduler_stops_when_failed_dependency_blocks_remaining_tasks(tmp_path):
    db = make_db(tmp_path)
    project = Project(name="Blocked DAG", root_path="/tmp")
    db.add(project)
    db.commit()
    parent = Task(
        project_id=project.id,
        name="Parent",
        description="Fail once",
        role_required="implementer",
        status=TaskStatus.READY.value,
    )
    child = Task(
        project_id=project.id,
        name="Child",
        description="Wait for parent",
        role_required="implementer",
        status=TaskStatus.PLANNED.value,
    )
    db.add_all([parent, child])
    db.commit()
    db.add(TaskDependency(task_id=child.id, depends_on_task_id=parent.id))
    db.commit()

    async def failing_executor(task: Task, provider) -> str:
        raise RuntimeError("provider failure")

    scheduler = DAGScheduler(
        db,
        max_concurrency=1,
        executor=failing_executor,
        max_retries=0,
    )
    _mock_provider(db)
    await asyncio.wait_for(scheduler.run(project.id), timeout=1)

    db.refresh(parent)
    db.refresh(child)
    assert parent.status == TaskStatus.FAILED.value
    assert child.status == TaskStatus.BLOCKED.value
    assert "provider failure" in str(child.error_message), "with the reason of the failure"


def test_project_graph_cycle_is_detected(tmp_path):
    db = make_db(tmp_path)
    project = Project(name="Test", root_path="/tmp")
    db.add(project)
    db.commit()
    task_a = Task(project_id=project.id, name="A", description="A", role_required="implementer")
    task_b = Task(project_id=project.id, name="B", description="B", role_required="implementer")
    db.add_all([task_a, task_b])
    db.commit()
    db.execute(__import__("sqlalchemy").text("SELECT 1"))

    # The persisted dependency models are exercised through the public validation path.
    from app.database.models import TaskDependency

    db.add(TaskDependency(task_id=task_a.id, depends_on_task_id=task_b.id))
    db.add(TaskDependency(task_id=task_b.id, depends_on_task_id=task_a.id))
    db.commit()

    with pytest.raises(CycleDetectedError):
        DAGScheduler(db).validate_project_graph(project.id)
