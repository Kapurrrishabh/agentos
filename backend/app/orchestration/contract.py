"""What a step needs, written down before anyone chooses who does it.

The contract is made once, when a step is planned, and stored with it. The allocator reads it to
choose a plane, the routers to rule out candidates, and the workers to know when they are done.
Nothing in it names a provider or a model.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.media import MEDIA_SUFFIXES
from app.core.roles import READ_ONLY_ROLES, REVIEWER_ROLES
from app.database.models import Task
from app.orchestration.intent import security_signals

Level = Literal["low", "medium", "high"]


class Plane(StrEnum):
    """Where a step is worked on. Each plane has its own router."""

    SENIOR = "senior"
    INFERENCE = "inference"
    RESEARCH = "research"


# The task type a role stands for. Routing and measured results are kept per task type.
TASK_TYPES = {
    "code_analysis_worker": "code_explanation",
    "research_analyst": "simple_research",
    "general_inference_worker": "general_reasoning",
    "test_engineer": "test_generation",
    "documentation_writer": "documentation",
    "backend_developer": "code_generation",
    "frontend_developer": "code_generation",
    "database_engineer": "code_generation",
    "devops_engineer": "verification",
    "senior_architect": "architecture",
    "code_reviewer": "code_review",
    "security_reviewer": "code_review",
    "maker": "making",
}
READING_WORKERS = frozenset(
    {"code_analysis_worker", "research_analyst", "general_inference_worker"}
)
_DELIVERABLES = {
    "code_review": "findings, or a clear statement that there are none",
    "architecture": "a plan that names files, decisions and risks",
    "code_explanation": "an answer that names the files it is about",
    "simple_research": "findings with their sources",
    "general_reasoning": "an answer",
}
# What a worker may ask for without a person. Nothing here changes a file or runs a command.
# ``tools/workers.py`` describes the same tools; a test keeps both alike.
READING_TOOLS = ("search_code", "read_file", "list_directory", "find_symbol", "related_files")


class TaskContract(BaseModel):
    model_config = ConfigDict(extra="ignore")

    role: str
    task_type: str
    plane: Plane
    deliverable: str
    risk: Level = "low"
    complexity: Level = "medium"
    # A senior has to do or check the step, whatever a smaller model could do.
    senior_oversight: bool = False
    # Its result goes to a senior before anything is done with it.
    judged_later: bool = False
    # A model may prepare it first. What it writes is a proposal, never the result.
    draft_allowed: bool = False
    writes_files: bool = False
    write_paths: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    parallel_group: str | None = None
    can_run_beside_others: bool = False
    context_budget_tokens: int = 12_000
    cost_ceiling: Literal["free", "senior_quota"] = "free"
    evidence: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    # Whether the work is about program code. A text about passwords is no security work.
    about_code: bool = True
    # Why the allocator chose this plane, for the person and for later checks.
    allocated_because: str = ""


def make_contract(
    *,
    role: str,
    text: str,
    risk: Level = "low",
    complexity: Level = "medium",
    capabilities: list[str] | None = None,
    write_paths: list[str] | None = None,
    parallel_group: str | None = None,
    acceptance_criteria: list[str] | None = None,
    judged_later: bool = False,
    about_code: bool = True,
) -> TaskContract:
    """Describe a step from its role and its words. The allocator then fills in the plane."""
    task_type = TASK_TYPES.get(role, "code_generation")
    writes = role not in READ_ONLY_ROLES and role not in READING_WORKERS
    security = about_code and bool(security_signals(text))
    if security:
        risk = "high"
    reads = role in READING_WORKERS
    evidence = ["names of real files"] if reads else []
    if writes:
        evidence = ["changed files inside the scope", "result of the project's checks"]
    elif role in REVIEWER_ROLES:
        evidence = ["the reviewed diff"]
    return TaskContract(
        role=role,
        task_type=task_type,
        plane=Plane.SENIOR,
        deliverable=_DELIVERABLES.get(task_type, "changed files and a short summary"),
        risk=risk,
        complexity=complexity,
        senior_oversight=security or writes or role in REVIEWER_ROLES,
        judged_later=judged_later,
        draft_allowed=writes and not security and complexity != "high",
        writes_files=writes,
        write_paths=list(write_paths or []),
        capabilities=list(capabilities or []),
        tools=list(READING_TOOLS),
        parallel_group=parallel_group,
        can_run_beside_others=not writes,
        evidence=evidence,
        acceptance_criteria=list(acceptance_criteria or []),
        about_code=about_code,
    )


def may_hold_code(pattern: str) -> bool:
    kind = PurePosixPath(pattern).suffix.lower()
    return kind not in {".md", ".txt", ".rst", ".csv", ".tsv", ".srt", ".vtt"} | MEDIA_SUFFIXES


def contract_of(task: Task) -> TaskContract:
    """The stored contract of ``task``, or one made now for tasks from before contracts.

    Words that make a step a security matter count even if they were added after planning.
    """
    stored = task.contract_json
    text = f"{task.name}\n{task.description}"
    if not stored:
        from app.orchestration.roles import allocate_plane

        level = task.complexity if task.complexity in {"low", "medium", "high"} else "medium"
        contract = make_contract(
            role=task.role_required,
            text=text,
            complexity=level,  # type: ignore[arg-type]
            acceptance_criteria=list(task.acceptance_criteria or []),
        )
        return allocate_plane(contract)
    contract = TaskContract.model_validate(stored)
    # A task that began as a text can still change code, which shows in the files it may change.
    code = contract.about_code or any(map(may_hold_code, contract.write_paths))
    if code and security_signals(text) and contract.risk != "high":
        from app.orchestration.roles import allocate_plane

        higher = {"risk": "high", "senior_oversight": True, "draft_allowed": False}
        contract = allocate_plane(contract.model_copy(update=higher))
    return contract


def store_contract(db: Session, task: Task, contract: TaskContract) -> None:
    task.contract_json = contract.model_dump(mode="json")
    task.complexity = contract.complexity
    db.flush()
