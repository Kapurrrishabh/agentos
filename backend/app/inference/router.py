"""Deterministic multi-stage model router with persisted explanations and fallback ranking."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.models import RoutingDecision
from app.inference.budget_manager import BudgetManager
from app.inference.capability_manager import CapabilityManager
from app.inference.config import InferenceConfig
from app.inference.rate_limiter import RateLimiter
from app.inference.registry import InferenceModelRegistry
from app.inference.schemas.capability import (
    CostClassification,
    PrivacyPolicy,
    RoutingMode,
    TaskProfile,
    TaskTier,
)
from app.inference.schemas.model import ModelProfileInfo
from app.inference.schemas.request import RoutingRequirement
from app.routing.metrics import ModelMetricsCollector

TASK_TYPE_TO_PROFILE: dict[str, TaskProfile] = {
    "small_worker": TaskProfile.SMALL_WORKER,
    "code_generation": TaskProfile.CODE_GENERATION,
    "test_generation": TaskProfile.TEST_GENERATION,
    "code_review": TaskProfile.CODE_REVIEW,
    "documentation": TaskProfile.DOCUMENTATION,
    "general_reasoning": TaskProfile.GENERAL_REASONING,
}


class RouteCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_type: str
    model_id: str
    score: float
    breakdown: dict[str, float] = Field(default_factory=dict)
    cost_classification: str
    execution_location: str


class RoutePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: RoutingMode
    selected: RouteCandidate | None = None
    ranked_candidates: list[RouteCandidate] = Field(default_factory=list)
    excluded: list[dict[str, str]] = Field(default_factory=list)
    reason: str = ""
    escalate_to_coding_agent: bool = False
    decision_id: str | None = None


class InferenceRouter:
    def __init__(
        self,
        db: Session,
        *,
        config: InferenceConfig | None = None,
        registry: InferenceModelRegistry | None = None,
        rate_limiter: RateLimiter | None = None,
        budget_manager: BudgetManager | None = None,
        capability_manager: CapabilityManager | None = None,
    ) -> None:
        self.db = db
        self.config = config or InferenceConfig()
        self.registry = registry or InferenceModelRegistry(db)
        self.rate_limiter = rate_limiter or RateLimiter(db)
        self.budget_manager = budget_manager or BudgetManager(db, self.config.paid_api_usage)
        self.capability_manager = capability_manager or CapabilityManager()
        self.metrics = ModelMetricsCollector(db)

    def set_mode(self, mode: RoutingMode) -> RoutingMode:
        self.config.default_mode = mode
        return mode

    def _cost_score(self, model: ModelProfileInfo, mode: RoutingMode) -> float:
        base = {
            CostClassification.FREE_LOCAL: 100.0,
            CostClassification.FREE_TIER_VERIFIED: 90.0,
            CostClassification.FREE_TIER_UNVERIFIED: 60.0,
            CostClassification.UNKNOWN: 45.0,
            CostClassification.PAID: 15.0,
        }[model.cost_classification]
        if mode == RoutingMode.ECONOMY:
            return base
        if mode == RoutingMode.QUALITY:
            return 50.0 + (base * 0.2)
        return base

    def _quality_score(self, model: ModelProfileInfo, complexity: str) -> float:
        if model.quality_score is not None:
            return max(0.0, min(100.0, model.quality_score))
        # Use honest size heuristic only when no measured quality score exists
        size = model.size_bytes or 0
        if model.execution_location == "hosted":
            return 78.0 if complexity == "high" else 72.0
        if size >= 2_000_000_000:
            return 68.0
        if size >= 1_000_000_000:
            return 58.0
        return 48.0 if complexity == "low" else 35.0

    def _speed_score(self, model: ModelProfileInfo) -> float:
        if model.avg_latency_seconds is not None:
            return max(10.0, min(100.0, 100.0 - model.avg_latency_seconds * 10.0))
        if model.execution_location == "hosted":
            return 75.0
        size = model.size_bytes or 0
        if size and size <= 1_000_000_000:
            return 85.0
        if size and size <= 2_500_000_000:
            return 65.0
        return 45.0

    def _weights_for_mode(self, mode: RoutingMode) -> dict[str, float]:
        if mode == RoutingMode.ECONOMY:
            return {"capability": 0.25, "cost": 0.45, "quality": 0.15, "speed": 0.15}
        if mode == RoutingMode.QUALITY:
            return {"capability": 0.30, "cost": 0.05, "quality": 0.50, "speed": 0.15}
        if mode == RoutingMode.LOCAL:
            return {"capability": 0.35, "cost": 0.20, "quality": 0.20, "speed": 0.25}
        if mode == RoutingMode.HOSTED:
            return {"capability": 0.30, "cost": 0.20, "quality": 0.30, "speed": 0.20}
        return {"capability": 0.30, "cost": 0.25, "quality": 0.25, "speed": 0.20}

    def route(
        self,
        requirement: RoutingRequirement,
        *,
        models: list[ModelProfileInfo] | None = None,
        request_id: str | None = None,
        persist: bool = True,
        exclude_pairs: set[tuple[str, str]] | None = None,
    ) -> RoutePlan:
        """Select the best eligible model deterministically and optionally persist explanation."""
        mode = requirement.mode or self.config.default_mode
        candidates = models if models is not None else self.registry.list_models(enabled_only=True)
        profile = requirement.profile or TASK_TYPE_TO_PROFILE.get(requirement.task_type.lower())
        required_total = requirement.input_tokens_estimate + requirement.max_output_tokens
        skipped = exclude_pairs or set()

        eligible: list[ModelProfileInfo] = []
        excluded: list[dict[str, str]] = []

        for model in candidates:
            pair = (model.provider_type, model.model_id)
            if pair in skipped:
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": "already_tried",
                    }
                )
                continue

            if mode == RoutingMode.MANUAL:
                if (
                    requirement.preferred_provider
                    and model.provider_type != requirement.preferred_provider
                ):
                    excluded.append(
                        {
                            "provider": model.provider_type,
                            "model": model.model_id,
                            "reason": "manual_provider_mismatch",
                        }
                    )
                    continue
                if requirement.preferred_model and model.model_id != requirement.preferred_model:
                    excluded.append(
                        {
                            "provider": model.provider_type,
                            "model": model.model_id,
                            "reason": "manual_model_mismatch",
                        }
                    )
                    continue
                if not requirement.preferred_provider and not requirement.preferred_model:
                    excluded.append(
                        {
                            "provider": model.provider_type,
                            "model": model.model_id,
                            "reason": "manual_mode_requires_explicit_selection",
                        }
                    )
                    continue

            if (
                mode in {RoutingMode.LOCAL, RoutingMode.LOCAL_ONLY}
                and model.execution_location != "local"
            ):
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": "local_mode_only",
                    }
                )
                continue
            if (
                mode in {RoutingMode.HOSTED, RoutingMode.HOSTED_FREE_ONLY}
                and model.execution_location != "hosted"
            ):
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": "hosted_mode_only",
                    }
                )
                continue
            if mode in {
                RoutingMode.FREE_ONLY,
                RoutingMode.HOSTED_FREE_ONLY,
            } and model.cost_classification not in {
                CostClassification.FREE_LOCAL,
                CostClassification.FREE_TIER_VERIFIED,
            }:
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": f"strict_free_only_blocks:{model.cost_classification.value}",
                    }
                )
                continue

            if (
                requirement.task_tier == TaskTier.L4
                and model.execution_location == "local"
                and (model.size_bytes is None or model.size_bytes < 4_000_000_000)
            ):
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": "l4_task_exceeds_small_local_model_capability",
                    }
                )
                continue

            if requirement.privacy == PrivacyPolicy.LOCAL_ONLY and model.privacy_tier != "local":
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": "privacy_local_only",
                    }
                )
                continue

            # Local memory safeguard for 8 GB Apple Silicon Macs
            if (
                model.execution_location == "local"
                and model.size_bytes is not None
                and model.size_bytes > self.config.ollama.max_model_bytes
            ):
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": f"exceeds_local_memory_limit:{model.size_bytes}",
                    }
                )
                continue

            # Context and output limits
            if model.context_limit is not None and required_total > model.context_limit:
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": f"context_limit:{model.context_limit}",
                    }
                )
                continue
            if model.max_output is not None and requirement.max_output_tokens > model.max_output:
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": f"max_output_limit:{model.max_output}",
                    }
                )
                continue

            # Rate-limit / cooldown availability
            rl_ok, rl_reason = self.rate_limiter.is_available(model.provider_type, model.model_id)
            if not rl_ok:
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": rl_reason or "rate_limited",
                    }
                )
                continue

            # Capabilities check
            cap_ok, cap_reasons = self.capability_manager.satisfies(
                model, requirement.required_capabilities
            )
            if not cap_ok:
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": ",".join(cap_reasons),
                    }
                )
                continue

            # Budget / paid API enforcement
            budget_ok, budget_reason = self.budget_manager.check_model_allowed(
                model,
                budget_policy=requirement.budget_policy,
                requested_tokens=required_total,
                task_id=requirement.task_id,
                max_estimated_cost_usd=requirement.max_estimated_cost_usd,
            )
            if not budget_ok:
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": budget_reason or "budget_blocked",
                    }
                )
                continue

            eligible.append(model)

        weights = self._weights_for_mode(mode)
        ranked: list[RouteCandidate] = []
        for model in eligible:
            stats = self.metrics.stats_for(model.provider_type, model.model_id)
            cap_s = self.capability_manager.profile_match_score(model, profile)
            cost_s = self._cost_score(model, mode)
            qual_s = self._quality_score(model, requirement.complexity)
            speed_s = (
                max(10.0, min(100.0, 100.0 - stats.avg_latency_seconds * 10.0))
                if (model.avg_latency_seconds is None and stats.avg_latency_seconds is not None)
                else self._speed_score(model)
            )
            reliability_bonus = (
                round((stats.reliability_score - 50.0) * 0.1, 2)
                if stats.reliability_score is not None and stats.total_runs >= 2
                else 0.0
            )
            privacy_bonus = (
                5.0
                if requirement.privacy == PrivacyPolicy.LOCAL_PREFERRED
                and model.privacy_tier == "local"
                else 0.0
            )
            total = (
                weights["capability"] * cap_s
                + weights["cost"] * cost_s
                + weights["quality"] * qual_s
                + weights["speed"] * speed_s
                + privacy_bonus
                + reliability_bonus
            )
            ranked.append(
                RouteCandidate(
                    provider_type=model.provider_type,
                    model_id=model.model_id,
                    score=round(total, 2),
                    breakdown={
                        "capability": round(cap_s, 1),
                        "cost": round(cost_s, 1),
                        "quality": round(qual_s, 1),
                        "speed": round(speed_s, 1),
                        "privacy_bonus": privacy_bonus,
                        "reliability_bonus": reliability_bonus,
                    },
                    cost_classification=model.cost_classification.value,
                    execution_location=model.execution_location,
                )
            )

        ranked.sort(key=lambda c: (-c.score, c.provider_type, c.model_id))
        selected = ranked[0] if ranked else None
        escalate = selected is None and (
            mode == RoutingMode.PREMIUM_ESCALATION or requirement.task_tier == TaskTier.L4
        )

        if selected is not None:
            reason = (
                f"mode={mode.value}: selected {selected.provider_type}:{selected.model_id} "
                f"(score={selected.score}, cost={selected.cost_classification})"
            )
        else:
            reason = f"mode={mode.value}: no eligible inference model ({len(excluded)} excluded)"
            if escalate:
                reason += "; escalate to senior coding agent"

        decision_id: str | None = None
        if persist:
            row = RoutingDecision(
                task_id=requirement.task_id,
                request_id=request_id,
                routing_mode=mode.value,
                selected_provider=selected.provider_type if selected else None,
                selected_model=selected.model_id if selected else None,
                ranking_json=[c.model_dump(mode="json") for c in ranked],
                excluded_json=excluded,
                selection_reason=reason,
                estimated_cost=0.0
                if (selected and selected.cost_classification == "free_local")
                else None,
            )
            self.db.add(row)
            self.db.commit()
            self.db.refresh(row)
            decision_id = row.id

        return RoutePlan(
            mode=mode,
            selected=selected,
            ranked_candidates=ranked,
            excluded=excluded,
            reason=reason,
            escalate_to_coding_agent=escalate,
            decision_id=decision_id,
        )

    def explain_task(self, task_id: str) -> list[RoutingDecision]:
        return (
            self.db.query(RoutingDecision)
            .filter(RoutingDecision.task_id == task_id)
            .order_by(RoutingDecision.created_at.desc())
            .all()
        )
