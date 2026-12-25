"""ChiefOrchestrator uniting memory, graph, routing, workforce, verification, and proposals."""

from __future__ import annotations

import re
from collections.abc import Collection
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.dag_scheduler import DAGScheduler
from app.core.provider_registry import register_installed_agents
from app.database.models import Project, Task
from app.orchestration.context_packager import SeniorContextPackage, SeniorContextPackager
from app.orchestration.contract import Plane, contract_of
from app.orchestration.intent import ObjectiveKind, classify_objective
from app.orchestration.optimizer import ResourceOptimizer
from app.orchestration.reasoning import ReasoningProfile, resolve_reasoning_profile
from app.orchestration.roles import (
    AllocationDecision,
    IntelligentTaskAllocator,
    TaskClassification,
)
from app.orchestration.subject import begins_from_nothing, is_code_work, is_small
from app.routing.coding_agent_router import (
    CodingAgentRoutePlan,
    CodingAgentRouter,
    CodingTaskRequirement,
)
from app.routing.senior_pool import SeniorPool
from app.services.project_service import canonical_project_root, ensure_project
from app.workforce.manager import WorkforceManager
from app.workforce.permissions import PermissionGuard, PermissionMode
from app.workforce.workflows import WorkflowEngine


class OrchestrationPlanSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    objective: str
    workflow_id: str
    reasoning_profile: ReasoningProfile
    permission_mode: PermissionMode
    allocation: AllocationDecision
    context_package: SeniorContextPackage
    task_ids: list[str] = Field(default_factory=list)
    requires_approval_before_apply: bool = True
    notes: list[str] = Field(default_factory=list)


_WORKFLOW_BY_KIND: dict[ObjectiveKind, str] = {
    ObjectiveKind.BUG: "bug_investigation_repair",
    ObjectiveKind.REFACTOR: "large_refactoring",
    ObjectiveKind.TESTS: "test_generation_coverage",
    ObjectiveKind.DOCS: "documentation_generation",
    ObjectiveKind.RELEASE: "release_preparation",
    ObjectiveKind.RESEARCH: "architecture_research_design",
    ObjectiveKind.FEATURE: "feature_development",
    ObjectiveKind.QUESTION: "code_question",
    ObjectiveKind.REVIEW: "code_review",
}

_CLASSIFICATION_BY_KIND: dict[ObjectiveKind, dict[str, Any]] = {
    ObjectiveKind.RESEARCH: {
        "task_type": "simple_research",
        "acceptance_criteria": ["sources_cited"],
    },
    ObjectiveKind.QUESTION: {
        "task_type": "code_explanation",
        "acceptance_criteria": ["question_answered"],
    },
    ObjectiveKind.REVIEW: {
        "task_type": "code_review",
        "acceptance_criteria": ["findings_listed"],
    },
    ObjectiveKind.DOCS: {
        "task_type": "doc_summary",
        "acceptance_criteria": ["accurate_summary"],
    },
    ObjectiveKind.TESTS: {
        "task_type": "test_generation",
        "complexity": "medium",
        "acceptance_criteria": ["pytest_executed"],
    },
}


_GENERAL_BY_KIND = {
    ObjectiveKind.QUESTION: "general_question",
    ObjectiveKind.REVIEW: "general_review",
    # "Which laptop is best?" is no question of software architecture.
    ObjectiveKind.RESEARCH: "general_question",
}


def _select_workflow_id(objective: str, root: Path | None = None) -> str:
    """The way for program code, or the general way for everything else."""
    intent = classify_objective(objective)
    if root is not None and not is_code_work(objective, root):
        if not intent.changes_code and intent.kind in _GENERAL_BY_KIND:
            return _GENERAL_BY_KIND[intent.kind]
        if not intent.changes_code and intent.kind is ObjectiveKind.SECURITY:
            return "general_review"
        if intent.changes_code:
            return "small_task" if is_small(objective, root) else "general_task"
    if intent.kind is ObjectiveKind.SECURITY:
        return "security_remediation" if intent.changes_code else "security_review"
    if intent.kind is ObjectiveKind.FEATURE and intent.changes_code:
        # Nothing is there to map, and the plan of the general way shows the lead all there is
        # without opening a file. It cost a senior half as much for the same new program.
        if root is not None and begins_from_nothing(root):
            return "general_task"
    return _WORKFLOW_BY_KIND[intent.kind]


def _classify_objective(objective: str) -> TaskClassification:
    intent = classify_objective(objective)
    if intent.kind is ObjectiveKind.SECURITY:
        return TaskClassification(
            task_type="security_implementation",
            complexity="high",
            risk="high",
            requires_file_mutation=True,
            acceptance_criteria=["tests_passed", "independent_security_review"],
        )
    if intent.kind in _CLASSIFICATION_BY_KIND:
        return TaskClassification(**_CLASSIFICATION_BY_KIND[intent.kind])
    if re.search(r"\b(architecture|architect|design)\b", objective, re.I):
        return TaskClassification(
            task_type="architecture",
            complexity="high",
            risk="medium",
            acceptance_criteria=["tradeoffs_documented"],
        )
    return TaskClassification(
        task_type="implementation",
        complexity="medium",
        risk="medium",
        requires_file_mutation=True,
        acceptance_criteria=["tests_passed", "diff_reviewed"],
    )


class ChiefOrchestrator:
    """Deterministic Python control plane coordinating AgentOS services (never calls own MCP)."""

    def __init__(
        self,
        db: Session,
        *,
        project_root: str | Path | None = None,
        permission_mode: PermissionMode = PermissionMode.ASK,
        reasoning_profile: ReasoningProfile = ReasoningProfile.BALANCED,
    ) -> None:
        self.db = db
        self.project_root = canonical_project_root(project_root or Path.cwd())
        self.permission_guard = PermissionGuard(permission_mode)
        self.reasoning_profile = reasoning_profile
        self.allocator = IntelligentTaskAllocator()
        self.packager = SeniorContextPackager()
        self.optimizer = ResourceOptimizer()
        self.workforce = WorkforceManager(db, permission_guard=self.permission_guard)
        self.workflows = WorkflowEngine(db, project_root=self.project_root)

    def ensure_project(self, objective: str = "") -> Project:
        return ensure_project(self.db, self.project_root, objective)

    def plan_objective(
        self,
        objective: str,
        *,
        workflow_id: str | None = None,
        explicit_maximum_opt_in: bool = False,
        force_new: bool = False,
        extra_context: dict[str, str] | None = None,
    ) -> OrchestrationPlanSummary:
        project = self.ensure_project(objective)
        profile_spec = resolve_reasoning_profile(
            self.reasoning_profile,
            explicit_maximum_opt_in=explicit_maximum_opt_in,
        )
        classification = _classify_objective(objective)
        allocation = self.allocator.allocate(classification, profile=profile_spec.profile)
        selected_wf = workflow_id or _select_workflow_id(objective, self.project_root)
        tasks = self.workflows.instantiate_workflow(
            project.id, selected_wf, objective, force_new=force_new
        )

        sections: dict[str, str] = {
            "task_spec": objective,
            "acceptance_criteria": "\n".join(f"- {c}" for c in classification.acceptance_criteria),
            "memory_rules": (
                f"FREE_ONLY=enforced; permission_mode={self.permission_guard.mode.value}"
            ),
        }
        if extra_context:
            sections.update(extra_context)
        context_pkg = self.packager.package(
            sections,
            token_budget=profile_spec.context_token_budget,
            provenance={"project_id": project.id, "workflow_id": selected_wf},
        )
        notes = [
            f"Selected workflow '{selected_wf}' with {len(tasks)} persisted DAG tasks."
            if not self.workflows.reused_existing
            else "This objective is already in progress; showing its existing tasks.",
            f"Primary role: {allocation.role.value} ({allocation.tier}).",
            "Integration always requires explicit diff-hash-bound approval.",
        ]
        return OrchestrationPlanSummary(
            project_id=project.id,
            objective=objective,
            workflow_id=selected_wf,
            reasoning_profile=profile_spec.profile,
            permission_mode=self.permission_guard.mode,
            allocation=allocation,
            context_package=context_pkg,
            task_ids=[t.id for t in tasks],
            requires_approval_before_apply=True,
            notes=notes,
        )

    # -- supervising -----------------------------------------------------------------------

    def steps_beside(self, task: Task) -> list[Task]:
        """Ready steps of the same objective that only read, so they cannot disturb each other."""
        ready = DAGScheduler(self.db).get_ready_tasks(task.project_id)
        beside = [
            step
            for step in ready
            if step.parent_task_id == task.parent_task_id
            and contract_of(step).plane is not Plane.SENIOR
            and contract_of(step).can_run_beside_others
        ]
        return beside or [task]

    def choose_senior(
        self,
        task: Task,
        installed: Collection[str],
        *,
        named: str | None = None,
        tried: Collection[str] = (),
        made_by: str | None = None,
    ) -> CodingAgentRoutePlan:
        """Let the senior router choose. An agent that the person named is only recorded."""
        contract = contract_of(task)
        allowed = {named} if named is not None else set(installed)
        register_installed_agents(self.db, allowed)
        if named is not None:
            SeniorPool(self.db).mark_working(named, "you asked for it again")
        return CodingAgentRouter(self.db).route(
            task,
            requirement=CodingTaskRequirement(
                requires_file_write=contract.writes_files,
                permission_mode=self.permission_guard.mode.value,
            ),
            allowed_provider_types=allowed,
            exclude=tried,
            made_by=made_by,
        )

    def note_senior_turn(self, decision_id: str | None, **facts: object) -> None:
        CodingAgentRouter(self.db).note_outcome(decision_id, **facts)

    def summarize_workspace(self, project_id: str | None = None) -> dict[str, Any]:
        project = (
            self.db.get(Project, project_id) if project_id else self.ensure_project()
        )
        if project is None:
            return {"workers": [], "workflows": len(self.workflows.list_workflows())}
        collected = self.workforce.collect_results(project.id)
        return {
            "project_id": project.id,
            "project_name": project.name,
            "permission_mode": self.permission_guard.mode.value,
            "reasoning_profile": self.reasoning_profile.value,
            "active_workers": len(
                [w for w in collected["workers"] if w["status"] in {"assigned", "running"}]
            ),
            "total_workers": len(collected["workers"]),
            "workflows_available": len(self.workflows.list_workflows()),
            "artifacts": len(collected["artifacts"]),
            "workspaces": len(collected["workspaces"]),
        }
