"""Typed Pydantic schemas for AgentOS Universal Tool Fabric."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ToolPermissionClass(StrEnum):
    READ_ONLY = "read_only"
    LOCAL_DEV = "local_dev"
    EXTERNAL_REQUEST = "external_request"
    FILE_MUTATION = "file_mutation"
    COMMAND_EXEC = "command_exec"
    GIT_INTEGRATION = "git_integration"
    CREDENTIAL_OPS = "credential_ops"


class DataSensitivity(StrEnum):
    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    RESTRICTED = "restricted"


class ToolCostClass(StrEnum):
    FREE_LOCAL = "free_local"
    FREE_QUOTA = "free_quota"
    PAID_METERED = "paid_metered"
    UNKNOWN = "unknown"


class ToolExecutionPath(StrEnum):
    NATIVE_TOOL_CALLING = "native_tool_calling"
    AGENTOS_MEDIATED_STRUCTURED = "agentos_mediated_structured"
    DETERMINISTIC_RETRIEVAL = "deterministic_retrieval"


class CallerKind(StrEnum):
    ORCHESTRATOR = "orchestrator"
    SENIOR_AGENT = "senior_agent"
    INFERENCE_WORKER = "inference_worker"
    MCP_CLIENT = "mcp_client"
    CLI = "cli"


class ToolProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = "agentos"
    owner: str = "agentos_core"
    version: str = "1.0.0"
    external_endpoint: str | None = None
    untrusted_output: bool = False


class ToolSpec(BaseModel):
    """Authoritative specification for a single registered AgentOS tool."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    id: str
    name: str
    description: str
    input_schema: type[BaseModel]
    output_schema: type[BaseModel]
    required_capabilities: list[str] = Field(default_factory=list)
    permission_class: ToolPermissionClass = ToolPermissionClass.READ_ONLY
    data_sensitivity: DataSensitivity = DataSensitivity.INTERNAL
    timeout_seconds: float = Field(default=30.0, gt=0.0, le=600.0)
    max_retries: int = Field(default=0, ge=0, le=5)
    cost_class: ToolCostClass = ToolCostClass.FREE_LOCAL
    estimated_cost_per_call_usd: float = Field(default=0.0, ge=0.0)
    cache_ttl_seconds: int = Field(default=0, ge=0)
    provenance: ToolProvenance = Field(default_factory=ToolProvenance)
    max_output_bytes: int = Field(default=32768, ge=128, le=1_048_576)
    category: str = "general"
    tags: list[str] = Field(default_factory=list)


class ToolCallContext(BaseModel):
    """Caller identity, scope, approvals, and cost policy for a tool invocation."""

    model_config = ConfigDict(extra="forbid")

    caller_kind: CallerKind = CallerKind.ORCHESTRATOR
    caller_id: str = "orchestrator"
    project_id: str | None = None
    task_id: str | None = None
    workspace_id: str | None = None
    session_id: str | None = None
    approved_actions: set[str] = Field(default_factory=set)
    allow_paid_tools: bool = False
    execution_path: ToolExecutionPath = ToolExecutionPath.DETERMINISTIC_RETRIEVAL
    max_cost_usd: float = Field(default=0.0, ge=0.0)


class ToolPolicyDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed: bool
    reason: str
    requires_approval: bool = False
    blocked_by: str | None = None


class ToolInvocationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    call_id: str
    tool_id: str
    tool_name: str
    status: Literal["ok", "denied", "error", "timeout"]
    execution_path: ToolExecutionPath
    output: dict[str, Any] = Field(default_factory=dict)
    normalized_text: str = ""
    error: str | None = None
    cached: bool = False
    latency_ms: float = 0.0
    retries_used: int = 0
    estimated_cost_usd: float = 0.0
    provenance: ToolProvenance = Field(default_factory=ToolProvenance)
    output_truncated: bool = False
    invoked_at: datetime = Field(default_factory=_utc_now)


class ToolUsageEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_name: str
    category: str
    calls: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    errors: int = 0
    denied: int = 0
    retries: int = 0
    total_latency_ms: float = 0.0
    estimated_cost_usd: float = 0.0


class ToolUsageSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_calls: int = 0
    total_cache_hits: int = 0
    total_cache_misses: int = 0
    total_errors: int = 0
    total_denied: int = 0
    total_estimated_cost_usd: float = 0.0
    by_tool: dict[str, ToolUsageEntry] = Field(default_factory=dict)
