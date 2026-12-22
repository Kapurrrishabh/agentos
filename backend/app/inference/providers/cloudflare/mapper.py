"""Mapping helpers for Cloudflare Workers AI models and neuron free-tier conditions."""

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

CLOUDFLARE_DOCS_URL = "https://developers.cloudflare.com/workers-ai/"


def map_cloudflare_model(
    entry: dict[str, object], *, configured: bool, paid_authorized: bool
) -> tuple[ModelProfileInfo, EligibilityRecord]:
    model_id = str(entry.get("name") or entry.get("id") or "")
    properties = entry.get("properties") if isinstance(entry.get("properties"), list) else []
    requires_paid = any(
        isinstance(p, dict)
        and str(p.get("property_id", "")).lower() in {"price", "paid"}
        and bool(p.get("value"))
        and "paid" in str(p.get("value")).lower()
        for p in properties
    )
    window = next(
        (
            str(p.get("value"))
            for p in properties
            if isinstance(p, dict) and p.get("property_id") == "context_window"
        ),
        "",
    )
    if requires_paid:
        cost_cls = CostClassification.PAID
        elig_status = FreeEligibilityStatus.PAID
        notes = "Cloudflare model metadata indicates paid billing requirement."
    else:
        cost_cls = CostClassification.FREE_TIER_UNVERIFIED
        elig_status = FreeEligibilityStatus.FREE_WITH_CONDITIONS
        notes = (
            "Documented 10,000-neuron daily free allocation applies to eligible models; "
            "verify account tier and model-specific billing before assuming zero cost."
        )

    info = ModelProfileInfo(
        provider_type="cloudflare",
        model_id=model_id,
        display_name=model_id,
        context_limit=int(window) if window.isdecimal() and int(window) > 0 else None,
        max_output=None,
        capabilities=ModelCapabilities(
            tool_calling=None,
            structured_output=None,
            streaming=True,
            code_generation=True,
            supported_profiles=(
                TaskProfile.SMALL_WORKER,
                TaskProfile.DOCUMENTATION,
                TaskProfile.CODE_EXPLANATION,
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
        provider_type="cloudflare",
        model_id=model_id,
        status=elig_status if configured else FreeEligibilityStatus.NOT_CONFIGURED,
        docs_url=CLOUDFLARE_DOCS_URL,
        free_quota_info="10,000 neurons/day documented free tier (subject to model eligibility).",
        confidence=QuotaConfidence.OBSERVED if configured else QuotaConfidence.UNKNOWN,
        notes=notes,
    )
    return info, eligibility
