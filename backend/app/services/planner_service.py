import re
from typing import Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from app.database.models import Project, Task, TaskDependency, TaskStatus


class PlannedTask(BaseModel):
    id: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1)
    role: str = Field(min_length=1, max_length=100)
    dependencies: list[str] = Field(default_factory=list)
    parallelizable: bool = False
    priority: int = Field(default=100, ge=1, le=1000)
    complexity: Literal["low", "medium", "high"] = "medium"
    acceptance_criteria: list[str] = Field(default_factory=list)
    shared_files: list[str] = Field(default_factory=list)
    required_tools: list[str] = Field(default_factory=list)


class EngineeringPlan(BaseModel):
    objective: str = Field(min_length=1)
    tasks: list[PlannedTask] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_dependencies_and_cycles(self) -> "EngineeringPlan":
        ids = {task.id for task in self.tasks}
        if len(ids) != len(self.tasks):
            raise ValueError("Task IDs must be unique")

        for task in self.tasks:
            unknown = set(task.dependencies) - ids
            if unknown:
                raise ValueError(f"Unknown dependencies for {task.id}: {sorted(unknown)}")

        graph = {task.id: set(task.dependencies) for task in self.tasks}
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(task_id: str) -> None:
            if task_id in visiting:
                raise ValueError("Circular task dependency detected")
            if task_id in visited:
                return
            visiting.add(task_id)
            for dependency in graph[task_id]:
                visit(dependency)
            visiting.remove(task_id)
            visited.add(task_id)

        for task_id in graph:
            visit(task_id)
        return self


class PlannerService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create_plan(self, objective: str) -> EngineeringPlan:
        objective = objective.strip()
        if not objective:
            raise ValueError("Engineering objective cannot be empty")

        parts = [
            part.strip(" .")
            for part in re.split(r"\b(?:and|then|;|&&)\b", objective, flags=re.I)
            if part.strip(" .")
        ]
        if len(parts) == 1:
            parts = [objective]

        plan_tasks = [
            PlannedTask(
                id="T1",
                name="Analyze objective",
                description=(
                    f"Analyze requirements, constraints and repository context for: {objective}"
                ),
                role="architect",
                priority=900,
                complexity="medium",
                parallelizable=False,
                acceptance_criteria=["Requirements and constraints are identified"],
                required_tools=["repository_search"],
            )
        ]

        implementation_ids: list[str] = []
        for index, part in enumerate(parts[:5], start=2):
            task_id = f"T{index}"
            implementation_ids.append(task_id)
            plan_tasks.append(
                PlannedTask(
                    id=task_id,
                    name=f"Implement {part[:150]}",
                    description=f"Implement the engineering work for: {part}",
                    role="implementer",
                    dependencies=["T1"],
                    parallelizable=len(parts) > 1,
                    priority=700 - index,
                    complexity="medium",
                    acceptance_criteria=[f"The implementation satisfies: {part}"],
                    required_tools=["editor", "test_runner"],
                )
            )

        plan_tasks.append(
            PlannedTask(
                id=f"T{len(plan_tasks) + 1}",
                name="Verify implementation",
                description="Run focused tests and validate acceptance criteria for the objective",
                role="tester",
                dependencies=[*implementation_ids],
                parallelizable=False,
                priority=500,
                complexity="medium",
                acceptance_criteria=[
                    "Relevant tests pass",
                    "No unrelated regressions are introduced",
                ],
                required_tools=["test_runner", "git"],
            )
        )
        return EngineeringPlan(objective=objective, tasks=plan_tasks)

    def persist(self, project: Project, plan: EngineeringPlan) -> list[Task]:
        # A new objective creates a fresh graph; existing project tasks are retained.
        tasks: dict[str, Task] = {}
        for planned in plan.tasks:
            task = Task(
                project_id=project.id,
                name=planned.name,
                description=planned.description,
                role_required=planned.role,
                priority=planned.priority,
                complexity=planned.complexity,
                status=(
                    TaskStatus.READY.value if not planned.dependencies else TaskStatus.PLANNED.value
                ),
                acceptance_criteria=planned.acceptance_criteria,
            )
            self.db.add(task)
            self.db.flush()
            tasks[planned.id] = task

        for planned in plan.tasks:
            for dependency_id in planned.dependencies:
                dependency = tasks[dependency_id]
                self.db.add(
                    TaskDependency(task_id=tasks[planned.id].id, depends_on_task_id=dependency.id)
                )

        project.project_summary = plan.objective
        self.db.add(project)
        self.db.commit()
        for task in tasks.values():
            self.db.refresh(task)
        return list(tasks.values())
