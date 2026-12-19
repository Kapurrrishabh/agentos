"""Mapping helpers for SambaNova Cloud model catalog and eligibility."""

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

SAMBANOVA_DOCS_URL = "https://docs.sambanova.ai/"


def map_sambanova_model(
    entry: dict[str, object], *, configured: bool, paid_authorized: bool
) -> ModelProfileInfo:
    model_id = str(entry.get("id") or "")
    context_limit = (
        int(entry["context_length"]) if isinstance(entry.get("context_length"), int) else None
    )
    return ModelProfileInfo(
        provider_type="sambanova",
        model_id=model_id,
        display_name=model_id,
        context_limit=context_limit,
        max_output=None,
        capabilities=ModelCapabilities(
            tool_calling=None,  # Never assumed provider-wide
            structured_output=None,
            streaming=True,
            code_generation=True,
            supported_profiles=(
                TaskProfile.SMALL_WORKER,
                TaskProfile.CODE_GENERATION,
                TaskProfile.TEST_GENERATION,
                TaskProfile.DOCUMENTATION,
            ),
        ),
        execution_location="hosted",
        cost_classification=CostClassification.UNKNOWN,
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


def map_sambanova_eligibility(model_id: str, *, configured: bool) -> EligibilityRecord:
    return EligibilityRecord(
        provider_type="sambanova",
        model_id=model_id,
        status=FreeEligibilityStatus.UNKNOWN
        if configured
        else FreeEligibilityStatus.NOT_CONFIGURED,
        docs_url=SAMBANOVA_DOCS_URL,
        confidence=QuotaConfidence.UNKNOWN,
        notes="Do not assume a free plan is available to every SambaNova account.",
    )
