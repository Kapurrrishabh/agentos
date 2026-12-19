"""Mapping helpers for NVIDIA NIM catalog and prototyping-tier eligibility."""

from __future__ import annotations

from datetime import UTC, datetime

from app.inference.eligibility import EligibilityRecord, FreeEligibilityStatus
from app.inference.schemas.capability import (
    BillingStatus,
    CostClassification,
    ModelCapabilities,
    TaskProfile,
)
from app.inference.schemas.model import ModelProfileInfo
from app.models.provider import QuotaConfidence

NVIDIA_DOCS_URL = "https://docs.api.nvidia.com/nim/docs/product"


def map_nvidia_model(
    entry: dict[str, object], *, configured: bool, paid_authorized: bool
) -> tuple[ModelProfileInfo, EligibilityRecord]:
    model_id = str(entry.get("id") or "")
    info = ModelProfileInfo(
        provider_type="nvidia_nim",
        model_id=model_id,
        display_name=model_id,
        context_limit=None,
        max_output=None,
        capabilities=ModelCapabilities(
            tool_calling=None,
            structured_output=None,
            streaming=True,
            code_generation=True,
            supported_profiles=(
                TaskProfile.SMALL_WORKER,
                TaskProfile.CODE_GENERATION,
                TaskProfile.TEST_GENERATION,
                TaskProfile.CODE_REVIEW,
            ),
        ),
        execution_location="hosted",
        cost_classification=CostClassification.FREE_TIER_UNVERIFIED,
        privacy_tier="hosted",
        usage_tracking_available=True,
        billing=BillingStatus(
            api_access_configured=configured,
            model_available=True,
            free_tier_eligibility_known=False,
            paid_usage_authorized=paid_authorized,
            remaining_quota_known=False,
        ),
        verified_at=datetime.now(UTC),
    )
    elig = EligibilityRecord(
        provider_type="nvidia_nim",
        model_id=model_id,
        status=(
            FreeEligibilityStatus.FREE_WITH_CONDITIONS
            if configured
            else FreeEligibilityStatus.NOT_CONFIGURED
        ),
        docs_url=NVIDIA_DOCS_URL,
        confidence=QuotaConfidence.UNKNOWN,
        notes=(
            "NVIDIA NIM developer prototyping access is not an unlimited production entitlement; "
            "verify account limits."
        ),
    )
    return info, elig
