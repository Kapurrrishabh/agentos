"""Hierarchical 9-role delegation system and deterministic task allocator."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.inference.schemas.capability import PrivacyPolicy
from app.orchestration.contract import READING_WORKERS, Plane, TaskContract
from app.orchestration.reasoning import ReasoningProfile
from app.tools.schemas import ToolExecutionPath


class AgentRole(StrEnum):
    CHIEF_ORCHESTRATOR = "chief_orchestrator"
    SENIOR_ARCHITECT = "senior_architect"
    SENIOR_IMPLEMENTATION = "senior_implementation"
    SENIOR_REVIEWER = "senior_reviewer"
    RESEARCH_WORKER = "research_worker"
    CODE_ANALYSIS_WORKER = "code_analysis_worker"
    DOCUMENTATION_WORKER = "documentation_worker"
    TEST_GENERATION_WORKER = "test_generation_worker"
    GENERAL_INFERENCE_WORKER = "general_inference_worker"


class TaskClassification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_type: Literal[
        "simple_research",
        "code_explanation",
        "general_reasoning",
        "doc_summary",
        "test_generation",
        "implementation",
        "architecture",
        "security_implementation",
        "code_review",
        "mechanical_lookup",
    ]
    complexity: Literal["low", "medium", "high"] = "low"
    risk: Literal["low", "medium", "high"] = "low"
    expected_output: str = "text"
    required_capabilities: list[str] = Field(default_factory=list)
    required_tools: list[str] = Field(default_factory=list)
    context_requirement: Literal["small", "medium", "large"] = "small"
    privacy: PrivacyPolicy = PrivacyPolicy.LOCAL_PREFERRED
    acceptance_criteria: list[str] = Field(default_factory=list)
    requires_file_mutation: bool = False
    estimated_direct_senior_tokens: int = Field(default=2000, ge=0)
    estimated_delegation_overhead_tokens: int = Field(default=350, ge=0)


class AllocationDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: AgentRole
    tier: Literal["senior_coding_agent", "inference_worker", "deterministic_tool"]
    execution_path: ToolExecutionPath
    reasoning_profile: ReasoningProfile
    requires_external_verification: bool = False
    requires_independent_review: bool = False
    skip_delegation_reason: str | None = None
    rationale: str
    estimated_senior_tokens_saved: int = 0


class IntelligentTaskAllocator:
    """Routes tasks across deterministic tools, economical workers, and senior coding agents."""

    def allocate(
        self,
        task: TaskClassification,
        *,
        profile: ReasoningProfile = ReasoningProfile.BALANCED,
    ) -> AllocationDecision:
        # Never force delegation when orchestration overhead exceeds direct execution savings.
        if (
            task.task_type == "mechanical_lookup"
            and task.estimated_direct_senior_tokens <= task.estimated_delegation_overhead_tokens
        ):
            return AllocationDecision(
                role=AgentRole.CHIEF_ORCHESTRATOR,
                tier="deterministic_tool",
                execution_path=ToolExecutionPath.DETERMINISTIC_RETRIEVAL,
                reasoning_profile=profile,
                skip_delegation_reason="Orchestration overhead exceeds direct tool lookup cost.",
                rationale="Direct deterministic retrieval avoids unnecessary model calls.",
                estimated_senior_tokens_saved=task.estimated_direct_senior_tokens,
            )

        # Autonomous file mutation or high-risk security work ALWAYS goes to a senior coding agent.
        if task.requires_file_mutation or task.task_type in {
            "implementation",
            "security_implementation",
        }:
            is_sec = task.task_type == "security_implementation" or task.risk == "high"
            return AllocationDecision(
                role=AgentRole.SENIOR_IMPLEMENTATION,
                tier="senior_coding_agent",
                execution_path=ToolExecutionPath.NATIVE_TOOL_CALLING,
                reasoning_profile=ReasoningProfile.DEEP if is_sec else profile,
                requires_external_verification=True,
                requires_independent_review=is_sec or task.complexity == "high",
                rationale=(
                    "File mutation and complex/security implementation require a verified "
                    "senior coding agent plus independent VerificationRunner checks."
                ),
                estimated_senior_tokens_saved=0,
            )

        if task.task_type == "architecture":
            return AllocationDecision(
                role=AgentRole.SENIOR_ARCHITECT,
                tier="senior_coding_agent",
                execution_path=ToolExecutionPath.NATIVE_TOOL_CALLING,
                reasoning_profile=ReasoningProfile.DEEP
                if profile == ReasoningProfile.BALANCED
                else profile,
                requires_independent_review=True,
                rationale=(
                    "System architecture uses Senior Architect with bounded research workers "
                    "and independent review."
                ),
                estimated_senior_tokens_saved=max(
                    0,
                    task.estimated_direct_senior_tokens // 3
                    - task.estimated_delegation_overhead_tokens,
                ),
            )

        if task.task_type == "code_review":
            return AllocationDecision(
                role=AgentRole.SENIOR_REVIEWER,
                tier="senior_coding_agent",
                execution_path=ToolExecutionPath.DETERMINISTIC_RETRIEVAL,
                reasoning_profile=profile,
                requires_independent_review=True,
                rationale="Independent diff review assigned to Senior Reviewer role.",
                estimated_senior_tokens_saved=0,
            )

        if task.task_type == "simple_research":
            saved = max(
                0,
                task.estimated_direct_senior_tokens - task.estimated_delegation_overhead_tokens,
            )
            return AllocationDecision(
                role=AgentRole.RESEARCH_WORKER,
                tier="inference_worker",
                execution_path=ToolExecutionPath.DETERMINISTIC_RETRIEVAL,
                reasoning_profile=profile,
                rationale="Simple research routed to ToolBroker + economical Research Worker.",
                estimated_senior_tokens_saved=saved,
            )

        if task.task_type == "code_explanation":
            saved = max(
                0,
                task.estimated_direct_senior_tokens - task.estimated_delegation_overhead_tokens,
            )
            return AllocationDecision(
                role=AgentRole.CODE_ANALYSIS_WORKER,
                tier="inference_worker",
                execution_path=ToolExecutionPath.DETERMINISTIC_RETRIEVAL,
                reasoning_profile=profile,
                rationale=(
                    "Code explanation uses LadybugDB graph retrieval + economical "
                    "Code Analysis Worker."
                ),
                estimated_senior_tokens_saved=saved,
            )

        if task.task_type == "doc_summary":
            saved = max(
                0,
                task.estimated_direct_senior_tokens - task.estimated_delegation_overhead_tokens,
            )
            return AllocationDecision(
                role=AgentRole.DOCUMENTATION_WORKER,
                tier="inference_worker",
                execution_path=ToolExecutionPath.DETERMINISTIC_RETRIEVAL,
                reasoning_profile=profile,
                rationale=(
                    "Documentation summary uses PageRetriever + economical Documentation Worker."
                ),
                estimated_senior_tokens_saved=saved,
            )

        if task.task_type == "test_generation":
            saved = max(
                0,
                task.estimated_direct_senior_tokens - task.estimated_delegation_overhead_tokens,
            )
            return AllocationDecision(
                role=AgentRole.TEST_GENERATION_WORKER,
                tier="inference_worker",
                execution_path=ToolExecutionPath.DETERMINISTIC_RETRIEVAL,
                reasoning_profile=profile,
                requires_external_verification=True,
                rationale=(
                    "Test generation routed to economical worker followed by mandatory real "
                    "test execution."
                ),
                estimated_senior_tokens_saved=saved,
            )

        return AllocationDecision(
            role=AgentRole.GENERAL_INFERENCE_WORKER,
            tier="inference_worker",
            execution_path=ToolExecutionPath.DETERMINISTIC_RETRIEVAL,
            reasoning_profile=profile,
            rationale="Bounded routine task routed to economical General Inference Worker.",
            estimated_senior_tokens_saved=max(
                0,
                task.estimated_direct_senior_tokens - task.estimated_delegation_overhead_tokens,
            ),
        )


_CLASS_OF = {
    "architecture": "architecture",
    "code_review": "code_review",
    "code_explanation": "code_explanation",
    "simple_research": "simple_research",
    "general_reasoning": "general_reasoning",
}


def allocate_plane(contract: TaskContract) -> TaskContract:
    """Let the allocator decide where a step is worked on, from what the step needs."""
    decision = IntelligentTaskAllocator().allocate(
        TaskClassification(
            task_type=_CLASS_OF.get(contract.task_type, "implementation"),  # type: ignore[arg-type]
            complexity=contract.complexity,
            risk=contract.risk,
            required_capabilities=contract.capabilities,
            required_tools=contract.tools,
            acceptance_criteria=contract.acceptance_criteria,
            requires_file_mutation=contract.writes_files,
        )
    )
    # Reading for a senior who judges it in the next step. Nothing is decided or changed here.
    prepares = (
        contract.judged_later
        and contract.role in READING_WORKERS
        and contract.complexity != "high"
    )
    if contract.risk == "high" and prepares:
        return contract.model_copy(
            update={
                "plane": Plane.INFERENCE,
                "allocated_because": "It only reads, and a senior agent judges it next.",
                "cost_ceiling": "free",
            }
        )
    plane, because = Plane.INFERENCE, decision.rationale
    if contract.task_type == "simple_research":
        plane = Plane.RESEARCH
    if decision.tier == "senior_coding_agent":
        plane = Plane.SENIOR
    elif contract.risk == "high" or contract.complexity == "high":
        plane, because = Plane.SENIOR, "High risk or complexity needs a senior agent."
    return contract.model_copy(
        update={
            "plane": plane,
            "allocated_because": because,
            "cost_ceiling": "senior_quota" if plane is Plane.SENIOR else "free",
        }
    )
