from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class QuotaConfidence(StrEnum):
    VERIFIED = "VERIFIED"
    OBSERVED = "OBSERVED"
    MANUAL = "MANUAL"
    UNKNOWN = "UNKNOWN"


class CapabilityState(StrEnum):
    VERIFIED = "VERIFIED"
    SUPPORTED_UNTESTED = "SUPPORTED_UNTESTED"
    UNSUPPORTED = "UNSUPPORTED"
    BLOCKED_BY_POLICY = "BLOCKED_BY_POLICY"
    UNKNOWN = "UNKNOWN"


class NormalizedAgentEventType(StrEnum):
    SESSION_STARTED = "session_started"
    TURN_STARTED = "turn_started"
    TEXT_DELTA = "text_delta"
    TOOL_REQUESTED = "tool_requested"
    PERMISSION_REQUESTED = "permission_requested"
    PERMISSION_GRANTED = "permission_granted"
    PERMISSION_REJECTED = "permission_rejected"
    FILE_CHANGED = "file_changed"
    COMMAND_STARTED = "command_started"
    COMMAND_COMPLETED = "command_completed"
    USAGE_UPDATED = "usage_updated"
    TURN_COMPLETED = "turn_completed"
    ERROR = "error"
    CANCELLATION = "cancellation"


class AccountAuthInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    authenticated: bool
    auth_type: str = "unknown"
    plan_type: str | None = None
    entitlement_notes: str | None = None
    uses_api_key: bool = False


class CodingAgentCapabilityMatrix(BaseModel):
    """Independent per-capability states kept separate from provider health status."""

    model_config = ConfigDict(extra="forbid")

    authentication: CapabilityState = CapabilityState.UNKNOWN
    session_creation: CapabilityState = CapabilityState.UNKNOWN
    streaming: CapabilityState = CapabilityState.UNKNOWN
    file_read: CapabilityState = CapabilityState.UNKNOWN
    file_write: CapabilityState = CapabilityState.UNKNOWN
    tool_calling: CapabilityState = CapabilityState.UNKNOWN
    shell_execution: CapabilityState = CapabilityState.UNKNOWN
    permission_requests: CapabilityState = CapabilityState.UNKNOWN
    structured_output: CapabilityState = CapabilityState.UNKNOWN
    usage_reporting: CapabilityState = CapabilityState.UNKNOWN
    cancellation: CapabilityState = CapabilityState.UNKNOWN
    session_resume: CapabilityState = CapabilityState.UNKNOWN
    context_capacity: CapabilityState = CapabilityState.UNKNOWN
    model_availability: CapabilityState = CapabilityState.UNKNOWN
    workspace_support: CapabilityState = CapabilityState.UNKNOWN
    sandbox_controls: CapabilityState = CapabilityState.UNKNOWN
    context_window_tokens: int | None = None


class ProviderHealth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    executable_path: str | None = None
    version: str | None = None
    message: str | None = None


class ProviderCapabilities(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supports_sessions: bool = False
    supports_resume: bool = False
    supports_streaming: bool = False
    supports_cancellation: bool = False
    supports_usage: bool = False
    transport: str = "unknown"
    supports_file_edits: bool = False
    supports_command_execution: bool | None = None
    supports_cold_resume: bool = False
    known_limitations: tuple[str, ...] = ()
    capability_matrix: CodingAgentCapabilityMatrix | None = None
    tools: tuple[str, ...] = ()


class ProviderAvailability(BaseModel):
    model_config = ConfigDict(extra="forbid")

    healthy: bool
    authenticated: bool
    active_sessions: int = Field(ge=0)
    available_slots: int = Field(ge=0)
    quota_status: str = "UNKNOWN"


class ProviderUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    usage_source: str
    usage_value: str | None = None
    quota_remaining: int | None = Field(default=None, ge=0)
    quota_confidence: QuotaConfidence = QuotaConfidence.UNKNOWN
    quota_status: str = "UNKNOWN"


class ProviderSession(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agentos_session_id: str
    provider_session_id: str | None = None
    status: str


class ProviderEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str
    event_type: str
    payload: dict[str, object] = Field(default_factory=dict)


class ProviderError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    retryable: bool = False
    quota_exhausted: bool = False


class ProviderExecutionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    output: str
    events: tuple[ProviderEvent, ...] = ()
    provider_turn_id: str | None = None
    usage: ProviderUsage | None = None
    exit_code: int | None = None
    artifacts: tuple[dict[str, object], ...] = ()
