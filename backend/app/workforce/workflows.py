"""Reusable WorkflowEngine layered directly on SQLite Tasks & TaskDependencies."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.alone import alone
from app.core.dag_scheduler import OBJECTIVE_ROLE, DAGScheduler
from app.core.task_state import transition_task
from app.database.models import Task, TaskDependency, TaskStatus
from app.observability.logger import log_event
from app.orchestration.contract import READING_WORKERS, make_contract, store_contract
from app.orchestration.roles import allocate_plane
from app.orchestration.subject import looks_up, mentions_code
from app.paths import resolve_project_state_dir
from app.services.project_service import (
    canonical_project_root,
    ensure_project,
    find_project,
)
from app.workforce.manager import WorkforceRole

# When a step is done, in words that fit it. The conditions of a whole workflow, such as a
# finished review, would tell a planner to wait for something that comes later.
DONE_WHEN = {
    "code_analysis_worker": ["Every file and name you mention exists in this project."],
    "research_analyst": ["Every claim names the source it is from."],
    "general_inference_worker": ["The question is answered."],
    "senior_architect": ["The plan names the files to change, the risks and how to test it."],
    "backend_developer": [
        "The change does what the objective asks.",
        "Behaviour that the objective does not mention stays the same.",
    ],
    "test_engineer": ["The tests fail without the change and pass with it."],
    "documentation_writer": ["The text describes what the code really does."],
    "devops_engineer": ["Every check was really run, and its result is reported."],
    "code_reviewer": ["Every problem is listed with its file, or there is a clear 'none found'."],
    "security_reviewer": [
        "Every weakness is listed with its file and how it could be used, or there is a clear "
        "'none found'."
    ],
}
DONE_WHEN["maker"] = [
    "The result is what the person asked for, complete and ready to use.",
    "Every claim comes from the request or from the files of the project.",
]
DONE_WHEN["frontend_developer"] = DONE_WHEN["database_engineer"] = DONE_WHEN["backend_developer"]


class WorkflowStepSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: str
    name: str
    description: str
    role: WorkforceRole
    required_capabilities: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    parallel_group: str | None = None
    write_paths: list[str] = Field(default_factory=list)
    complexity: Literal["low", "medium", "high"] = "medium"


class WorkflowTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    trigger: str
    input_schema: dict[str, str] = Field(default_factory=dict)
    plan_summary: str
    steps: list[WorkflowStepSpec]
    approval_points: list[str] = Field(default_factory=list)
    verification_checks: list[str] = Field(default_factory=list)
    completion_conditions: list[str] = Field(default_factory=list)
    recovery_policy: str = "checkpoint_and_escalate_to_senior"
    custom: bool = False


_LOOK = WorkflowStepSpec(
    step_id="look",
    name="Look at What Is There",
    description=(
        "List the facts, rules and examples in the files that matter for the task, each with its "
        "file. Do not do the task."
    ),
    role=WorkforceRole.GENERAL_INFERENCE_WORKER,
)
_PLAN = WorkflowStepSpec(
    step_id="plan",
    name="Plan",
    description="Decide what the result is, its parts, and what done means.",
    role=WorkforceRole.SENIOR_ARCHITECT,
    required_capabilities=["read", "reasoning"],
    depends_on=["look"],
)
_MAKE = WorkflowStepSpec(
    step_id="make",
    name="Make It",
    description="Make the result.",
    role=WorkforceRole.MAKER,
    required_capabilities=["file_write"],
    depends_on=["look"],
)


def general_workflows() -> list[WorkflowTemplate]:
    """One way for any task. How wide it goes is decided for each one, by its lead and AgentOS."""
    return [
        WorkflowTemplate(
            id="general_task",
            name="Task",
            trigger="Any work that is not program code, or that ends in a file",
            input_schema={"objective": "str"},
            plan_summary="A senior leads, free models make the parts, the senior judges.",
            steps=[
                _LOOK,
                _PLAN,
                _MAKE.model_copy(update={"depends_on": ["plan"]}),
            ],
            approval_points=["integration_apply"],
            completion_conditions=["conditions_met", "proposal_ready"],
        ),
        WorkflowTemplate(
            id="small_task",
            name="Small Task",
            trigger="One short result",
            input_schema={"objective": "str"},
            plan_summary="Free models make it, a senior judges.",
            steps=[_LOOK, _MAKE],
            approval_points=["integration_apply"],
            completion_conditions=["conditions_met", "proposal_ready"],
        ),
        WorkflowTemplate(
            id="general_question",
            name="Question",
            trigger="Anything that only needs an answer",
            input_schema={"objective": "str"},
            plan_summary="An answer. Nothing changes.",
            steps=[
                WorkflowStepSpec(
                    step_id="answer",
                    name="Answer",
                    description="Answer the question. Use the project's files where they help.",
                    role=WorkforceRole.GENERAL_INFERENCE_WORKER,
                ),
            ],
            completion_conditions=["question_answered"],
        ),
        WorkflowTemplate(
            id="general_review",
            name="Review",
            trigger="Look at something that exists and say what could be better",
            input_schema={"objective": "str"},
            plan_summary="One senior review. Nothing changes.",
            steps=[
                WorkflowStepSpec(
                    step_id="review",
                    name="Review",
                    description="List what is wrong or weak in it, most important first.",
                    role=WorkforceRole.CODE_REVIEWER,
                ),
            ],
            completion_conditions=["findings_listed"],
        ),
    ]


def builtin_workflows() -> list[WorkflowTemplate]:
    return [
        *general_workflows(),
        WorkflowTemplate(
            id="code_question",
            name="Question About the Code",
            trigger="Explain how something works",
            input_schema={"objective": "str"},
            plan_summary="Answer from the project's files. Nothing changes.",
            steps=[
                WorkflowStepSpec(
                    step_id="answer",
                    name="Answer",
                    description="Answer the question from the project's files.",
                    role=WorkforceRole.CODE_ANALYSIS_WORKER,
                ),
            ],
            completion_conditions=["question_answered"],
        ),
        WorkflowTemplate(
            id="code_review",
            name="Code Review",
            trigger="Review existing code or a commit",
            input_schema={"objective": "str"},
            plan_summary="One senior review. Nothing changes.",
            steps=[
                WorkflowStepSpec(
                    step_id="review",
                    name="Review",
                    description="Review the code and list problems, most serious first.",
                    role=WorkforceRole.CODE_REVIEWER,
                ),
            ],
            completion_conditions=["findings_listed"],
        ),
        WorkflowTemplate(
            id="feature_development",
            name="Feature Development",
            trigger="Build or add a new feature",
            input_schema={"objective": "str"},
            plan_summary="Design, implement, test, document, review, and propose integration.",
            steps=[
                WorkflowStepSpec(
                    step_id="map",
                    name="Map the Code",
                    description=(
                        "Name the files, functions and callers that this touches, and what could "
                        "break."
                    ),
                    role=WorkforceRole.CODE_ANALYSIS_WORKER,
                    parallel_group="gather",
                ),
                WorkflowStepSpec(
                    step_id="ideas",
                    name="List Edge Cases",
                    description=(
                        "List the edge cases and errors to handle, and a test for each."
                    ),
                    role=WorkforceRole.CODE_ANALYSIS_WORKER,
                    parallel_group="gather",
                ),
                WorkflowStepSpec(
                    step_id="design",
                    name="Architecture & Plan",
                    description="Plan the smallest change: what to change where, and why.",
                    role=WorkforceRole.SENIOR_ARCHITECT,
                    required_capabilities=["read", "reasoning"],
                    depends_on=["map"],
                ),
                WorkflowStepSpec(
                    step_id="impl",
                    name="Implement Feature",
                    description="Write the code for the plan.",
                    role=WorkforceRole.BACKEND_DEVELOPER,
                    required_capabilities=["file_write"],
                    depends_on=["design", "ideas"],
                ),
                WorkflowStepSpec(
                    step_id="tests",
                    name="Generate & Verify Tests",
                    description="Create focused unit tests for the new feature.",
                    role=WorkforceRole.TEST_ENGINEER,
                    depends_on=["impl"],
                    parallel_group="qa",
                ),
                WorkflowStepSpec(
                    step_id="docs",
                    name="Update Documentation",
                    description="Document usage and API changes.",
                    role=WorkforceRole.DOCUMENTATION_WRITER,
                    depends_on=["impl"],
                    parallel_group="qa",
                ),
                WorkflowStepSpec(
                    step_id="review",
                    name="Independent Code Review",
                    description="Review final diff and verification output.",
                    role=WorkforceRole.CODE_REVIEWER,
                    depends_on=["tests", "docs"],
                ),
            ],
            approval_points=["integration_apply"],
            verification_checks=["ruff", "pytest"],
            completion_conditions=["tests_passed", "review_complete", "proposal_ready"],
        ),
        WorkflowTemplate(
            id="bug_investigation_repair",
            name="Bug Investigation and Repair",
            trigger="Investigate and fix a defect",
            input_schema={"objective": "str"},
            plan_summary="Reproduce root cause, patch safely, verify regression test, review.",
            steps=[
                WorkflowStepSpec(
                    step_id="analyze",
                    name="Root Cause Analysis",
                    description="Find the cause: which code is wrong, and who calls it.",
                    role=WorkforceRole.CODE_ANALYSIS_WORKER,
                    parallel_group="gather",
                ),
                WorkflowStepSpec(
                    step_id="reproduce",
                    name="Describe the Reproduction",
                    description=(
                        "Describe the shortest way to reproduce the problem, and the test that "
                        "would show it."
                    ),
                    role=WorkforceRole.CODE_ANALYSIS_WORKER,
                    parallel_group="gather",
                ),
                WorkflowStepSpec(
                    step_id="fix",
                    name="Apply Minimal Fix",
                    description="Fix the cause with the smallest change.",
                    role=WorkforceRole.BACKEND_DEVELOPER,
                    required_capabilities=["file_write"],
                    depends_on=["analyze", "reproduce"],
                ),
                WorkflowStepSpec(
                    step_id="verify",
                    name="Regression Test",
                    description="Add regression test and run pytest.",
                    role=WorkforceRole.TEST_ENGINEER,
                    depends_on=["fix"],
                ),
            ],
            approval_points=["integration_apply"],
            verification_checks=["ruff", "pytest"],
            completion_conditions=["reproduction_fixed", "regression_test_green"],
        ),
        WorkflowTemplate(
            id="architecture_research_design",
            name="Architecture Research and Design",
            trigger="Research options and design architecture",
            input_schema={"objective": "str"},
            plan_summary="Multi-source research, graph audit, ADR draft, independent review.",
            steps=[
                WorkflowStepSpec(
                    step_id="research",
                    name="Research Options",
                    description="Compare the options and name the source of each claim.",
                    role=WorkforceRole.RESEARCH_ANALYST,
                    parallel_group="gather",
                ),
                WorkflowStepSpec(
                    step_id="audit",
                    name="Codebase Audit",
                    description="Describe how the project does this today, and what depends on it.",
                    role=WorkforceRole.CODE_ANALYSIS_WORKER,
                    parallel_group="gather",
                ),
                WorkflowStepSpec(
                    step_id="design",
                    name="Architecture Proposal",
                    description="Recommend a design and say what it costs.",
                    role=WorkforceRole.SENIOR_ARCHITECT,
                    depends_on=["research", "audit"],
                ),
            ],
            approval_points=["design_approval"],
            verification_checks=["evidence_cited"],
            completion_conditions=["adr_drafted", "tradeoffs_documented"],
        ),
        WorkflowTemplate(
            id="large_refactoring",
            name="Large Refactoring",
            trigger="Refactor multi-module subsystem safely",
            input_schema={"objective": "str"},
            plan_summary="Map dependencies, sequence non-overlapping edits, verify, review.",
            steps=[
                WorkflowStepSpec(
                    step_id="map",
                    name="Dependency Map",
                    description="List which files and functions depend on what will change.",
                    role=WorkforceRole.CODE_ANALYSIS_WORKER,
                    parallel_group="gather",
                ),
                WorkflowStepSpec(
                    step_id="keep",
                    name="List Behaviour to Keep",
                    description=(
                        "List what other code relies on and must not change, and the tests that "
                        "cover it."
                    ),
                    role=WorkforceRole.CODE_ANALYSIS_WORKER,
                    parallel_group="gather",
                ),
                WorkflowStepSpec(
                    step_id="refactor",
                    name="Incremental Refactor",
                    description="Refactor in small steps without changing what the code does.",
                    role=WorkforceRole.BACKEND_DEVELOPER,
                    required_capabilities=["file_write"],
                    depends_on=["map", "keep"],
                    complexity="high",
                ),
                WorkflowStepSpec(
                    step_id="review",
                    name="Review & Regression Check",
                    description="Check the change, and that all else behaves as before.",
                    role=WorkforceRole.CODE_REVIEWER,
                    depends_on=["refactor"],
                ),
            ],
            approval_points=["integration_apply"],
            verification_checks=["ruff", "pytest"],
            completion_conditions=["zero_regressions", "review_complete"],
        ),
        WorkflowTemplate(
            id="test_generation_coverage",
            name="Test Generation and Coverage Improvement",
            trigger="Add unit/integration tests and improve coverage",
            input_schema={"objective": "str"},
            plan_summary="Identify untested paths, draft tests, execute real pytest verification.",
            steps=[
                WorkflowStepSpec(
                    step_id="gaps",
                    name="Identify Coverage Gaps",
                    description="List the functions and cases that no test covers.",
                    role=WorkforceRole.CODE_ANALYSIS_WORKER,
                ),
                WorkflowStepSpec(
                    step_id="draft",
                    name="Generate Tests",
                    description="Propose focused unit and edge-case tests.",
                    role=WorkforceRole.TEST_ENGINEER,
                    depends_on=["gaps"],
                ),
                WorkflowStepSpec(
                    step_id="review",
                    name="Verify & Review Tests",
                    description="Confirm tests actually run and assert real behavior.",
                    role=WorkforceRole.CODE_REVIEWER,
                    depends_on=["draft"],
                ),
            ],
            approval_points=["integration_apply"],
            verification_checks=["pytest"],
            completion_conditions=["new_tests_pass"],
        ),
        WorkflowTemplate(
            id="security_review",
            name="Security Review",
            trigger="Audit security boundaries and secrets handling",
            input_schema={"objective": "str"},
            plan_summary="Static analysis, independent security review, remediation brief.",
            steps=[
                WorkflowStepSpec(
                    step_id="scan",
                    name="Security Surface Scan",
                    description="Check paths, secrets, SSRF, and policy guards.",
                    role=WorkforceRole.CODE_ANALYSIS_WORKER,
                ),
                WorkflowStepSpec(
                    step_id="audit",
                    name="Senior Security Review",
                    description="Assess threat model and concrete findings.",
                    role=WorkforceRole.SECURITY_REVIEWER,
                    depends_on=["scan"],
                ),
            ],
            approval_points=["remediation_approval"],
            verification_checks=["ruff", "security_checks"],
            completion_conditions=["findings_reported"],
        ),
        WorkflowTemplate(
            id="security_remediation",
            name="Security Remediation",
            trigger="Implement or fix security-sensitive behavior",
            input_schema={"objective": "str"},
            plan_summary="Threat-model, implement narrowly, review before merging, test abuse.",
            steps=[
                WorkflowStepSpec(
                    step_id="threat_model",
                    name="Threat Model & Plan",
                    description="Identify trust boundaries, abuse cases, and the smallest fix.",
                    role=WorkforceRole.SENIOR_ARCHITECT,
                    required_capabilities=["read", "reasoning"],
                ),
                WorkflowStepSpec(
                    step_id="impl",
                    name="Implement Security Change",
                    description="Write the smallest change that closes the weakness.",
                    role=WorkforceRole.BACKEND_DEVELOPER,
                    required_capabilities=["file_write"],
                    depends_on=["threat_model"],
                ),
                WorkflowStepSpec(
                    step_id="review",
                    name="Independent Security Review",
                    description="Try to defeat the change before it is merged; name what is left.",
                    role=WorkforceRole.SECURITY_REVIEWER,
                    depends_on=["impl"],
                ),
                WorkflowStepSpec(
                    step_id="tests",
                    name="Abuse-Case Tests",
                    description="Add tests proving the attack fails and normal use still works.",
                    role=WorkforceRole.TEST_ENGINEER,
                    depends_on=["impl"],
                ),
            ],
            approval_points=["integration_apply"],
            verification_checks=["ruff", "pytest", "security_checks"],
            completion_conditions=["tests_passed", "independent_security_review"],
        ),
        WorkflowTemplate(
            id="documentation_generation",
            name="Documentation Generation",
            trigger="Create or update technical documentation",
            input_schema={"objective": "str"},
            plan_summary="Gather graph context, draft accurate docs, review against code.",
            steps=[
                WorkflowStepSpec(
                    step_id="gather",
                    name="Extract Interfaces",
                    description="List the functions, options and formats a reader needs to know.",
                    role=WorkforceRole.CODE_ANALYSIS_WORKER,
                ),
                WorkflowStepSpec(
                    step_id="write",
                    name="Draft Documentation",
                    description="Generate concise, accurate Markdown documentation.",
                    role=WorkforceRole.DOCUMENTATION_WRITER,
                    depends_on=["gather"],
                ),
            ],
            approval_points=["integration_apply"],
            verification_checks=["links_checked"],
            completion_conditions=["docs_reviewed"],
        ),
        WorkflowTemplate(
            id="release_preparation",
            name="Release Preparation",
            trigger="Prepare release verification, changelog, and checklist",
            input_schema={"objective": "str"},
            plan_summary="Verify tests/lint, summarize changes, prepare release approval.",
            steps=[
                WorkflowStepSpec(
                    step_id="verify",
                    name="Full Verification",
                    description="Verify lint, tests, and wheel packaging.",
                    role=WorkforceRole.DEVOPS_ENGINEER,
                    parallel_group="prep",
                ),
                WorkflowStepSpec(
                    step_id="notes",
                    name="Draft Release Notes",
                    description="Summarize diffs and accepted proposals.",
                    role=WorkforceRole.DOCUMENTATION_WRITER,
                    parallel_group="prep",
                ),
                WorkflowStepSpec(
                    step_id="signoff",
                    name="Release Review",
                    description="Final readiness check prior to approval.",
                    role=WorkforceRole.CODE_REVIEWER,
                    depends_on=["verify", "notes"],
                ),
            ],
            approval_points=["release_approval"],
            verification_checks=["ruff", "pytest", "wheel_build"],
            completion_conditions=["all_checks_green", "user_approved"],
        ),
    ]


def _judged_by_a_senior(template: WorkflowTemplate) -> set[str]:
    """The steps whose result goes straight to a step that a senior agent does."""
    return {
        name
        for step in template.steps
        if step.role.value not in READING_WORKERS
        for name in step.depends_on
    }


CHANGING_ROLES = frozenset(
    {"backend_developer", "frontend_developer", "database_engineer", "maker"}
)
# For work of any kind. The others are for program code.
GENERAL_WORKFLOWS = frozenset({"general_task", "small_task", "general_question", "general_review"})


def plan_first(db: Session, look: Task) -> Task | None:
    """Put a plan of a senior between ``look`` and the making. Returns the new step.

    The request looked like one short text, and whoever read it found more than one result. One
    plan too many costs a little quota. One too few loses a result, and nobody notices (F-350).
    """
    if look.parent_task_id is None:
        return None
    objective = look.description.rpartition("\nObjective:")[2].strip()
    with alone(db):  # Another window could begin with the making right now.
        steps = (
            db.query(Task)
            .filter(Task.parent_task_id == look.parent_task_id)
            .populate_existing()
            .all()
        )
        make = next((s for s in steps if s.role_required == WorkforceRole.MAKER.value), None)
        planned = any(s.role_required == WorkforceRole.SENIOR_ARCHITECT.value for s in steps)
        waiting = {TaskStatus.PLANNED.value, TaskStatus.READY.value}
        if make is None or planned or make.status not in waiting:
            return None
        plan = Task(
            project_id=look.project_id,
            parent_task_id=look.parent_task_id,
            name=f"[general_task:{_PLAN.step_id}] {_PLAN.name}",
            description=f"{_PLAN.description}\nObjective: {objective}",
            role_required=_PLAN.role.value,
            status=TaskStatus.PLANNED.value,
            acceptance_criteria=[],
        )
        db.add(plan)
        db.flush()
        contract = make_contract(
            role=plan.role_required,
            text=f"{plan.name}\n{plan.description}",
            complexity=_PLAN.complexity,
            capabilities=_PLAN.required_capabilities,
            about_code=mentions_code(objective),
        )
        store_contract(db, plan, allocate_plane(contract))
        for row in db.query(TaskDependency).filter_by(
            task_id=make.id, depends_on_task_id=look.id
        ):
            row.depends_on_task_id = plan.id
        db.add(
            TaskDependency(
                task_id=plan.id, depends_on_task_id=look.id, dependency_type="workflow_step"
            )
        )
        if make.status == TaskStatus.READY.value:
            transition_task(make.status, TaskStatus.PLANNED)
            make.status = TaskStatus.PLANNED.value
    return plan


class WorkflowEngine:
    """Manages built-in and approved custom workflows on top of the existing SQLite DAG."""

    def __init__(self, db: Session, project_root: str | Path | None = None) -> None:
        self.db = db
        self.project_root = canonical_project_root(project_root) if project_root else None
        self._templates: dict[str, WorkflowTemplate] = {
            wf.id: wf for wf in builtin_workflows()
        }
        self.reused_existing = False
        self._load_custom_workflows()

    def _workflows_dir(self, *, create: bool = False) -> Path | None:
        """Saved workflows are AgentOS state, so they live outside the user's repository."""
        if self.project_root is None:
            return None
        project = (
            ensure_project(self.db, self.project_root)
            if create
            else find_project(self.db, self.project_root)
        )
        if project is None:
            return None
        directory = resolve_project_state_dir(project.id, create=create) / "workflows"
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        return directory

    def _load_custom_workflows(self) -> None:
        wdir = self._workflows_dir()
        if wdir is None or not wdir.is_dir():
            return
        builtin = set(self._templates)
        for file in sorted(wdir.glob("*.json")):
            try:
                tpl = WorkflowTemplate.model_validate_json(file.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                log_event(
                    "custom_workflow_unreadable",
                    level="WARNING",
                    component="workflows",
                    fields={"file": file.name, "error": type(exc).__name__},
                )
                continue
            if tpl.id not in builtin:
                self._templates[tpl.id] = tpl.model_copy(update={"custom": True})

    def list_workflows(self) -> list[WorkflowTemplate]:
        return sorted(self._templates.values(), key=lambda w: (w.custom, w.id))

    def get_workflow(self, workflow_id: str) -> WorkflowTemplate | None:
        return self._templates.get(workflow_id)

    def propose_custom_workflow(self, natural_language_spec: str) -> WorkflowTemplate:
        """Build an inspectable custom workflow proposal without saving it yet."""
        clean = natural_language_spec.strip()
        slug = re.sub(r"[^a-z0-9]+", "_", clean.lower()).strip("_")[:32] or "custom_workflow"
        return WorkflowTemplate(
            id=f"custom_{slug}",
            name=clean[:48].title() or "Custom Workflow",
            trigger=clean,
            input_schema={"objective": "str"},
            plan_summary=f"Custom DAG proposed from: {clean}",
            steps=[
                WorkflowStepSpec(
                    step_id="analyze",
                    name="Analyze Request",
                    description=f"Inspect context for: {clean}",
                    role=WorkforceRole.CODE_ANALYSIS_WORKER,
                ),
                WorkflowStepSpec(
                    step_id="execute",
                    name="Execute Work",
                    description=f"Carry out primary task: {clean}",
                    role=WorkforceRole.BACKEND_DEVELOPER,
                    depends_on=["analyze"],
                ),
                WorkflowStepSpec(
                    step_id="review",
                    name="Review & Verify",
                    description="Validate output and tests before integration.",
                    role=WorkforceRole.CODE_REVIEWER,
                    depends_on=["execute"],
                ),
            ],
            approval_points=["save_workflow", "integration_apply"],
            verification_checks=["ruff", "pytest"],
            completion_conditions=["verified_and_approved"],
            custom=True,
        )

    def save_custom_workflow(
        self,
        template: WorkflowTemplate,
        *,
        approved: bool = False,
    ) -> Path | None:
        if not approved:
            raise PermissionError("Explicit user approval is required before saving a workflow.")
        existing = self._templates.get(template.id)
        if existing is not None and not existing.custom:
            raise ValueError(f"'{template.id}' is a built-in workflow and cannot be replaced.")
        if not re.fullmatch(r"[a-z0-9_]{1,64}", template.id):
            raise ValueError("A workflow ID may only use a-z, 0-9 and _.")
        saved = template.model_copy(update={"custom": True})
        self._templates[template.id] = saved
        wdir = self._workflows_dir(create=True)
        if wdir is None:
            return None
        path = wdir / f"{template.id}.json"
        fd, temporary = tempfile.mkstemp(dir=wdir, prefix=".workflow-")
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(saved.model_dump_json(indent=2) + "\n")
        os.replace(temporary, path)
        return path

    def _active_run(self, project_id: str, workflow_id: str, objective: str) -> list[Task]:
        """Return the tasks of an unfinished run of the same workflow and objective."""
        root = (
            self.db.query(Task)
            .filter(
                Task.project_id == project_id,
                Task.role_required == OBJECTIVE_ROLE,
                Task.name == f"[{workflow_id}] Objective",
                Task.description == objective,
                Task.status.notin_((TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value)),
            )
            .order_by(Task.created_at.desc())
            .first()
        )
        if root is None:
            return []
        children = (
            self.db.query(Task)
            .filter(Task.parent_task_id == root.id)
            .order_by(Task.created_at.asc())
            .all()
        )
        finished = {TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value}
        return children if any(task.status not in finished for task in children) else []

    def sync_objective(self, task: Task) -> Task | None:
        """Close the objective once every step is finished."""
        root = self.db.get(Task, task.parent_task_id) if task.parent_task_id else None
        if root is None or root.role_required != OBJECTIVE_ROLE:
            return None
        steps = self.db.query(Task.status).filter(Task.parent_task_id == root.id).all()
        states = {status for (status,) in steps}
        finished = states <= {TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value}
        # Without its change, the objective was not reached, even if the analysis was done.
        dropped = finished and any(
            step.status == TaskStatus.CANCELLED.value and step.role_required in CHANGING_ROLES
            for step in self.db.query(Task).filter(Task.parent_task_id == root.id)
        )
        if dropped or states <= {TaskStatus.CANCELLED.value}:
            path = [TaskStatus.CANCELLED]
        elif states <= {TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value}:
            path = [
                TaskStatus.READY,
                TaskStatus.QUEUED,
                TaskStatus.ASSIGNED,
                TaskStatus.STARTING,
                TaskStatus.RUNNING,
                TaskStatus.COMPLETED,
            ]
        else:
            return root
        if root.status == TaskStatus.PLANNED.value:
            for step in path:
                transition_task(root.status, step)
                root.status = step.value
            self.db.commit()
        return root

    def instantiate_workflow(
        self,
        project_id: str,
        workflow_id: str,
        objective: str,
        *,
        force_new: bool = False,
    ) -> list[Task]:
        """Create the tasks for one run, under a root task that stands for the objective.

        Asking for the same thing again while it is still in progress returns the existing
        tasks and sets ``reused_existing``, so a repeated line never doubles the work.
        """
        tpl = self.get_workflow(workflow_id)
        if tpl is None:
            raise ValueError(f"Unknown workflow: {workflow_id}")
        objective = objective.strip()
        active = [] if force_new else self._active_run(project_id, tpl.id, objective)
        self.reused_existing = bool(active)
        if active:
            return active

        root = Task(
            project_id=project_id,
            name=f"[{tpl.id}] Objective",
            description=objective,
            role_required=OBJECTIVE_ROLE,
            status=TaskStatus.PLANNED.value,
            acceptance_criteria=list(tpl.completion_conditions),
        )
        self.db.add(root)
        self.db.flush()

        created: dict[str, Task] = {}
        tasks: list[Task] = []
        senior_later = _judged_by_a_senior(tpl)
        steps = [
            # Facts from the world outside come from a research step, with their sources.
            step.model_copy(update={"role": WorkforceRole.RESEARCH_ANALYST})
            if (step.step_id == "look" or tpl.id == "general_question") and looks_up(objective)
            else step
            for step in tpl.steps
        ]
        for step in steps:
            task = Task(
                project_id=project_id,
                parent_task_id=root.id,
                name=f"[{tpl.id}:{step.step_id}] {step.name}",
                description=f"{step.description}\nObjective: {objective}",
                role_required=step.role.value,
                status=TaskStatus.READY.value if not step.depends_on else TaskStatus.PLANNED.value,
                # These speak of code, tests and risks. The general way says itself what it needs.
                acceptance_criteria=[]
                if tpl.id in GENERAL_WORKFLOWS and step.role is not WorkforceRole.MAKER
                else list(DONE_WHEN.get(step.role.value, [])),
            )
            self.db.add(task)
            contract = make_contract(
                role=task.role_required,
                text=f"{task.name}\n{task.description}",
                complexity=step.complexity,
                capabilities=step.required_capabilities,
                write_paths=step.write_paths,
                parallel_group=step.parallel_group,
                acceptance_criteria=task.acceptance_criteria,
                judged_later=step.step_id in senior_later,
                about_code=tpl.id not in GENERAL_WORKFLOWS or mentions_code(objective),
            )
            store_contract(self.db, task, allocate_plane(contract))
            created[step.step_id] = task
            tasks.append(task)

        for step in tpl.steps:
            child = created[step.step_id]
            for dep_key in step.depends_on:
                if dep_key not in created:
                    raise ValueError(f"Step '{step.step_id}' depends on unknown step '{dep_key}'")
                self.db.add(
                    TaskDependency(
                        task_id=child.id,
                        depends_on_task_id=created[dep_key].id,
                        dependency_type="workflow_step",
                    )
                )
        self.db.commit()
        DAGScheduler(self.db).validate_project_graph(project_id)
        return tasks

    def cancel_workflow(self, task_ids: list[str]) -> int:
        cancelled = 0
        for tid in task_ids:
            task = self.db.get(Task, tid)
            if task and task.status not in {
                TaskStatus.COMPLETED.value,
                TaskStatus.CANCELLED.value,
                TaskStatus.FAILED.value,
            }:
                transition_task(task.status, TaskStatus.CANCELLED)
                task.status = TaskStatus.CANCELLED.value
                cancelled += 1
        self.db.commit()
        return cancelled

    def resume_workflow(self, task_ids: list[str]) -> list[str]:
        resumed: list[str] = []
        for tid in task_ids:
            task = self.db.get(Task, tid)
            if task and task.status == TaskStatus.PAUSED.value:
                transition_task(task.status, TaskStatus.READY)
                task.status = TaskStatus.READY.value
                resumed.append(tid)
        self.db.commit()
        return resumed

    def to_summary_dict(self, workflow_id: str) -> dict[str, Any]:
        tpl = self.get_workflow(workflow_id)
        if tpl is None:
            raise ValueError(f"Unknown workflow: {workflow_id}")
        return tpl.model_dump(mode="json")
