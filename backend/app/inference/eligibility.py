"""Evidence-based free-model eligibility engine with strict zero-cost gating."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from app.inference.schemas.capability import CostClassification
from app.inference.schemas.model import ModelProfileInfo
from app.models.provider import QuotaConfidence


def _utc_now() -> datetime:
    return datetime.now(UTC)


class FreeEligibilityStatus(StrEnum):
    FREE_VERIFIED = "FREE_VERIFIED"
    FREE_WITH_CONDITIONS = "FREE_WITH_CONDITIONS"
    TRIAL_CREDITS = "TRIAL_CREDITS"
    PAID = "PAID"
    UNKNOWN = "UNKNOWN"
    NOT_CONFIGURED = "NOT_CONFIGURED"
    TEMPORARILY_EXHAUSTED = "TEMPORARILY_EXHAUSTED"
    ACCESS_DENIED = "ACCESS_DENIED"
    DISABLED = "DISABLED"


class EligibilityRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_type: str
    model_id: str
    account_ref: str | None = None
    status: FreeEligibilityStatus = FreeEligibilityStatus.UNKNOWN
    pricing_prompt_usd: float | None = None
    pricing_completion_usd: float | None = None
    docs_url: str | None = None
    payment_method_required: bool | None = None
    billing_required: bool | None = None
    free_quota_info: str | None = None
    confidence: QuotaConfidence = QuotaConfidence.UNKNOWN
    rate_limit_info: str | None = None
    last_verified_at: datetime = Field(default_factory=_utc_now)
    expires_at: datetime | None = None
    notes: str = ""


class EligibilityEngine:
    """Deterministically classifies whether a model endpoint is genuinely free-eligible."""

    def __init__(self, *, default_ttl_seconds: int = 3600) -> None:
        self.default_ttl_seconds = max(60, default_ttl_seconds)

    def evaluate(
        self,
        model: ModelProfileInfo,
        *,
        pricing_prompt_usd: float | None = None,
        pricing_completion_usd: float | None = None,
        docs_url: str | None = None,
        payment_method_required: bool | None = None,
        billing_required: bool | None = None,
        free_quota_info: str | None = None,
        account_ref: str | None = None,
        has_conditions: bool = False,
        is_trial_credits: bool = False,
        notes: str = "",
    ) -> EligibilityRecord:
        now = datetime.now(UTC)
        expires = now + timedelta(seconds=self.default_ttl_seconds)

        if (
            model.execution_location == "local"
            or model.cost_classification == CostClassification.FREE_LOCAL
        ):
            return EligibilityRecord(
                provider_type=model.provider_type,
                model_id=model.model_id,
                account_ref=account_ref or "local",
                status=FreeEligibilityStatus.FREE_VERIFIED,
                pricing_prompt_usd=0.0,
                pricing_completion_usd=0.0,
                docs_url=docs_url or "https://docs.ollama.com/",
                payment_method_required=False,
                billing_required=False,
                free_quota_info="Local hardware execution; zero API credit charge.",
                confidence=QuotaConfidence.VERIFIED,
                last_verified_at=now,
                expires_at=expires,
                notes=notes or "Local Ollama model.",
            )

        if is_trial_credits:
            return EligibilityRecord(
                provider_type=model.provider_type,
                model_id=model.model_id,
                account_ref=account_ref,
                status=FreeEligibilityStatus.TRIAL_CREDITS,
                pricing_prompt_usd=pricing_prompt_usd,
                pricing_completion_usd=pricing_completion_usd,
                docs_url=docs_url,
                payment_method_required=payment_method_required,
                billing_required=billing_required,
                free_quota_info=free_quota_info,
                confidence=QuotaConfidence.OBSERVED,
                last_verified_at=now,
                expires_at=expires,
                notes=notes or "Trial credits are not recurring free capacity.",
            )

        if (
            (pricing_prompt_usd is not None and pricing_prompt_usd > 0.0)
            or (pricing_completion_usd is not None and pricing_completion_usd > 0.0)
            or model.cost_classification == CostClassification.PAID
        ):
            return EligibilityRecord(
                provider_type=model.provider_type,
                model_id=model.model_id,
                account_ref=account_ref,
                status=FreeEligibilityStatus.PAID,
                pricing_prompt_usd=pricing_prompt_usd,
                pricing_completion_usd=pricing_completion_usd,
                docs_url=docs_url,
                payment_method_required=payment_method_required,
                billing_required=True if billing_required is None else billing_required,
                free_quota_info=free_quota_info,
                confidence=QuotaConfidence.VERIFIED,
                last_verified_at=now,
                expires_at=expires,
                notes=notes or "Non-zero pricing; excluded in strict FREE_ONLY mode.",
            )

        if (
            pricing_prompt_usd is not None
            and pricing_completion_usd is not None
            and pricing_prompt_usd == 0.0
            and pricing_completion_usd == 0.0
        ):
            status = (
                FreeEligibilityStatus.FREE_WITH_CONDITIONS
                if has_conditions
                else FreeEligibilityStatus.FREE_VERIFIED
            )
            return EligibilityRecord(
                provider_type=model.provider_type,
                model_id=model.model_id,
                account_ref=account_ref,
                status=status,
                pricing_prompt_usd=0.0,
                pricing_completion_usd=0.0,
                docs_url=docs_url,
                payment_method_required=payment_method_required,
                billing_required=billing_required,
                free_quota_info=free_quota_info,
                confidence=QuotaConfidence.VERIFIED
                if not has_conditions
                else QuotaConfidence.OBSERVED,
                last_verified_at=now,
                expires_at=expires,
                notes=notes or "Catalog reports 0.0 prompt and 0.0 completion pricing.",
            )

        if model.cost_classification == CostClassification.FREE_TIER_VERIFIED:
            status = (
                FreeEligibilityStatus.FREE_WITH_CONDITIONS
                if has_conditions
                else FreeEligibilityStatus.FREE_VERIFIED
            )
            return EligibilityRecord(
                provider_type=model.provider_type,
                model_id=model.model_id,
                account_ref=account_ref,
                status=status,
                docs_url=docs_url,
                payment_method_required=payment_method_required,
                billing_required=billing_required,
                free_quota_info=free_quota_info,
                confidence=QuotaConfidence.VERIFIED,
                last_verified_at=now,
                expires_at=expires,
                notes=notes or "Verified free-tier model.",
            )

        if model.cost_classification == CostClassification.FREE_TIER_UNVERIFIED:
            return EligibilityRecord(
                provider_type=model.provider_type,
                model_id=model.model_id,
                account_ref=account_ref,
                status=FreeEligibilityStatus.FREE_WITH_CONDITIONS
                if has_conditions
                else FreeEligibilityStatus.UNKNOWN,
                docs_url=docs_url,
                payment_method_required=payment_method_required,
                billing_required=billing_required,
                free_quota_info=free_quota_info,
                confidence=QuotaConfidence.UNKNOWN,
                last_verified_at=now,
                expires_at=expires,
                notes=notes or "Free-tier availability is unverified for this account.",
            )

        return EligibilityRecord(
            provider_type=model.provider_type,
            model_id=model.model_id,
            account_ref=account_ref,
            status=FreeEligibilityStatus.UNKNOWN,
            docs_url=docs_url,
            payment_method_required=payment_method_required,
            billing_required=billing_required,
            free_quota_info=free_quota_info,
            confidence=QuotaConfidence.UNKNOWN,
            last_verified_at=now,
            expires_at=expires,
            notes=notes or "Insufficient evidence to verify zero-cost eligibility.",
        )

    @staticmethod
    def is_allowed_in_strict_free(
        record: EligibilityRecord,
        *,
        conditions_satisfied: bool = False,
    ) -> tuple[bool, str]:
        if record.status == FreeEligibilityStatus.FREE_VERIFIED:
            return True, "free_verified"
        if record.status == FreeEligibilityStatus.FREE_WITH_CONDITIONS:
            if conditions_satisfied:
                return True, "free_with_conditions_satisfied"
            return False, "free_conditions_unverified"
        return False, f"eligibility_blocked:{record.status.value.lower()}"
