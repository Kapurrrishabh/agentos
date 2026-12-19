"""Model profile, health, and worker status schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.inference.schemas.capability import (
    BillingStatus,
    CostClassification,
    ModelCapabilities,
)


class InferenceHealth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_type: str
    status: Literal["HEALTHY", "DEGRADED", "OFFLINE", "UNCONFIGURED", "UNKNOWN"]
    authenticated: bool = False
    sdk_installed: bool = True
    version: str | None = None
    message: str | None = None
    billing: BillingStatus = Field(default_factory=BillingStatus)


class ModelProfileInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_type: str
    model_id: str
    display_name: str
    context_limit: int | None = None
    max_output: int | None = None
    capabilities: ModelCapabilities = Field(default_factory=ModelCapabilities)
    execution_location: Literal["local", "hosted"] = "hosted"
    cost_classification: CostClassification = CostClassification.UNKNOWN
    privacy_tier: Literal["local", "hosted"] = "hosted"
    parameter_size: str | None = None
    size_bytes: int | None = None
    quantization: str | None = None
    avg_latency_seconds: float | None = None
    success_rate: float | None = None
    quality_score: float | None = None
    usage_tracking_available: bool | None = None
    billing: BillingStatus = Field(default_factory=BillingStatus)
    verified_at: datetime | None = None


class WorkerStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_type: str
    max_concurrency: int = Field(ge=1)
    active_requests: int = Field(ge=0)
    queued_requests: int = Field(ge=0)
    in_cooldown: bool = False
    cooldown_until: datetime | None = None
    loaded_models: tuple[str, ...] = ()
    healthy: bool = True
