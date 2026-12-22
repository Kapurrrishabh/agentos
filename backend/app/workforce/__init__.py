"""AgentOS Phase 4 Workforce, Permissions, Parallel Runner, Workflows & ChiefOrchestrator."""

from app.core.resources import (
    AdaptiveResourceManager,
    AdmissionDecision,
    ExecutionCategory,
    ResourceLimits,
    ResourceSnapshot,
)
from app.workforce.manager import ROLE_TIER, WorkerRecord, WorkforceManager, WorkforceRole
from app.workforce.orchestrator import ChiefOrchestrator, OrchestrationPlanSummary
from app.workforce.parallel import (
    ParallelExecutionReport,
    ParallelWorkforceRunner,
    TaskExecutionSpec,
)
from app.workforce.permissions import PermissionCheckResult, PermissionGuard, PermissionMode
from app.workforce.workflows import WorkflowEngine, WorkflowStepSpec, WorkflowTemplate

__all__ = [
    "ROLE_TIER",
    "AdaptiveResourceManager",
    "AdmissionDecision",
    "ChiefOrchestrator",
    "ExecutionCategory",
    "OrchestrationPlanSummary",
    "ParallelExecutionReport",
    "ParallelWorkforceRunner",
    "PermissionCheckResult",
    "PermissionGuard",
    "PermissionMode",
    "ResourceLimits",
    "ResourceSnapshot",
    "TaskExecutionSpec",
    "WorkerRecord",
    "WorkflowEngine",
    "WorkflowStepSpec",
    "WorkflowTemplate",
    "WorkforceManager",
    "WorkforceRole",
]
