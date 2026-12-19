"""Mapping helpers for OpenRouter catalog pricing and free-tier eligibility."""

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

OPENROUTER_DOCS_URL = "https://openrouter.ai/docs"


def _parse_price(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value))
    except ValueError:
        return None


def map_openrouter_model(
    entry: dict[str, object], *, configured: bool, paid_authorized: bool
) -> tuple[ModelProfileInfo, EligibilityRecord]:
    model_id = str(entry.get("id") or "")
    pricing = entry.get("pricing") if isinstance(entry.get("pricing"), dict) else {}
    p_prompt = _parse_price(pricing.get("prompt"))
    p_completion = _parse_price(pricing.get("completion"))
    is_free_tagged = model_id.endswith(":free") or model_id == "openrouter/free"
    is_zero_priced = p_prompt == 0.0 and p_completion == 0.0

    if p_prompt is not None and p_completion is not None and (p_prompt > 0.0 or p_completion > 0.0):
        cost_cls = CostClassification.PAID
        elig_status = FreeEligibilityStatus.PAID
        conf = QuotaConfidence.VERIFIED
        notes = "Non-zero OpenRouter pricing; excluded in strict FREE_ONLY mode."
    elif is_free_tagged or is_zero_priced:
        # Some $0-listed endpoints still enforce account/credit conditions
        cost_cls = CostClassification.FREE_TIER_UNVERIFIED
        elig_status = FreeEligibilityStatus.FREE_WITH_CONDITIONS
        conf = QuotaConfidence.OBSERVED
        notes = (
            "OpenRouter lists $0 pricing / :free variant; verify account conditions "
            "and rate limits before assuming unrestricted free access."
        )
    else:
        cost_cls = CostClassification.UNKNOWN
        elig_status = FreeEligibilityStatus.UNKNOWN
        conf = QuotaConfidence.UNKNOWN
        notes = "Pricing metadata absent from OpenRouter catalog."

    context_limit = (
        int(entry["context_length"]) if isinstance(entry.get("context_length"), int) else None
    )
    info = ModelProfileInfo(
        provider_type="openrouter",
        model_id=model_id,
        display_name=str(entry.get("name") or model_id),
        context_limit=context_limit,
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
                TaskProfile.DOCUMENTATION,
            ),
        ),
        execution_location="hosted",
        cost_classification=cost_cls,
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
    eligibility = EligibilityRecord(
        provider_type="openrouter",
        model_id=model_id,
        status=elig_status if configured else FreeEligibilityStatus.NOT_CONFIGURED,
        pricing_prompt_usd=p_prompt,
        pricing_completion_usd=p_completion,
        docs_url=OPENROUTER_DOCS_URL,
        payment_method_required=None,
        billing_required=(elig_status == FreeEligibilityStatus.PAID),
        confidence=conf if configured else QuotaConfidence.UNKNOWN,
        notes=notes,
    )
    return info, eligibility
