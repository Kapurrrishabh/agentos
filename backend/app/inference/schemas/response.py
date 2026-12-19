"""Inference response, stream chunk, and normalized error schemas."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.inference.schemas.request import ToolCallProposal
from app.inference.schemas.usage import ModelUsage, RateLimitSnapshot


class InferenceErrorInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_type: str
    code: str
    message: str
    status_code: int | None = None
    retryable: bool = False
    rate_limited: bool = False
    quota_exhausted: bool = False
    retry_after_seconds: float | None = None
    rate_limit: RateLimitSnapshot | None = None


class InferenceStreamChunk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    provider_type: str
    model_id: str
    delta: str = ""
    done: bool = False
    finish_reason: str | None = None
    tool_calls: list[ToolCallProposal] = Field(default_factory=list)
    usage: ModelUsage | None = None


class InferenceResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    provider_type: str
    model_id: str
    content: str
    finish_reason: str | None = None
    structured_output: dict[str, object] | list[object] | None = None
    tool_calls: list[ToolCallProposal] = Field(default_factory=list)
    usage: ModelUsage
    rate_limit: RateLimitSnapshot | None = None
    duration_seconds: float = Field(ge=0.0)
    status: Literal["completed", "partial", "cancelled"] = "completed"
