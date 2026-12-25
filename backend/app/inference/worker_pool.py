"""Bounded inference worker pool coordinating router, semaphores, retries, and fallback."""

from __future__ import annotations

import asyncio
import random
import re

import httpx
from sqlalchemy.orm import Session

from app.core.photo_notes import has_photo_notes
from app.core.resources import AdaptiveResourceManager, ExecutionCategory
from app.core.switched_off import is_off
from app.database.models import RoutingDecision
from app.inference.base import InferenceError, InferenceProvider
from app.inference.budget_manager import BudgetManager
from app.inference.capacity import PLACES
from app.inference.config import InferenceConfig
from app.inference.context_manager import ContextManager
from app.inference.free_models import may_see, withdraw_approvals
from app.inference.queue import InferenceQueue
from app.inference.rate_limiter import NOT_THERE, NOT_THERE_SECONDS, RateLimiter
from app.inference.registry import InferenceModelRegistry
from app.inference.router import InferenceRouter, RoutePlan
from app.inference.schemas.capability import CostClassification
from app.inference.schemas.model import ModelProfileInfo, WorkerStatus
from app.inference.schemas.request import ChatMessage, InferenceRequest, RoutingRequirement
from app.inference.schemas.response import InferenceErrorInfo, InferenceResponse
from app.inference.usage_tracker import UsageTracker

RETRYABLE_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504})
# The account or key is the problem, so every model of that provider would fail the same way.
PROVIDER_WIDE_STATUS_CODES = frozenset({401, 402, 403})
PROVIDER_WIDE_ERROR_CODES = frozenset(
    {
        "authentication_failed",
        "billing_required",
        "invalid_api_key",
        "invalid_credentials",
        "invalid_key",
        "missing_api_key",
        "quota_exhausted",
        "sdk_missing",
    }
)
PERMANENT_ERROR_CODES = PROVIDER_WIDE_ERROR_CODES | {
    "insufficient_memory",
    "model_not_found",
    "policy_denied",
    "prompt_too_large",
}


def is_provider_wide_failure(info: InferenceErrorInfo) -> bool:
    return (
        info.quota_exhausted
        or info.status_code in PROVIDER_WIDE_STATUS_CODES
        or info.code.lower() in PROVIDER_WIDE_ERROR_CODES
    )


MAX_RETRY_AFTER_SECONDS = 2.0
# After the time of a request, for a package that ends it by itself with a better message.
GRACE_SECONDS = 5.0


def is_overloaded(info: InferenceErrorInfo) -> bool:
    """The provider has too much to do, which is common on free plans and soon over."""
    return not info.rate_limited and (info.code == "timeout" or (info.status_code or 0) >= 500)


def is_retryable(info: InferenceErrorInfo) -> bool:
    """Retry only failures that can pass by themselves; a permanent signal always wins."""
    if is_provider_wide_failure(info) or info.code.lower() in PERMANENT_ERROR_CODES:
        return False
    if info.status_code is not None and info.status_code not in RETRYABLE_STATUS_CODES:
        return False
    return info.retryable or info.rate_limited


# A limit of the day is not over in half a minute.
_FOR_TODAY = re.compile(r"\bdaily\b|\bper[ _-]?day\b|PerDay", re.I)
# Cloudflare counts one allocation for all models of an account.
_FOR_ALL_MODELS = re.compile(r"daily free allocation", re.I)
MOST_REFUSALS = 8  # Requests in all, also those that were refused at once.


# Tokens of one answer where a free plan has no tight limit per minute. All others are held to what
# Groq allows, and a page with its script, or ten tests, was cut off there again and again. A senior
# wrote them then.
ROOMY = {"gemini": 12_000}


def _room_for(requirement: RoutingRequirement, model: ModelProfileInfo | None) -> int:
    wanted = requirement.max_output_tokens
    if model is None:
        return wanted
    if requirement.whole_files and model.provider_type in ROOMY:
        if model.cost_classification == CostClassification.FREE_TIER_VERIFIED:
            wanted = max(wanted, ROOMY[model.provider_type])
    return min(wanted, model.max_output or wanted)


class NoEligibleModelError(RuntimeError):
    """Raised when no inference model satisfies task requirements and policies."""

    def __init__(
        self,
        message: str,
        route_plan: RoutePlan | None = None,
        *,
        escalate_to_coding_agent: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.route_plan = route_plan
        self.escalate_to_coding_agent = (
            escalate_to_coding_agent
            if escalate_to_coding_agent is not None
            else bool(route_plan and route_plan.escalate_to_coding_agent)
        )


class InferenceWorkerPool:
    def __init__(
        self,
        db: Session,
        adapters: dict[str, InferenceProvider],
        *,
        config: InferenceConfig | None = None,
        rate_limiter: RateLimiter | None = None,
        budget_manager: BudgetManager | None = None,
        registry: InferenceModelRegistry | None = None,
        resources: AdaptiveResourceManager | None = None,
        project_id: str = "default",
        tokens_per_byte: float | None = None,
    ) -> None:
        self.db = db
        # ``None`` counts with the cautious estimate that all smaller work uses.
        self.tokens_per_byte = tokens_per_byte
        # Shared with everything else that runs in the same terminal.
        self.resources = resources or AdaptiveResourceManager()
        self.project_id = project_id
        self.adapters = adapters
        self.config = config or InferenceConfig()
        self.registry = registry or InferenceModelRegistry(db)
        self.rate_limiter = rate_limiter or RateLimiter(db)
        self.budget_manager = budget_manager or BudgetManager(db, self.config.paid_api_usage)
        self.usage_tracker = UsageTracker(db)
        self.router = InferenceRouter(
            db,
            config=self.config,
            registry=self.registry,
            rate_limiter=self.rate_limiter,
            budget_manager=self.budget_manager,
        )
        self.queue = InferenceQueue()
        self._global_sem = asyncio.Semaphore(self.config.max_total_workers)
        self._provider_sems: dict[str, asyncio.Semaphore] = {
            "ollama": asyncio.Semaphore(self.config.ollama.max_concurrency),
            "groq": asyncio.Semaphore(self.config.groq.max_concurrency),
            "gemini": asyncio.Semaphore(self.config.gemini.max_concurrency),
        }
        self._active_counts: dict[str, int] = {}

    def for_session(self, db: Session) -> InferenceWorkerPool:
        """A pool on another database session that shares the adapters, limits and leases."""
        return InferenceWorkerPool(
            db,
            self.adapters,
            config=self.config,
            resources=self.resources,
            project_id=self.project_id,
        )

    def _provider_semaphore(self, provider_type: str) -> asyncio.Semaphore:
        sem = self._provider_sems.get(provider_type)
        if sem is None:
            sem = asyncio.Semaphore(1)
            self._provider_sems[provider_type] = sem
        return sem

    def status(self) -> list[WorkerStatus]:
        statuses: list[WorkerStatus] = []
        for ptype in self.adapters:
            limit = {
                "ollama": self.config.ollama.max_concurrency,
                "groq": self.config.groq.max_concurrency,
                "gemini": self.config.gemini.max_concurrency,
            }.get(ptype, 1)
            until = self.rate_limiter.cooldown_until(ptype)
            statuses.append(
                WorkerStatus(
                    provider_type=ptype,
                    max_concurrency=limit,
                    active_requests=self._active_counts.get(ptype, 0),
                    queued_requests=sum(
                        1 for item in self.queue.snapshot() if item["provider_type"] == ptype
                    ),
                    in_cooldown=until is not None,
                    cooldown_until=until,
                    healthy=until is None,
                )
            )
        return statuses

    def _route(
        self,
        requirement: RoutingRequirement,
        models: list[ModelProfileInfo] | None,
        request_id: str | None,
        exclude: set[tuple[str, str]],
    ) -> RoutePlan:
        return self.router.route(
            requirement, models=models, request_id=request_id, persist=True, exclude_pairs=exclude
        )

    async def execute_routed(
        self,
        *,
        requirement: RoutingRequirement,
        messages: list[ChatMessage],
        models: list[ModelProfileInfo] | None = None,
        response_format: dict[str, object] | str | None = None,
        tools: list | None = None,
        request_id: str | None = None,
        max_fallbacks: int = 3,
        exclude: set[tuple[str, str]] | None = None,
    ) -> tuple[InferenceResponse, RoutePlan]:
        """Route, dispatch under concurrency guards, track usage, and fall back safely on error."""
        tried: set[tuple[str, str]] = set(exclude or ())
        last_error: InferenceError | None = None
        busy_error: InferenceError | None = None
        last_plan: RoutePlan | None = None
        known_models = models or self.registry.list_models()
        # Budget the real request. A caller's estimate may raise this number, never lower it.
        measured = ContextManager(tokens_per_byte=self.tokens_per_byte).estimate_request_tokens(
            messages, tools=tools or [], response_format=response_format
        )
        requirement = requirement.model_copy(
            update={
                "input_tokens_estimate": max(measured, requirement.input_tokens_estimate)
            }
        )

        if any(has_photo_notes(self.db, t) for t in (requirement.task_id, requirement.texts_of)):
            # What a model has read in a photo goes no further than the photo itself could.
            tried |= {
                (model.provider_type, model.model_id)
                for model in known_models
                if model.execution_location == "hosted"
                and not may_see(model.provider_type, model.model_id)
            }
        if any(message.pictures for message in messages):
            # Here, so that no caller can forget it.
            tried |= {
                (model.provider_type, model.model_id)
                for model in known_models
                if not may_see(model.provider_type, model.model_id)
            }
            needed = [*requirement.required_capabilities, "vision"]
            requirement = requirement.model_copy(
                update={"required_capabilities": list(dict.fromkeys(needed))}
            )

        # Who refuses at once, because of a limit or of the memory, has cost nothing. It counted as
        # one of three tries, and a part was given up while a free account had not been asked.
        asked, attempt_idx = 0, -1
        while asked < max_fallbacks and attempt_idx + 1 < MOST_REFUSALS:
            attempt_idx += 1
            # An account that is busy already comes last, not first again.
            busy = {
                (model.provider_type, model.model_id)
                for model in known_models
                if PLACES.is_full(self.db, model.provider_type)
            }
            plan = self._route(requirement, models, request_id, tried | busy)
            if plan.selected is None and busy:
                plan = self._route(requirement, models, request_id, tried)
            last_plan = plan
            if plan.selected is None:
                break

            candidate = plan.selected
            if (candidate.provider_type, candidate.model_id) in tried:
                break  # Nobody else is left.
            tried.add((candidate.provider_type, candidate.model_id))
            if is_off(self.db, candidate.provider_type):
                continue  # Switched off since the models were listed.
            adapter = self.adapters.get(candidate.provider_type)
            if adapter is None:
                continue
            candidate_model = next(
                (
                    model
                    for model in known_models
                    if model.provider_type == candidate.provider_type
                    and model.model_id == candidate.model_id
                ),
                None,
            )
            verified_tool_calling = (
                candidate_model is not None
                and candidate_model.capabilities.tool_calling is True
            )

            # A schema is only enforced by models known to support it. Others still see the
            # contract in the prompt, and the validator checks the reply either way.
            schema_supported = (
                candidate_model is not None
                and candidate_model.capabilities.structured_output is True
            )

            req = InferenceRequest(
                request_id=f"{request_id}-{attempt_idx}"
                if (request_id and attempt_idx > 0)
                else (
                    request_id
                    or InferenceRequest(model_id=candidate.model_id, messages=messages).request_id
                ),
                model_id=candidate.model_id,
                messages=messages,
                task_id=requirement.task_id,
                max_output_tokens=_room_for(requirement, candidate_model),
                think_little=requirement.think_little,
                timeout_seconds=requirement.timeout_seconds,
                response_format=response_format if schema_supported else None,  # type: ignore[arg-type]
                tool_calling_verified=verified_tool_calling,
                # Tool schemas are only sent when this exact model has a verified
                # tool_calling=True capability. UNKNOWN and False fail closed.
                tools=list(tools or []) if verified_tool_calling else [],
            )

            try:
                with PLACES.chosen(candidate.provider_type):
                    response = await self._execute_single(
                        adapter=adapter,
                        request=req,
                        routing_mode=plan.mode.value,
                    )
                self.note_outcome(
                    plan.decision_id,
                    status="answered",
                    tokens=response.usage.total_tokens,
                    seconds=response.duration_seconds,
                )
                return response, plan
            except InferenceError as exc:
                refused = exc.info.rate_limited or exc.info.code == "insufficient_memory"
                asked += not refused
                # Whoever has to wait is told so. "Too little memory" hid that another account
                # would have been free again within the minute.
                waits = exc.info.rate_limited and _FOR_TODAY.search(exc.info.message) is None
                if waits:
                    busy_error = exc
                last_error = exc
                self.note_outcome(plan.decision_id, status="failed", error=exc.info.code)
                if exc.info.code == "insufficient_memory":
                    # Else it takes one of the few tries of each request, and fails again.
                    self.rate_limiter.record_rate_limit(
                        provider_type=candidate.provider_type,
                        model_id=candidate.model_id,
                        limit_type="memory",
                        response_code=None,
                        retry_after_seconds=120.0,
                    )
                elif exc.info.rate_limited:
                    # A limit of the day belongs to one model. As a "429" it would count as a sign
                    # that the whole account has to rest.
                    today = _FOR_TODAY.search(exc.info.message) is not None
                    same = {candidate.model_id}
                    if today and _FOR_ALL_MODELS.search(exc.info.message):
                        same |= {
                            model.model_id
                            for model in known_models
                            if model.provider_type == candidate.provider_type
                        }
                        tried.update((candidate.provider_type, name) for name in same)
                    for name in sorted(same):
                        self.rate_limiter.record_rate_limit(
                            provider_type=candidate.provider_type,
                            model_id=name,
                            limit_type="today" if today else "429",
                            response_code=exc.info.status_code,
                            retry_after_seconds=exc.info.retry_after_seconds
                            or (3600.0 if today else None),
                            snapshot=exc.info.rate_limit,
                        )
                elif is_overloaded(exc.info) and candidate.provider_type != "ollama":
                    # Otherwise every step would wait for it again.
                    self.rate_limiter.record_rate_limit(
                        provider_type=candidate.provider_type,
                        model_id=candidate.model_id,
                        limit_type="overloaded",
                        response_code=exc.info.status_code,
                        # Who got only a few seconds may just be slow today.
                        retry_after_seconds=(
                            30.0
                            if exc.info.code != "timeout"
                            else 300.0
                            if requirement.timeout_seconds >= 60
                            else 60.0
                        ),
                    )
                elif exc.info.status_code in PROVIDER_WIDE_STATUS_CODES:
                    # The account is refused, for example without a payment method. Asking again
                    # at every step helps nobody. A new key starts afresh.
                    self.rate_limiter.record_rate_limit(
                        provider_type=candidate.provider_type,
                        model_id=candidate.model_id,
                        limit_type="refused",
                        response_code=exc.info.status_code,
                        retry_after_seconds=900.0,
                    )
                    if exc.info.status_code == 402:
                        # It wants money, so it is not what the person allowed as free.
                        withdraw_approvals(
                            self.db, candidate.provider_type, reason="asks for payment"
                        )
                elif exc.info.code == "model_not_found" or exc.info.status_code == 404:
                    # It was taken off the list. Asking for it at every step finds nothing.
                    self.rate_limiter.record_rate_limit(
                        provider_type=candidate.provider_type,
                        model_id=candidate.model_id,
                        limit_type=NOT_THERE,
                        response_code=exc.info.status_code,
                        retry_after_seconds=NOT_THERE_SECONDS,
                    )
                if is_provider_wide_failure(exc.info):
                    tried.update(
                        (m.provider_type, m.model_id)
                        for m in known_models
                        if m.provider_type == candidate.provider_type
                    )
                continue

        if last_error is not None:
            raise busy_error or last_error
        raise NoEligibleModelError(
            last_plan.reason if last_plan else "No eligible inference model found",
            route_plan=last_plan,
        )

    def note_outcome(self, decision_id: str | None, **facts: object) -> None:
        """Add to a routing decision how it went."""
        row = self.db.get(RoutingDecision, decision_id) if decision_id else None
        if row is None:
            return
        known = {key: value for key, value in facts.items() if value is not None}
        row.outcome_json = {**(row.outcome_json or {}), **known}
        self.db.commit()

    async def _execute_single(
        self,
        *,
        adapter: InferenceProvider,
        request: InferenceRequest,
        routing_mode: str,
    ) -> InferenceResponse:
        provider_type = adapter.provider_type
        provider_sem = self._provider_semaphore(provider_type)
        max_attempts = self.config.retries.max_attempts
        retry_started = asyncio.get_running_loop().time()

        local = provider_type == "ollama"
        for attempt in range(max_attempts):
            decision, lease = await self.resources.lease_when_free(
                ExecutionCategory.LOCAL_OLLAMA if local else ExecutionCategory.HOSTED_INFERENCE,
                provider_type=provider_type,
                model_id=request.model_id,
                project_id=self.project_id,
            )
            if lease is None:
                raise InferenceError(
                    InferenceErrorInfo(
                        provider_type=provider_type,
                        code="insufficient_memory" if local else "no_free_slot",
                        message=decision.reason,
                    )
                )
            try:
                run = self.usage_tracker.start_run(
                    request_id=request.request_id,
                    provider_type=provider_type,
                    model_id=request.model_id,
                    routing_mode=routing_mode,
                    task_id=request.task_id,
                    retry_count=attempt,
                )
            except BaseException:
                lease.release()
                raise
            try:
                async with PLACES.turn(self.db, provider_type), self._global_sem:
                    async with provider_sem:
                        self._active_counts[provider_type] = (
                            self._active_counts.get(provider_type, 0) + 1
                        )
                        try:
                            if is_off(self.db, provider_type):
                                # It may have waited minutes for its place.
                                raise InferenceError(
                                    InferenceErrorInfo(
                                        provider_type=provider_type,
                                        code="switched_off",
                                        message=f"{provider_type} was switched off.",
                                    )
                                )
                            # Not every provider's own package has a time limit.
                            response = await asyncio.wait_for(
                                adapter.generate(request), request.timeout_seconds + GRACE_SECONDS
                            )
                        finally:
                            lease.release()  # Never held while waiting for the next attempt.
                            self._active_counts[provider_type] = max(
                                0, self._active_counts.get(provider_type, 1) - 1
                            )
                self.rate_limiter.record_snapshot(
                    provider_type, response.rate_limit, model_id=request.model_id
                )
                self.usage_tracker.complete_run(run, response)
                if (response.usage.actual_cost_usd or 0.0) > 0.0:
                    # Allowed as free, and yet it cost something. Never ask it again.
                    withdraw_approvals(
                        self.db, provider_type, request.model_id, reason="reported a cost"
                    )
                return response
            except asyncio.CancelledError:
                lease.release()
                self.usage_tracker.cancel_run(run)
                raise
            except InferenceError as exc:
                self.usage_tracker.fail_run(run, exc.info)
                if not is_retryable(exc.info) or attempt + 1 >= max_attempts:
                    raise
                if exc.info.rate_limited and not (
                    exc.info.retry_after_seconds is not None
                    and exc.info.retry_after_seconds <= MAX_RETRY_AFTER_SECONDS
                ):
                    raise  # It would be refused again, and that may count against the quota.
                ceiling = min(2.0, self.config.retries.base_delay_seconds * (
                    (2**attempt) if self.config.retries.exponential_backoff else 1
                ))
                delay = random.uniform(0.0, ceiling)
                if exc.info.retry_after_seconds is not None:
                    delay = min(2.0, max(0.0, exc.info.retry_after_seconds))
                remaining = 5.0 - (asyncio.get_running_loop().time() - retry_started)
                if remaining <= 0:
                    raise
                delay = min(delay, remaining)
                if delay > 0:
                    # Both concurrency leases have been released before sleeping.
                    await asyncio.sleep(delay)
            except Exception as exc:
                lease.release()  # Also if it failed before its turn came, such as at the database.
                # A malformed reply must not leave the run recorded as still running.
                late = isinstance(exc, (TimeoutError, httpx.TimeoutException))
                info = InferenceErrorInfo(
                    provider_type=provider_type,
                    code="timeout" if late else "adapter_error",
                    message=(
                        f"{provider_type} did not answer within {request.timeout_seconds:.0f} "
                        "seconds."
                        if late
                        else f"{type(exc).__name__}: {exc}"[:500]
                    ),
                )
                self.usage_tracker.fail_run(run, info)
                raise InferenceError(info) from exc
        raise RuntimeError("Unreachable inference retry exit")
