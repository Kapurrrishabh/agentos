"""Reusable provider onboarding service for CLI setup, connection, and future native TUI."""

from __future__ import annotations

import platform
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.credentials.manager import CredentialManager, CredentialMetadata
from app.credentials.registry import (
    ConnectionState,
    ProviderCategory,
    ProviderConnectionRegistry,
    ProviderDescriptor,
    ResearchCredentialVerifier,
)
from app.credentials.security import CredentialValidationError, KeychainBackendStatus
from app.database.models import ModelEligibility, RateLimitEvent
from app.inference.base import InferenceProvider
from app.inference.config import InferenceConfig
from app.inference.discovery import build_default_inference_providers
from app.inference.eligibility import EligibilityEngine, FreeEligibilityStatus
from app.inference.free_models import APPROVAL, withdraw_approvals
from app.inference.registry import InferenceModelRegistry
from app.inference.schemas.capability import CostClassification, RoutingMode
from app.inference.schemas.model import ModelProfileInfo
from app.providers.discovery import ProviderDiscovery, discover_providers
from app.routing.senior_pool import SeniorPool
from app.security.policy_config import PolicyConfigError
from app.security.policy_service import PolicyService


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ProviderStatusReport(BaseModel):
    """Unified non-secret connection, health, capability, and eligibility status."""

    model_config = ConfigDict(extra="forbid")

    provider_type: str
    display_name: str
    category: ProviderCategory
    connection_state: ConnectionState
    additional_states: list[ConnectionState] = Field(default_factory=list)
    authenticated: bool = False
    healthy: bool = False
    session_ready: bool = False
    eligibility_status: FreeEligibilityStatus = FreeEligibilityStatus.NOT_CONFIGURED
    billing_bucket: str
    quota_summary: str = "Quota unknown"
    auth_source: str = "none"
    execution_implemented: bool = True
    capabilities_summary: dict[str, object] = Field(default_factory=dict)
    detail: str = ""
    missing_suggestion: str | None = None
    discovered_model_count: int = 0
    docs_url: str = ""


class SetupDiscoveryReport(BaseModel):
    """Full grouped report produced by `agentos setup` discovery."""

    model_config = ConfigDict(extra="forbid")

    platform: str
    keychain_status: KeychainBackendStatus
    routing_mode: RoutingMode
    free_only_enforced: bool
    paid_api_enabled: bool
    coding_agents: list[ProviderStatusReport] = Field(default_factory=list)
    inference_providers: list[ProviderStatusReport] = Field(default_factory=list)
    research_providers: list[ProviderStatusReport] = Field(default_factory=list)
    ollama_models: list[str] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)


def _load_routing_mode() -> RoutingMode:
    """The saved policy is the only source. Audit rows are history and change nothing."""
    try:
        return RoutingMode(PolicyService().load().routing_mode.lower())
    except (PolicyConfigError, ValueError, OSError):
        return RoutingMode.FREE_ONLY


def _map_cost_to_eligibility(models: list[ModelProfileInfo]) -> FreeEligibilityStatus:
    if not models:
        return FreeEligibilityStatus.UNKNOWN
    statuses = {m.cost_classification for m in models}
    if CostClassification.FREE_LOCAL in statuses:
        return FreeEligibilityStatus.FREE_VERIFIED
    if CostClassification.FREE_TIER_VERIFIED in statuses:
        return FreeEligibilityStatus.FREE_VERIFIED
    if CostClassification.FREE_TIER_UNVERIFIED in statuses:
        return FreeEligibilityStatus.FREE_WITH_CONDITIONS
    if CostClassification.PAID in statuses:
        return FreeEligibilityStatus.PAID
    return FreeEligibilityStatus.UNKNOWN


def _eligibility_to_state(status: FreeEligibilityStatus) -> ConnectionState | None:
    return {
        FreeEligibilityStatus.FREE_VERIFIED: ConnectionState.FREE_VERIFIED,
        FreeEligibilityStatus.FREE_WITH_CONDITIONS: ConnectionState.FREE_WITH_CONDITIONS,
        FreeEligibilityStatus.PAID: ConnectionState.PAID,
        FreeEligibilityStatus.TEMPORARILY_EXHAUSTED: ConnectionState.TEMPORARILY_EXHAUSTED,
        FreeEligibilityStatus.ACCESS_DENIED: ConnectionState.ACCESS_DENIED,
        FreeEligibilityStatus.NOT_CONFIGURED: ConnectionState.NOT_CONFIGURED,
    }.get(status)


class ProviderOnboardingService:
    """Orchestrates discovery, secure connection, testing, and inspection across providers."""

    def __init__(
        self,
        session: Session,
        *,
        credential_manager: CredentialManager | None = None,
        registry: ProviderConnectionRegistry | None = None,
        config: InferenceConfig | None = None,
        coding_discoverer: Callable[[], Awaitable[list[ProviderDiscovery]]] | None = None,
        inference_providers_factory: (
            Callable[..., dict[str, InferenceProvider]] | None
        ) = None,
        research_verifier: ResearchCredentialVerifier | None = None,
        eligibility_engine: EligibilityEngine | None = None,
    ) -> None:
        self.session = session
        self.credentials = credential_manager or CredentialManager(session)
        self.registry = registry or ProviderConnectionRegistry()
        self.config = config or InferenceConfig()
        self._coding_discoverer = coding_discoverer or discover_providers
        self._inference_providers_factory = (
            inference_providers_factory or build_default_inference_providers
        )
        self._research_verifier = research_verifier or ResearchCredentialVerifier()
        self._eligibility = eligibility_engine or EligibilityEngine()

    def _build_inference_adapters(self) -> dict[str, InferenceProvider]:
        try:
            return self._inference_providers_factory(
                self.config,
                credential_manager=self.credentials,
            )
        except TypeError:
            return self._inference_providers_factory()

    def _persist_model_eligibility(
        self,
        model: ModelProfileInfo,
        status: FreeEligibilityStatus,
        *,
        notes: str = "",
    ) -> None:
        now = _utc_now()
        row = (
            self.session.query(ModelEligibility)
            .filter(
                ModelEligibility.provider_type == model.provider_type,
                ModelEligibility.model_id == model.model_id,
            )
            .first()
        )
        conditions = {
            "execution_location": model.execution_location,
            "cost_classification": model.cost_classification.value,
            "notes": notes,
        }
        confidence = (
            "VERIFIED"
            if status == FreeEligibilityStatus.FREE_VERIFIED
            else (
                "OBSERVED"
                if status
                in {
                    FreeEligibilityStatus.FREE_WITH_CONDITIONS,
                    FreeEligibilityStatus.PAID,
                    FreeEligibilityStatus.TRIAL_CREDITS,
                }
                else "UNKNOWN"
            )
        )
        if row is None:
            row = ModelEligibility(
                provider_type=model.provider_type,
                model_id=model.model_id,
                account_ref="local" if model.execution_location == "local" else None,
                status=status.value,
                conditions_json=conditions,
                confidence=confidence,
                checked_at=now,
            )
            self.session.add(row)
        else:
            approval = (row.conditions_json or {}).get(APPROVAL)
            row.status = status.value
            row.conditions_json = {**conditions, **({APPROVAL: approval} if approval else {})}
            row.confidence = confidence
            row.checked_at = now
        self.session.commit()

    def _coding_report(
        self,
        desc: ProviderDescriptor,
        discovery: ProviderDiscovery | None,
    ) -> ProviderStatusReport:
        if discovery is None:
            return ProviderStatusReport(
                provider_type=desc.provider_type,
                display_name=desc.display_name,
                category=desc.category,
                connection_state=ConnectionState.NOT_CONFIGURED,
                eligibility_status=FreeEligibilityStatus.NOT_CONFIGURED,
                billing_bucket=desc.billing_bucket,
                quota_summary="Quota unknown",
                auth_source="native_cli",
                execution_implemented=desc.execution_implemented,
                detail="CLI/SDK not detected.",
                missing_suggestion=desc.missing_suggestion,
                docs_url=desc.docs_url,
            )
        installed = bool(discovery.executable_path)
        auth_ok = discovery.authentication == "AUTHENTICATED"
        additional: list[ConnectionState] = []
        if auth_ok:
            primary = ConnectionState.AUTHENTICATED
            additional.append(ConnectionState.SESSION_READY)
            if installed:
                additional.append(ConnectionState.HEALTHY)
            additional.append(ConnectionState.QUOTA_UNKNOWN)
            elig = FreeEligibilityStatus.FREE_WITH_CONDITIONS
            suggestion = None
        elif installed:
            primary = (
                ConnectionState.SIGNED_OUT
                if discovery.authentication == "UNAUTHENTICATED"
                else ConnectionState.INSTALLED
            )
            elig = FreeEligibilityStatus.NOT_CONFIGURED
            suggestion = desc.missing_suggestion
        else:
            primary = ConnectionState.NOT_CONFIGURED
            elig = FreeEligibilityStatus.NOT_CONFIGURED
            suggestion = desc.missing_suggestion

        self.credentials.record_native_auth(
            desc.provider_type,
            desc.category.value,
            auth_method="native_cli",
            status="authenticated" if auth_ok else "not_configured",
            metadata={
                "version": discovery.version,
                "acp_supported": discovery.acp_supported,
                "billing_bucket": desc.billing_bucket,
            },
        )
        return ProviderStatusReport(
            provider_type=desc.provider_type,
            display_name=desc.display_name,
            category=desc.category,
            connection_state=primary,
            additional_states=additional,
            authenticated=auth_ok,
            healthy=installed and auth_ok,
            session_ready=installed and auth_ok,
            eligibility_status=elig,
            billing_bucket=desc.billing_bucket,
            quota_summary="Subscription quota unknown (separate from metered API billing)",
            auth_source="native_cli",
            execution_implemented=desc.execution_implemented,
            capabilities_summary={
                "installed": installed,
                "version": discovery.version or "unknown",
                "acp_supported": discovery.acp_supported,
                "usage_supported": discovery.usage_supported,
            },
            detail=self.credentials.redactor.redact(
                f"auth={discovery.authentication}, version={discovery.version or 'unknown'}"
            ),
            missing_suggestion=suggestion,
            docs_url=desc.docs_url,
        )

    async def _inference_report(
        self,
        desc: ProviderDescriptor,
        adapter: InferenceProvider,
        *,
        discover_models: bool = True,
    ) -> tuple[ProviderStatusReport, list[str]]:
        ptype = desc.provider_type
        ollama_models: list[str] = []
        additional: list[ConnectionState] = []

        # Determine credential state without leaking secrets.
        cred_source = "local_daemon" if ptype == "ollama" else "missing"
        any_expired = False
        if desc.credential_fields:
            sources: list[str] = []
            for spec in desc.credential_fields:
                value, src = self.credentials.retrieve_credential(
                    ptype,
                    authorized_provider=ptype,
                    credential_name=spec.credential_name,
                    env_var=spec.env_var,
                    fallback_env_vars=spec.fallback_env_vars,
                )
                sources.append(src)
                if src == "expired":
                    any_expired = True
                if value:
                    self.credentials.redactor.register(value)
            if any(s == "keychain" for s in sources):
                cred_source = "keychain"
            elif any(s.startswith("env_var:") for s in sources):
                cred_source = next(s for s in sources if s.startswith("env_var:"))
            elif any_expired:
                cred_source = "expired"
            elif any(s == "revoked" for s in sources):
                cred_source = "revoked"
            else:
                cred_source = "missing"

        if any_expired:
            return (
                ProviderStatusReport(
                    provider_type=ptype,
                    display_name=desc.display_name,
                    category=desc.category,
                    connection_state=ConnectionState.CREDENTIAL_EXPIRED,
                    eligibility_status=FreeEligibilityStatus.NOT_CONFIGURED,
                    billing_bucket=desc.billing_bucket,
                    quota_summary="Quota unknown",
                    auth_source="expired",
                    execution_implemented=desc.execution_implemented,
                    detail="Stored credential has expired; rotate with `agentos connect`.",
                    missing_suggestion=desc.missing_suggestion,
                    docs_url=desc.docs_url,
                ),
                ollama_models,
            )

        if ptype != "ollama" and cred_source in {"missing", "revoked"}:
            return (
                ProviderStatusReport(
                    provider_type=ptype,
                    display_name=desc.display_name,
                    category=desc.category,
                    connection_state=ConnectionState.NOT_CONFIGURED,
                    eligibility_status=FreeEligibilityStatus.NOT_CONFIGURED,
                    billing_bucket=desc.billing_bucket,
                    quota_summary="Quota unknown",
                    auth_source="none",
                    execution_implemented=desc.execution_implemented,
                    detail="No credential configured.",
                    missing_suggestion=desc.missing_suggestion,
                    docs_url=desc.docs_url,
                ),
                ollama_models,
            )

        model_registry = InferenceModelRegistry(self.session)
        models: list[ModelProfileInfo] = []
        try:
            health = await adapter.health_check()
            model_registry.upsert_provider_health(health)
        except Exception as exc:
            msg = self.credentials.redactor.redact(f"Health check failed: {exc}")
            return (
                ProviderStatusReport(
                    provider_type=ptype,
                    display_name=desc.display_name,
                    category=desc.category,
                    connection_state=ConnectionState.NOT_CONFIGURED
                    if cred_source in {"missing", "revoked"}
                    else ConnectionState.NOT_RUNNING
                    if ptype == "ollama"
                    else ConnectionState.CONNECTED,
                    eligibility_status=FreeEligibilityStatus.UNKNOWN,
                    billing_bucket=desc.billing_bucket,
                    quota_summary="Quota unknown",
                    auth_source=cred_source,
                    execution_implemented=desc.execution_implemented,
                    detail=msg,
                    missing_suggestion=desc.missing_suggestion,
                    docs_url=desc.docs_url,
                ),
                ollama_models,
            )

        msg_safe = self.credentials.redactor.redact(health.message or "")
        lower_msg = msg_safe.lower()
        auth_ok = bool(health.authenticated)
        healthy = health.status == "HEALTHY"

        if not healthy and (
            "401" in lower_msg or "403" in lower_msg or "unauthorized" in lower_msg
        ):
            return (
                ProviderStatusReport(
                    provider_type=ptype,
                    display_name=desc.display_name,
                    category=desc.category,
                    connection_state=ConnectionState.ACCESS_DENIED,
                    eligibility_status=FreeEligibilityStatus.ACCESS_DENIED,
                    billing_bucket=desc.billing_bucket,
                    quota_summary="Quota unknown",
                    auth_source=cred_source,
                    execution_implemented=desc.execution_implemented,
                    detail=msg_safe or "Authentication rejected by provider.",
                    missing_suggestion=desc.missing_suggestion,
                    docs_url=desc.docs_url,
                ),
                ollama_models,
            )

        if not healthy and (
            "429" in lower_msg or "rate limit" in lower_msg or "quota" in lower_msg
        ):
            return (
                ProviderStatusReport(
                    provider_type=ptype,
                    display_name=desc.display_name,
                    category=desc.category,
                    connection_state=ConnectionState.TEMPORARILY_EXHAUSTED,
                    additional_states=[ConnectionState.AUTHENTICATED] if auth_ok else [],
                    authenticated=auth_ok,
                    eligibility_status=FreeEligibilityStatus.TEMPORARILY_EXHAUSTED,
                    billing_bucket=desc.billing_bucket,
                    quota_summary="Temporarily exhausted (429 / quota limit)",
                    auth_source=cred_source,
                    execution_implemented=desc.execution_implemented,
                    detail=msg_safe or "Rate limit or quota reached.",
                    docs_url=desc.docs_url,
                ),
                ollama_models,
            )

        if healthy and auth_ok and discover_models:
            try:
                models = await adapter.discover_models()
                for model in models:
                    model_registry.upsert_model(model)
                    record = self._eligibility.evaluate(
                        model,
                        docs_url=desc.docs_url or None,
                    )
                    self._persist_model_eligibility(model, record.status, notes=record.notes)
                    if ptype == "ollama":
                        ollama_models.append(model.model_id)
            except Exception as exc:
                msg_safe = self.credentials.redactor.redact(f"{msg_safe} model_discovery={exc}")

        if healthy and auth_ok:
            elig = (
                FreeEligibilityStatus.FREE_VERIFIED
                if ptype == "ollama"
                else _map_cost_to_eligibility(models)
            )
            primary = ConnectionState.HEALTHY
            additional.extend([ConnectionState.AUTHENTICATED, ConnectionState.CONNECTED])
            elig_state = _eligibility_to_state(elig)
            if elig_state and elig_state not in additional:
                additional.append(elig_state)
            if ptype != "ollama":
                additional.append(ConnectionState.QUOTA_UNKNOWN)
            if desc.credential_fields:
                self.credentials.mark_verified(
                    ptype,
                    status="healthy",
                    credential_name=desc.credential_fields[0].credential_name,
                    metadata={"model_count": len(models), "eligibility": elig.value},
                )
            elif ptype == "ollama":
                self.credentials.record_native_auth(
                    ptype,
                    desc.category.value,
                    auth_method="local_daemon",
                    status="healthy",
                    metadata={"model_count": len(models)},
                )
            return (
                ProviderStatusReport(
                    provider_type=ptype,
                    display_name=desc.display_name,
                    category=desc.category,
                    connection_state=primary,
                    additional_states=additional,
                    authenticated=True,
                    healthy=True,
                    session_ready=True,
                    eligibility_status=elig,
                    billing_bucket=desc.billing_bucket,
                    quota_summary=(
                        "Local hardware (no API quota)"
                        if ptype == "ollama"
                        else "Quota unknown (FREE_ONLY blocks unknown pricing)"
                    ),
                    auth_source=cred_source,
                    execution_implemented=desc.execution_implemented,
                    discovered_model_count=len(models),
                    capabilities_summary={
                        "sdk_installed": health.sdk_installed,
                        "models_discovered": len(models),
                    },
                    detail=msg_safe or f"Healthy ({len(models)} models discovered)",
                    docs_url=desc.docs_url,
                ),
                ollama_models,
            )

        return (
            ProviderStatusReport(
                provider_type=ptype,
                display_name=desc.display_name,
                category=desc.category,
                connection_state=ConnectionState.NOT_CONFIGURED
                if not auth_ok and ptype != "ollama"
                else ConnectionState.NOT_RUNNING
                if ptype == "ollama"
                else ConnectionState.CONNECTED,
                authenticated=auth_ok,
                healthy=False,
                eligibility_status=FreeEligibilityStatus.UNKNOWN,
                billing_bucket=desc.billing_bucket,
                quota_summary="Quota unknown",
                auth_source=cred_source,
                execution_implemented=desc.execution_implemented,
                capabilities_summary={"sdk_installed": health.sdk_installed},
                detail=msg_safe or f"Status: {health.status}",
                missing_suggestion=desc.missing_suggestion,
                docs_url=desc.docs_url,
            ),
            ollama_models,
        )

    def _research_report(
        self,
        desc: ProviderDescriptor,
        *,
        override_state: ConnectionState | None = None,
        override_detail: str | None = None,
        authenticated: bool | None = None,
    ) -> ProviderStatusReport:
        ptype = desc.provider_type
        spec = desc.credential_fields[0] if desc.credential_fields else None
        if spec is None:
            return ProviderStatusReport(
                provider_type=ptype,
                display_name=desc.display_name,
                category=desc.category,
                connection_state=ConnectionState.NOT_CONFIGURED,
                eligibility_status=FreeEligibilityStatus.NOT_CONFIGURED,
                billing_bucket=desc.billing_bucket,
                execution_implemented=False,
                detail="No credential field declared.",
                missing_suggestion=desc.missing_suggestion,
                docs_url=desc.docs_url,
            )

        secret, src = self.credentials.retrieve_credential(
            ptype,
            authorized_provider=ptype,
            credential_name=spec.credential_name,
            env_var=spec.env_var,
            fallback_env_vars=spec.fallback_env_vars,
        )
        if src == "expired":
            return ProviderStatusReport(
                provider_type=ptype,
                display_name=desc.display_name,
                category=desc.category,
                connection_state=ConnectionState.CREDENTIAL_EXPIRED,
                eligibility_status=FreeEligibilityStatus.NOT_CONFIGURED,
                billing_bucket=desc.billing_bucket,
                quota_summary="Quota unknown",
                auth_source="expired",
                execution_implemented=False,
                detail="Stored credential expired; rotate with `agentos connect`.",
                missing_suggestion=desc.missing_suggestion,
                docs_url=desc.docs_url,
            )
        if not secret:
            return ProviderStatusReport(
                provider_type=ptype,
                display_name=desc.display_name,
                category=desc.category,
                connection_state=ConnectionState.NOT_CONFIGURED,
                eligibility_status=FreeEligibilityStatus.NOT_CONFIGURED,
                billing_bucket=desc.billing_bucket,
                quota_summary="Quota unknown",
                auth_source="none",
                execution_implemented=False,
                detail="No key saved.",
                missing_suggestion=desc.missing_suggestion,
                docs_url=desc.docs_url,
            )

        state = override_state or ConnectionState.CONNECTED
        detail = override_detail or (
            f"Key saved. Search uses it once allowed: agentos models allow-search {ptype}"
        )
        is_auth = authenticated if authenticated is not None else (
            state == ConnectionState.AUTHENTICATED
        )
        return ProviderStatusReport(
            provider_type=ptype,
            display_name=desc.display_name,
            category=desc.category,
            connection_state=state,
            additional_states=[ConnectionState.QUOTA_UNKNOWN],
            authenticated=is_auth,
            healthy=False,  # Only a real search shows that it works.
            session_ready=False,
            eligibility_status=FreeEligibilityStatus.UNKNOWN,
            billing_bucket=desc.billing_bucket,
            quota_summary="Quota unknown",
            auth_source=src,
            execution_implemented=False,
            capabilities_summary={"execution_status": "deferred_phase_3"},
            detail=self.credentials.redactor.redact(detail),
            docs_url=desc.docs_url,
        )

    async def discover_all(self) -> SetupDiscoveryReport:
        keychain = self.credentials.check_backend()
        routing_mode = _load_routing_mode()
        free_only = routing_mode == RoutingMode.FREE_ONLY

        coding_discovered = await self._coding_discoverer()
        coding_map = {item.provider_type: item for item in coding_discovered}
        coding_reports = [
            self._coding_report(desc, coding_map.get(desc.provider_type))
            for desc in self.registry.list_all(ProviderCategory.CODING_AGENT)
        ]

        adapters = self._build_inference_adapters()
        inference_reports: list[ProviderStatusReport] = []
        ollama_models: list[str] = []
        for desc in self.registry.list_all(ProviderCategory.INFERENCE):
            adapter = adapters.get(desc.provider_type)
            if adapter is None:
                continue
            try:
                report, discovered_ollama = await self._inference_report(
                    desc, adapter, discover_models=True
                )
                inference_reports.append(report)
                ollama_models.extend(discovered_ollama)
            finally:
                await adapter.close()

        research_reports = [
            self._research_report(desc)
            for desc in self.registry.list_all(ProviderCategory.RESEARCH)
        ]

        suggestions: list[str] = []
        if not any(r.authenticated for r in research_reports) and not any(
            r.connection_state == ConnectionState.CONNECTED for r in research_reports
        ):
            suggestions.append(
                "Multi-source web research requires a configured search provider. "
                "Connect one now (`agentos connect tavily`) or continue using the "
                "available local project knowledge."
            )
        if not any(r.healthy for r in inference_reports if r.provider_type == "ollama"):
            suggestions.append(
                "Local Ollama is not currently reachable; start Ollama to enable zero-cost "
                "local inference."
            )
        if not keychain.is_secure:
            suggestions.append(
                f"Secure OS Keychain unavailable ({keychain.reason}). Hosted API keys "
                "cannot be stored until a secure backend is available."
            )

        return SetupDiscoveryReport(
            platform=platform.system(),
            keychain_status=keychain,
            routing_mode=routing_mode,
            free_only_enforced=free_only,
            paid_api_enabled=self.config.paid_api_usage.enabled,
            coding_agents=coding_reports,
            inference_providers=inference_reports,
            research_providers=research_reports,
            ollama_models=ollama_models,
            suggestions=suggestions,
        )

    async def connect_provider(
        self,
        provider_type: str,
        *,
        secrets: dict[str, str] | None = None,
        allow_billable_probe: bool = False,
        expires_at: datetime | None = None,
        actor: str = "cli",
    ) -> ProviderStatusReport:
        desc = self.registry.require(provider_type)
        ptype = desc.provider_type

        if desc.category == ProviderCategory.CODING_AGENT:
            found = {item.provider_type: item for item in await self._coding_discoverer()}
            return self._coding_report(desc, found.get(ptype))

        if ptype == "ollama":
            return await self.test_provider("ollama")

        # Validate & store provided credentials securely in OS Keychain.
        provided = secrets or {}
        # The new key may belong to another account, with billing.
        withdraw_approvals(self.session, ptype, reason="new key")
        if desc.credential_fields:
            for spec in desc.credential_fields:
                value = provided.get(spec.credential_name)
                if value is None:
                    raise CredentialValidationError(
                        f"Missing required credential '{spec.credential_name}' for '{ptype}'."
                    )
                self.credentials.add_credential(
                    ptype,
                    desc.category.value,
                    value,
                    credential_name=spec.credential_name,
                    expires_at=expires_at,
                    metadata={"billing_bucket": desc.billing_bucket},
                    actor=actor,
                )

        # The limits and refusals of the old key say nothing about this one.
        self.session.query(RateLimitEvent).filter_by(provider_type=ptype).delete()
        self.session.commit()
        SeniorPool(self.session).forget_waits(f"{ptype}:")

        if desc.category == ProviderCategory.RESEARCH:
            spec = desc.credential_fields[0]
            key, _ = self.credentials.retrieve_credential(
                ptype,
                authorized_provider=ptype,
                credential_name=spec.credential_name,
                env_var=spec.env_var,
                fallback_env_vars=spec.fallback_env_vars,
            )
            verification = await self._research_verifier.verify(ptype, key or "")
            state_map = {
                "AUTHENTICATED": ConnectionState.AUTHENTICATED,
                "ACCESS_DENIED": ConnectionState.ACCESS_DENIED,
                "TEMPORARILY_EXHAUSTED": ConnectionState.TEMPORARILY_EXHAUSTED,
                "CONNECTED": ConnectionState.CONNECTED,
                "UNAVAILABLE": ConnectionState.CONNECTED,
            }
            state = state_map.get(verification.status, ConnectionState.CONNECTED)
            self.credentials.mark_verified(
                ptype,
                status=verification.status.lower(),
                credential_name=spec.credential_name,
                metadata={"execution_status": verification.execution_status},
            )
            return self._research_report(
                desc,
                override_state=state,
                override_detail=verification.detail,
                authenticated=verification.verified,
            )

        # Inference provider: run ONLY non-billable health + model discovery by default.
        # `allow_billable_probe` is explicitly refused while FREE_ONLY is enforced.
        routing_mode = _load_routing_mode()
        if allow_billable_probe and routing_mode == RoutingMode.FREE_ONLY:
            raise CredentialValidationError(
                "Billable probe refused while FREE_ONLY policy is enforced."
            )

        adapters = self._build_inference_adapters()
        adapter = adapters.get(ptype)
        if adapter is None:
            raise ValueError(f"No inference adapter registered for '{ptype}'.")
        try:
            report, _ = await self._inference_report(desc, adapter, discover_models=True)
            return report
        finally:
            await adapter.close()

    def disconnect_provider(
        self, provider_type: str, *, actor: str = "cli"
    ) -> ProviderStatusReport:
        desc = self.registry.require(provider_type)
        names = tuple(spec.credential_name for spec in desc.credential_fields) or ("api_key",)
        self.credentials.disconnect_provider(
            desc.provider_type, credential_names=names, actor=actor
        )
        withdraw_approvals(self.session, desc.provider_type, reason="disconnected")
        return ProviderStatusReport(
            provider_type=desc.provider_type,
            display_name=desc.display_name,
            category=desc.category,
            connection_state=ConnectionState.NOT_CONFIGURED,
            eligibility_status=FreeEligibilityStatus.NOT_CONFIGURED,
            billing_bucket=desc.billing_bucket,
            auth_source="none",
            execution_implemented=desc.execution_implemented,
            detail="Disconnected; stored credentials revoked from OS Keychain.",
            missing_suggestion=desc.missing_suggestion,
            docs_url=desc.docs_url,
        )

    async def test_provider(self, provider_type: str) -> ProviderStatusReport:
        desc = self.registry.require(provider_type)
        if desc.category == ProviderCategory.CODING_AGENT:
            found = {item.provider_type: item for item in await self._coding_discoverer()}
            return self._coding_report(desc, found.get(desc.provider_type))
        if desc.category == ProviderCategory.RESEARCH:
            spec = desc.credential_fields[0]
            key, src = self.credentials.retrieve_credential(
                desc.provider_type,
                authorized_provider=desc.provider_type,
                credential_name=spec.credential_name,
                env_var=spec.env_var,
                fallback_env_vars=spec.fallback_env_vars,
            )
            if not key:
                return self._research_report(desc)
            verification = await self._research_verifier.verify(desc.provider_type, key)
            state_map = {
                "AUTHENTICATED": ConnectionState.AUTHENTICATED,
                "ACCESS_DENIED": ConnectionState.ACCESS_DENIED,
                "TEMPORARILY_EXHAUSTED": ConnectionState.TEMPORARILY_EXHAUSTED,
                "CONNECTED": ConnectionState.CONNECTED,
            }
            return self._research_report(
                desc,
                override_state=state_map.get(verification.status, ConnectionState.CONNECTED),
                override_detail=verification.detail,
                authenticated=verification.verified,
            )
        adapters = self._build_inference_adapters()
        adapter = adapters.get(desc.provider_type)
        if adapter is None:
            raise ValueError(f"No inference adapter registered for '{desc.provider_type}'.")
        try:
            report, _ = await self._inference_report(desc, adapter, discover_models=True)
            return report
        finally:
            await adapter.close()

    async def test_all(self) -> list[ProviderStatusReport]:
        discovery = await self.discover_all()
        return [
            *discovery.coding_agents,
            *discovery.inference_providers,
            *discovery.research_providers,
        ]

    async def inspect_provider(self, provider_type: str) -> dict[str, object]:
        desc = self.registry.require(provider_type)
        report = await self.test_provider(desc.provider_type)
        cred_meta: list[CredentialMetadata] = self.credentials.get_status(
            desc.provider_type,
            env_var_map=self.registry.env_var_map(),
        )
        models: list[dict[str, object]] = []
        if desc.category == ProviderCategory.INFERENCE:
            model_registry = InferenceModelRegistry(self.session)
            models = [
                {
                    "model_id": m.model_id,
                    "context_limit": m.context_limit,
                    "tool_calling": m.capabilities.tool_calling,
                    "structured_output": m.capabilities.structured_output,
                    "streaming": m.capabilities.streaming,
                    "cost_classification": m.cost_classification.value,
                }
                for m in model_registry.list_models(enabled_only=False)
                if m.provider_type == desc.provider_type
            ]
        return {
            "descriptor": desc.model_dump(mode="json"),
            "status": report.model_dump(mode="json"),
            "credentials": [c.model_dump(mode="json") for c in cred_meta],
            "models": models,
        }
