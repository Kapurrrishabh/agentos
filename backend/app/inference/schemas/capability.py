"""Capability, routing mode, privacy, and cost classification schemas."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class RoutingMode(StrEnum):
    FREE_ONLY = "free_only"
    ECONOMY = "economy"
    BALANCED = "balanced"
    QUALITY = "quality"
    LOCAL = "local"
    LOCAL_ONLY = "local_only"
    HOSTED = "hosted"
    HOSTED_FREE_ONLY = "hosted_free_only"
    PREMIUM_ESCALATION = "premium_escalation"
    MANUAL = "manual"


class TaskTier(StrEnum):
    L0 = "L0"
    L1 = "L1"
    L2 = "L2"
    L3 = "L3"
    L4 = "L4"


class TaskProfile(StrEnum):
    SMALL_WORKER = "SMALL_WORKER"
    SIMPLE_CLASSIFICATION = "SIMPLE_CLASSIFICATION"
    CODE_EXPLANATION = "CODE_EXPLANATION"
    CODE_GENERATION = "CODE_GENERATION"
    TEST_GENERATION = "TEST_GENERATION"
    UNIT_TEST_GENERATION = "UNIT_TEST_GENERATION"
    REFACTORING = "REFACTORING"
    CODE_REVIEW = "CODE_REVIEW"
    DOCUMENTATION = "DOCUMENTATION"
    GENERAL_REASONING = "GENERAL_REASONING"
    COMPLEX_REASONING = "COMPLEX_REASONING"
    RESEARCH = "RESEARCH"
    STRUCTURED_TOOL_CALLING = "STRUCTURED_TOOL_CALLING"


class CostClassification(StrEnum):
    FREE_LOCAL = "free_local"
    FREE_TIER_UNVERIFIED = "free_tier_unverified"
    FREE_TIER_VERIFIED = "free_tier_verified"
    PAID = "paid"
    UNKNOWN = "unknown"


class PrivacyPolicy(StrEnum):
    LOCAL_ONLY = "local_only"
    LOCAL_PREFERRED = "local_preferred"
    HOSTED_ALLOWED = "hosted_allowed"


class BudgetPolicy(StrEnum):
    FREE_ONLY = "free_only"
    FREE_FIRST = "free_first"
    BALANCED = "balanced"
    ALLOW_PAID = "allow_paid"


class BillingStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_access_configured: bool = False
    model_available: bool | None = None
    free_tier_eligibility_known: bool = False
    paid_usage_authorized: bool = False
    remaining_quota_known: bool = False


class ModelCapabilities(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_calling: bool | None = None
    structured_output: bool | None = None
    streaming: bool | None = None
    reasoning: bool | None = None
    code_generation: bool | None = None
    vision: bool | None = None
    raw_capabilities: tuple[str, ...] = ()
    supported_profiles: tuple[TaskProfile, ...] = ()
