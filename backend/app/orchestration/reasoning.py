"""Four user-selectable reasoning/execution profiles (strategy & verification depth)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ReasoningProfile(StrEnum):
    QUICK = "QUICK"
    BALANCED = "BALANCED"
    DEEP = "DEEP"
    MAXIMUM = "MAXIMUM"


class ReasoningProfileSpec(BaseModel):
    """Execution strategy limits. Never claims to expose private model chain-of-thought."""

    model_config = ConfigDict(extra="forbid")

    profile: ReasoningProfile
    max_model_calls: int = Field(ge=1)
    max_delegation_depth: int = Field(ge=0)
    max_research_queries: int = Field(ge=0)
    max_research_sources: int = Field(ge=0)
    # Counted conservatively as UTF-8 bytes plus 10%, about four times the real token count.
    context_token_budget: int = Field(ge=256)
    max_coding_workers: int = Field(default=1, ge=1, le=2)
    max_inference_workers: int = Field(default=1, ge=1, le=2)
    review_policy: str
    max_retries: int = Field(ge=0, le=3)
    escalation_enabled: bool = True
    max_paid_spend_usd: float = Field(default=0.0, ge=0.0)
    requires_explicit_opt_in: bool = False
    description: str


PROFILE_SPECS: dict[ReasoningProfile, ReasoningProfileSpec] = {
    ReasoningProfile.QUICK: ReasoningProfileSpec(
        profile=ReasoningProfile.QUICK,
        max_model_calls=2,
        max_delegation_depth=1,
        max_research_queries=1,
        max_research_sources=3,
        context_token_budget=4800,
        max_coding_workers=1,
        max_inference_workers=1,
        review_policy="light_self_check",
        max_retries=1,
        escalation_enabled=True,
        description="Minimal calls and compact context for simple lookups and summaries.",
    ),
    ReasoningProfile.BALANCED: ReasoningProfileSpec(
        profile=ReasoningProfile.BALANCED,
        max_model_calls=6,
        max_delegation_depth=2,
        max_research_queries=3,
        max_research_sources=6,
        context_token_budget=10000,
        max_coding_workers=1,
        max_inference_workers=1,
        review_policy="tests_and_targeted_review",
        max_retries=1,
        escalation_enabled=True,
        description="Default profile for ordinary engineering and research tasks.",
    ),
    ReasoningProfile.DEEP: ReasoningProfileSpec(
        profile=ReasoningProfile.DEEP,
        max_model_calls=12,
        max_delegation_depth=3,
        max_research_queries=5,
        max_research_sources=12,
        context_token_budget=16000,
        max_coding_workers=1,
        max_inference_workers=1,
        review_policy="independent_senior_review_and_full_tests",
        max_retries=2,
        escalation_enabled=True,
        description="Multi-pass research, alternative evaluation, and stronger validation.",
    ),
    ReasoningProfile.MAXIMUM: ReasoningProfileSpec(
        profile=ReasoningProfile.MAXIMUM,
        max_model_calls=20,
        max_delegation_depth=3,
        max_research_queries=8,
        max_research_sources=20,
        context_token_budget=24000,
        max_coding_workers=1,
        max_inference_workers=1,
        review_policy="multi_pass_independent_senior_review_and_extra_verification",
        max_retries=3,
        escalation_enabled=True,
        requires_explicit_opt_in=True,
        description="Explicit opt-in only; deepest verification while respecting FREE_ONLY limits.",
    ),
}


def resolve_reasoning_profile(
    profile: ReasoningProfile | str = ReasoningProfile.BALANCED,
    *,
    explicit_maximum_opt_in: bool = False,
) -> ReasoningProfileSpec:
    resolved = (
        profile
        if isinstance(profile, ReasoningProfile)
        else ReasoningProfile(str(profile).upper())
    )
    spec = PROFILE_SPECS[resolved]
    if spec.requires_explicit_opt_in and not explicit_maximum_opt_in:
        raise PermissionError(
            "MAXIMUM reasoning profile requires explicit user opt-in "
            "(explicit_maximum_opt_in=True)."
        )
    return spec
