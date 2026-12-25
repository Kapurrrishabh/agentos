"""Deterministic multi-stage model router with persisted explanations and fallback ranking."""

from __future__ import annotations

import math
import re

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.models import RoutingDecision, Task
from app.inference.budget_manager import BudgetManager
from app.inference.capability_manager import CapabilityManager
from app.inference.config import InferenceConfig
from app.inference.free_models import can_be_approved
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
from app.routing.metrics import ModelMetricsCollector, ModelPerformanceStats

# Reasons that can clear by themselves. Anything else means no worker can take this task.
_TRANSIENT_EXCLUSIONS = ("rate_limited", "cooldown", "_exhausted", "daily_", "monthly_")

_PARAMETER_SIZE_RE = re.compile(r"^\s*([\d.]+)\s*([KMBT])\s*$", re.I)
_PARAMETER_UNITS = {"K": 1e-6, "M": 1e-3, "B": 1.0, "T": 1e3}


# The same program from the same description, on 25 December 2026: the core of a booking service,
# with 33 hidden checks. The size of a model says little across generations: 27 billion parameters
# got 32 of 33 at each of three tries, and 120 billion wrote what did not start. This is only where
# a model begins. What it does in the person's own projects soon counts for more.
_MEASURED = (
    (re.compile(r"qwen3\.8-27b", re.I), 92.0),
    (re.compile(r"gemini-3\.8-flash", re.I), 90.0),
    (re.compile(r"gemini-3\.5-flash-lite", re.I), 86.0),
    (re.compile(r"gpt-oss-120b", re.I), 62.0),
    (re.compile(r"gpt-oss-20b", re.I), 50.0),
)


# Below that, what it writes costs more than it saves. The tests of the weakest demanded what no
# rule says. The core of a server by the next one forgot the page and used a library that was not
# there, and a senior wrote most of it again. Waiting a minute for a better one is cheaper.
WRITES_CODE = {"code_generation": 65.0, "test_generation": 55.0}


LEAST_BILLIONS_FOR_CODE = 7.0  # Below that, nobody has to measure whether it can write programs.


def _measured(model_id: str) -> float | None:
    return next((score for name, score in _MEASURED if name.search(model_id)), None)


def _is_tiny(model: ModelProfileInfo) -> bool:
    size = parameter_billions(model)
    return size is not None and size < LEAST_BILLIONS_FOR_CODE


def _too_weak_for(task_type: str | None, model: ModelProfileInfo, others: bool = True) -> bool:
    """``others``: larger free models are set up. They may be busy, and waiting is better then.

    Whoever has only a tiny model keeps what it writes. A senior reads it anyway.
    """
    least = WRITES_CODE.get(task_type or "")
    if least is None:
        return False
    if (known := _measured(model.model_id)) is not None:
        return known < least
    return others and _is_tiny(model)


def parameter_billions(model: ModelProfileInfo) -> float | None:
    """Parse ``parameter_size`` such as ``999.89M`` or ``8.0B`` into billions."""
    match = _PARAMETER_SIZE_RE.match(model.parameter_size or "")
    if match is None:
        # Hosted providers often give the size only in the name, as in "llama-3.3-70b".
        named = re.search(r"(?<![\w.])(\d{1,4}(?:\.\d+)?)b(?![a-z0-9])", model.model_id, re.I)
        return float(named.group(1)) if named else None
    try:
        return float(match.group(1)) * _PARAMETER_UNITS[match.group(2).upper()]
    except ValueError:
        return None


# After this many judged answers of one kind, a model that mostly fails at it is left out.
ENOUGH_SAMPLES = 4
# A free try costs a few seconds. The senior turn it may save costs 17,000 tokens and more.
POOR_PASS_RATE = 0.25
# Listed by hosted providers next to chat models, but made for speech, pictures, search or safety.
_NOT_FOR_CHAT = re.compile(
    r"whisper|transcri|speech|(?:^|[^a-z])tts(?:[^a-z]|$)|orpheus|parakeet|melotts|"
    r"(?:^|[^a-z])(?:live|audio|aura|asr|riva)(?:[^a-z]|$)|"
    r"guard|moderation|nsfw|safety|reward|embed|rerank|(?:^|[^a-z])bge(?:[^a-z]|$)|retriev|"
    r"image|imagen|(?:^|[^a-z])veo|flux|diffusion|dreamshaper|lyria|resnet|detr|"
    r"sora|nano-banana|video|learnlm|translat|m2m100|bart|distilbert|(?:^|[^a-z])(?:aqa|clip|ocr)(?:[^a-z]|$)|computer-use",
    re.I,
)


def is_chat_model(model: ModelProfileInfo) -> bool:
    """Whether ``model`` answers in text, judged by its name. Model lists rarely say it."""
    return _NOT_FOR_CHAT.search(model.model_id) is None


def can_work_now(model: ModelProfileInfo) -> bool:
    """Whether a model answers in text, says how much it accepts, and is free or allowed."""
    free = {CostClassification.FREE_LOCAL, CostClassification.FREE_TIER_VERIFIED}
    return bool(
        model.context_limit and is_chat_model(model) and model.cost_classification in free
    )


def could_be_used(model: ModelProfileInfo) -> bool:
    """Whether a model answers in text, says how much it accepts, and is or can be free."""
    return bool(
        can_work_now(model)
        or (model.context_limit and is_chat_model(model) and can_be_approved(model))
    )


def estimated_local_memory_bytes(model: ModelProfileInfo, context_tokens: int) -> int | None:
    """Estimate weights plus KV cache for a local model, or ``None`` when size is unknown.

    The KV cache is taken as 15% of the weights per 4096 context tokens. That is above the
    computed value for the small and mid-size models checked (gemma3 1B, Llama 3 8B).
    """
    if model.size_bytes is None or model.size_bytes <= 0:
        return None
    return int(model.size_bytes * (1 + 0.15 * context_tokens / 4096))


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


def explained(decision: RoutingDecision) -> list[str]:
    """A decision in lines for a person: who was chosen, who was not and why, how it went."""
    chosen = ":".join(p for p in (decision.selected_provider, decision.selected_model) if p)
    outcome = decision.outcome_json or {}
    lines = [f"Chosen: {chosen or 'nobody'}. {decision.selection_reason}"]
    others = [
        ":".join(str(item[key]) for key in ("provider", "model") if item.get(key))
        + f" ({item.get('reason') or 'no reason noted'})"
        for item in decision.excluded_json or []
    ]
    if others:
        more = f" and {len(others) - 5} more" if len(others) > 5 else ""
        lines.append(f"Not possible: {'; '.join(others[:5])}{more}")
    if outcome.get("status"):
        why = outcome.get("issues") or outcome.get("error")
        why = " ".join(map(str, why)) if isinstance(why, list) else why
        lines.append(f"Result: {outcome['status']}" + (f". {why}" if why else ""))
    if outcome.get("gate") == "topic_check":
        lines.append("Asked to compare the answer with the question, not to answer it.")
    return lines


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

    def _quality_score(
        self,
        model: ModelProfileInfo,
        complexity: str,
        stats: ModelPerformanceStats | None = None,
    ) -> float:
        """A guess for models without results, moved toward what was measured.

        File size is not used: quantization changes it without changing what the model knows.
        """
        if model.quality_score is not None:
            return max(0.0, min(100.0, model.quality_score))
        billions, known = parameter_billions(model), _measured(model.model_id)
        if known is not None:
            prior = known
        elif billions is None:
            # Hosted catalogs hold far larger models than an 8 GB Mac can run.
            prior = 70.0 if model.execution_location == "hosted" else 40.0
        else:
            # 1B scores 45, 8B 66, 70B 88: each doubling adds 7 points.
            prior = max(20.0, min(95.0, 45.0 + 7.0 * math.log2(max(billions, 0.1))))
        if complexity == "high":
            prior -= 10.0
        if stats is None or stats.quality_pass_rate is None:
            return prior
        if stats.task_samples:
            # What it did on this kind of task says more than what it did on others.
            weight = stats.task_samples / (stats.task_samples + 5)
            prior = (1 - weight) * prior + weight * (stats.task_pass_rate or 0.0) * 100.0
        # Ten judged results outweigh the prior equally; a few results move it only a little.
        weight = stats.quality_samples / (stats.quality_samples + 10)
        return (1 - weight) * prior + weight * stats.quality_pass_rate * 100.0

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

    def _weights_for_mode(
        self, mode: RoutingMode, complexity: str = "medium"
    ) -> dict[str, float]:
        if complexity == "high" and mode in {RoutingMode.BALANCED, RoutingMode.FREE_ONLY}:
            # Being fast, free and close by does not help if the answer is wrong.
            return {"capability": 0.25, "cost": 0.15, "quality": 0.45, "speed": 0.15}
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
        # Only for whole files. A question is better answered by a tiny model than by nobody.
        larger = requirement.whole_files and any(
            item.cost_classification == CostClassification.FREE_TIER_VERIFIED and not _is_tiny(item)
            for item in candidates
        )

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

            if not is_chat_model(model):
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": "not_a_chat_model",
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

            # Whoever wants only models on this Mac takes what there is.
            local_only = requirement.privacy == PrivacyPolicy.LOCAL_ONLY or mode in {
                RoutingMode.LOCAL,
                RoutingMode.LOCAL_ONLY,
            }
            weak = not local_only and _too_weak_for(requirement.task_type, model, larger)
            if weak and mode != RoutingMode.MANUAL:
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": f"too_weak_for:{requirement.task_type}",
                    }
                )
                continue

            stats = self.metrics.stats_for(
                model.provider_type, model.model_id, requirement.task_type
            )
            if (
                stats.task_samples >= ENOUGH_SAMPLES
                and (stats.task_pass_rate or 0.0) < POOR_PASS_RATE
                and mode != RoutingMode.MANUAL
            ):
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": f"measured_quality_too_low:{requirement.task_type}"
                        f":{stats.task_pass_rate:.0%}_of_{stats.task_samples}",
                    }
                )
                continue

            # Context windows must be known to make a safe admission decision. Reserve
            # at least 20% (bounded to 512..2048 tokens) for output, then honor a
            # larger caller-requested completion budget when one was supplied.
            if model.context_limit is None or model.context_limit <= 0:
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": "CONTEXT_LIMIT_UNKNOWN",
                    }
                )
                continue
            window = model.context_limit
            if model.execution_location == "local":
                # AgentOS starts local models with a bounded context, so budget against that.
                window = min(window, self.config.ollama.max_context_tokens)
            output_reserve = min(2048, max(512, (window + 4) // 5))
            required_output = max(requirement.max_output_tokens, output_reserve)
            if requirement.input_tokens_estimate + required_output > window:
                excluded.append(
                    {
                        "provider": model.provider_type,
                        "model": model.model_id,
                        "reason": f"context_limit:{window}",
                    }
                )
                continue

            if model.execution_location == "local":
                memory = estimated_local_memory_bytes(model, window)
                limit = self.config.ollama.max_model_bytes
                # A model of unknown size is never loaded automatically.
                if memory is None and mode != RoutingMode.MANUAL:
                    memory_reason = "LOCAL_MEMORY_UNKNOWN"
                elif memory is not None and memory > limit:
                    memory_reason = f"exceeds_local_memory_limit:{memory}"
                else:
                    memory_reason = None
                if memory_reason is not None:
                    excluded.append(
                        {
                            "provider": model.provider_type,
                            "model": model.model_id,
                            "reason": memory_reason,
                        }
                    )
                    continue
            needed_output = requirement.least_output_tokens or requirement.max_output_tokens
            if model.max_output is not None and needed_output > model.max_output:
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

        weights = self._weights_for_mode(mode, requirement.complexity)
        ranked: list[RouteCandidate] = []
        for model in eligible:
            stats = self.metrics.stats_for(
                model.provider_type, model.model_id, requirement.task_type
            )
            cap_s = self.capability_manager.profile_match_score(model, profile)
            cost_s = self._cost_score(model, mode)
            qual_s = self._quality_score(model, requirement.complexity, stats)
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
        blockers = [item["reason"] for item in excluded if item["reason"] != "already_tried"]
        no_worker_fits = bool(blockers) and not any(
            token in reason for reason in blockers for token in _TRANSIENT_EXCLUSIONS
        )
        escalate = selected is None and (
            mode == RoutingMode.PREMIUM_ESCALATION
            or requirement.task_tier == TaskTier.L4
            or no_worker_fits
            or not candidates
        )

        if selected is not None:
            reason = (
                f"mode={mode.value}: selected {selected.provider_type}:{selected.model_id} "
                f"(score={selected.score}, cost={selected.cost_classification})"
            )
        else:
            why = ", ".join(sorted({item["reason"] for item in excluded})[:3])
            reason = f"mode={mode.value}: no eligible inference model ({len(excluded)} excluded"
            reason += f": {why})" if why else ")"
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
                outcome_json={
                    "policy": {
                        "mode": mode.value,
                        "budget": requirement.budget_policy.value,
                        "privacy": requirement.privacy.value,
                    },
                    "task_type": requirement.task_type,
                    "status": "chosen" if selected else "nobody",
                },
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
        """All decisions for a task, its steps and the subtasks that models worked on."""
        found, level = {task_id}, {task_id}
        while level:
            below = self.db.query(Task.id).filter(Task.parent_task_id.in_(level))
            level = {key for (key,) in below} - found
            found |= level
        return (
            self.db.query(RoutingDecision)
            .filter(RoutingDecision.task_id.in_(found))
            .order_by(RoutingDecision.created_at.desc())
            .all()
        )
