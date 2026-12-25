"""Inference request, message, tool proposal, and routing requirement schemas."""

from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.core.pictures import Picture
from app.inference.schemas.capability import (
    BudgetPolicy,
    PrivacyPolicy,
    RoutingMode,
    TaskProfile,
    TaskTier,
)


def _new_request_id() -> str:
    return f"inf-{uuid4().hex[:16]}"


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant", "tool"]
    content: str
    name: str | None = None
    tool_call_id: str | None = None
    # Only for the providers in ``SEES_PICTURES``. All others refuse the whole request.
    pictures: list[Picture] = Field(default_factory=list, repr=False, exclude=True)


class ToolDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str
    parameters_schema: dict[str, object] = Field(default_factory=dict)


class ToolCallProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    call_id: str = Field(default_factory=lambda: f"tc-{uuid4().hex[:12]}")
    name: str
    arguments: dict[str, object] = Field(default_factory=dict)


class InferenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(default_factory=_new_request_id)
    model_id: str
    messages: list[ChatMessage]
    task_id: str | None = None
    parent_task_id: str | None = None
    max_output_tokens: int = Field(default=512, ge=1, le=32768)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    response_format: dict[str, object] | Literal["json"] | None = None
    tools: list[ToolDefinition] = Field(default_factory=list)
    # Set by the worker pool from the registry, where an unexpired capability probe is stored.
    tool_calling_verified: bool = False
    # For models that think before they answer, where the thoughts use up the room for the answer.
    think_little: bool = False
    stream: bool = False
    timeout_seconds: float = Field(default=60.0, gt=0.0, le=600.0)
    keep_alive: str | int | None = None
    metadata: dict[str, object] = Field(default_factory=dict)


class RoutingRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str | None = None
    parent_task_id: str | None = None
    # Whose texts are sent, if that is not to be counted under this task: an API model at senior
    # level is counted as a senior already.
    texts_of: str | None = None
    task_type: str = "general_reasoning"
    # Models to leave out as long as another one can do it, such as the author of a text that is
    # to be judged, or those that write another draft of it.
    avoid: list[tuple[str, str]] = Field(default_factory=list)
    # The work is described exactly, so the model needs its room for the answer.
    think_little: bool = False
    # Set if ``max_output_tokens`` is a wish: a model that can give this much is good enough.
    least_output_tokens: int | None = None
    # A whole file: cut off, it is worth nothing. Free plans with much room may give more.
    whole_files: bool = False
    task_tier: TaskTier | None = None
    profile: TaskProfile | None = None
    complexity: Literal["low", "medium", "high"] = "medium"
    required_capabilities: list[str] = Field(default_factory=list)
    input_tokens_estimate: int = Field(default=500, ge=0)
    max_output_tokens: int = Field(default=512, ge=1, le=32768)
    timeout_seconds: float = Field(default=60.0, gt=0.0, le=600.0)
    privacy: PrivacyPolicy = PrivacyPolicy.HOSTED_ALLOWED
    budget_policy: BudgetPolicy = BudgetPolicy.FREE_FIRST
    mode: RoutingMode | None = None
    preferred_provider: str | None = None
    preferred_model: str | None = None
    max_estimated_cost_usd: float | None = Field(default=None, ge=0.0)
