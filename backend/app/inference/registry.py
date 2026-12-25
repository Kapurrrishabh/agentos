"""Inference model registry keeping inference providers separate from coding-agent sessions."""

from __future__ import annotations

from collections.abc import Container
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.provider_rows import db_get_or_create_provider
from app.database.models import ModelProfile, Provider
from app.inference.capability_manager import CapabilityManager
from app.inference.capability_probe import ProbeRecord
from app.inference.free_models import approved_models, effective_cost
from app.inference.schemas.capability import (
    BillingStatus,
    CostClassification,
)
from app.inference.schemas.model import InferenceHealth, ModelProfileInfo

INFERENCE_PROVIDER_TYPES = (
    "ollama",
    "groq",
    "gemini",
    "sambanova",
    "openrouter",
    "cloudflare",
    "nvidia_nim",
)


class InferenceModelRegistry:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.capability_manager = CapabilityManager()

    def upsert_provider_health(self, health: InferenceHealth) -> Provider:
        provider = (
            self.db.query(Provider)
            .filter(Provider.provider_type == health.provider_type)
            .one_or_none()
        )
        auth_status = "AUTHENTICATED" if health.authenticated else "UNAUTHENTICATED"
        mapped_health = (
            health.status if health.status in {"HEALTHY", "DEGRADED", "OFFLINE"} else "UNKNOWN"
        )
        caps = {
            "category": "inference",
            "sdk_installed": health.sdk_installed,
            "version": health.version,
            "status_detail": health.status,
            "message": health.message,
            "billing": health.billing.model_dump(mode="json"),
        }
        if provider is None:
            provider = Provider(
                provider_type=health.provider_type,
                display_name=health.provider_type.title(),
                health_status=mapped_health,
                authentication_status=auth_status,
                capabilities_json=caps,
                concurrency_limit=1,
                enabled=True,
                last_health_check=datetime.now(UTC),
            )
            self.db.add(provider)
            try:
                self.db.commit()
            except IntegrityError:
                # Another window has just written the same provider for the first time.
                self.db.rollback()
                provider = self.db.query(Provider).filter_by(provider_type=health.provider_type)
                return provider.one()
        else:
            existing_caps = dict(provider.capabilities_json or {})
            existing_caps.update(caps)
            provider.health_status = mapped_health
            provider.authentication_status = auth_status
            provider.capabilities_json = existing_caps
            provider.last_health_check = datetime.now(UTC)
            self.db.add(provider)
        self.db.commit()
        self.db.refresh(provider)
        return provider

    def upsert_model(self, info: ModelProfileInfo) -> ModelProfile:
        provider = db_get_or_create_provider(
            self.db, provider_type=info.provider_type, display_name=info.provider_type.title(),
            capabilities_json={"category": "inference"},
        )  # fmt: skip

        row = (
            self.db.query(ModelProfile)
            .filter(
                ModelProfile.provider_id == provider.id,
                ModelProfile.model_id == info.model_id,
            )
            .one_or_none()
        )
        caps_payload = {
            **self.capability_manager.to_storage_dict(info.capabilities),
            "quantization": info.quantization,
            "usage_tracking_available": info.usage_tracking_available,
            "billing": info.billing.model_dump(mode="json"),
        }
        now = datetime.now(UTC)
        if row is None:
            row = ModelProfile(
                provider_id=provider.id,
                model_id=info.model_id,
                display_name=info.display_name,
                capabilities_json=caps_payload,
                context_limit=info.context_limit,
                max_output=info.max_output,
                execution_location=info.execution_location,
                cost_classification=info.cost_classification.value,
                privacy_tier=info.privacy_tier,
                parameter_size=info.parameter_size,
                size_bytes=info.size_bytes,
                enabled=True,
                last_verified_at=info.verified_at or now,
                created_at=now,
                updated_at=now,
            )
            self.db.add(row)
        else:
            row.display_name = info.display_name
            probes = (row.capabilities_json or {}).get("probes")
            row.capabilities_json = {**caps_payload, **({"probes": probes} if probes else {})}
            row.context_limit = info.context_limit
            row.max_output = info.max_output
            row.execution_location = info.execution_location
            row.cost_classification = info.cost_classification.value
            row.privacy_tier = info.privacy_tier
            row.parameter_size = info.parameter_size
            row.size_bytes = info.size_bytes
            row.last_verified_at = info.verified_at or now
            row.updated_at = now
            self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row

    def list_models(
        self,
        *,
        provider_type: str | None = None,
        enabled_only: bool = True,
    ) -> list[ModelProfileInfo]:
        query = self.db.query(ModelProfile, Provider).join(
            Provider, ModelProfile.provider_id == Provider.id
        )
        if provider_type is not None:
            query = query.filter(Provider.provider_type == provider_type)
        if enabled_only:
            query = query.filter(ModelProfile.enabled.is_(True), Provider.enabled.is_(True))
        rows = query.order_by(Provider.provider_type.asc(), ModelProfile.model_id.asc()).all()
        approved = approved_models(self.db)
        return [self._to_info(model, provider, approved) for model, provider in rows]

    def get_model(
        self, model_id: str, *, provider_type: str | None = None
    ) -> ModelProfileInfo | None:
        query = (
            self.db.query(ModelProfile, Provider)
            .join(Provider, ModelProfile.provider_id == Provider.id)
            .filter(ModelProfile.model_id == model_id)
        )
        if provider_type is not None:
            query = query.filter(Provider.provider_type == provider_type)
        row = query.first()
        if row is None:
            return None
        return self._to_info(row[0], row[1], approved_models(self.db))

    def _to_info(
        self,
        model: ModelProfile,
        provider: Provider,
        approved: Container[tuple[str, str]],
    ) -> ModelProfileInfo:
        raw_caps = dict(model.capabilities_json or {})
        billing_raw = raw_caps.pop("billing", None)
        quant = raw_caps.pop("quantization", None)
        usage_avail = raw_caps.pop("usage_tracking_available", None)
        billing = (
            BillingStatus.model_validate(billing_raw)
            if isinstance(billing_raw, dict)
            else BillingStatus()
        )
        probes = raw_caps.pop("probes", None)
        caps = self.capability_manager.from_storage_dict(raw_caps)
        try:
            cost_cls = CostClassification(model.cost_classification)
        except ValueError:
            cost_cls = CostClassification.UNKNOWN
        info = ModelProfileInfo(
            provider_type=provider.provider_type,
            model_id=model.model_id,
            display_name=model.display_name,
            context_limit=model.context_limit,
            max_output=model.max_output,
            capabilities=caps,
            execution_location=model.execution_location,  # type: ignore[arg-type]
            cost_classification=cost_cls,
            privacy_tier=model.privacy_tier,  # type: ignore[arg-type]
            parameter_size=model.parameter_size,
            size_bytes=model.size_bytes,
            quantization=str(quant) if quant is not None else None,
            usage_tracking_available=bool(usage_avail) if usage_avail is not None else None,
            billing=billing,
            verified_at=model.last_verified_at,
        )
        # What the provider said stays stored as it is, so that an approval can end.
        cost = effective_cost(info, (provider.provider_type, model.model_id) in approved)
        return self._apply_probes(info.model_copy(update={"cost_classification": cost}), probes)

    @staticmethod
    def _apply_probes(info: ModelProfileInfo, probes: object) -> ModelProfileInfo:
        """Fill in capabilities that the provider left undeclared, from recent probes only."""
        updates: dict[str, bool] = {}
        for raw in probes.values() if isinstance(probes, dict) else ():
            try:
                record = ProbeRecord.model_validate(raw)
            except ValueError:
                continue
            verdict = record.verdict_for(info)
            if verdict is not None and getattr(info.capabilities, record.capability) is None:
                updates[record.capability] = verdict
        if not updates:
            return info
        return info.model_copy(
            update={"capabilities": info.capabilities.model_copy(update=updates)}
        )

    def record_probe(self, info: ModelProfileInfo, record: ProbeRecord) -> None:
        row = (
            self.db.query(ModelProfile)
            .join(Provider, ModelProfile.provider_id == Provider.id)
            .filter(
                Provider.provider_type == info.provider_type,
                ModelProfile.model_id == info.model_id,
            )
            .one()
        )
        stored = dict(row.capabilities_json or {})
        probes = {**(stored.get("probes") or {}), record.capability: record.model_dump(mode="json")}
        row.capabilities_json = {**stored, "probes": probes}
        self.db.commit()
