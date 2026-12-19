from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class QuotaConfidence(StrEnum):
    VERIFIED = "VERIFIED"
    OBSERVED = "OBSERVED"
    MANUAL = "MANUAL"
    UNKNOWN = "UNKNOWN"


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
