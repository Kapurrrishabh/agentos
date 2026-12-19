"""Bounded inference worker pool coordinating router, semaphores, retries, and fallback."""

from __future__ import annotations

import asyncio

from sqlalchemy.orm import Session

from app.inference.base import InferenceError, InferenceProvider
from app.inference.budget_manager import BudgetManager
from app.inference.config import InferenceConfig
from app.inference.queue import InferenceQueue
from app.inference.rate_limiter import RateLimiter
from app.inference.registry import InferenceModelRegistry
from app.inference.router import InferenceRouter, RoutePlan
from app.inference.schemas.model import ModelProfileInfo, WorkerStatus
from app.inference.schemas.request import ChatMessage, InferenceRequest, RoutingRequirement
from app.inference.schemas.response import InferenceResponse
from app.inference.usage_tracker import UsageTracker


class NoEligibleModelError(RuntimeError):
    """Raised when no inference model satisfies task requirements and policies."""

    def __init__(self, message: str, route_plan: RoutePlan | None = None) -> None:
        super().__init__(message)
        self.route_plan = route_plan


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
    ) -> None:
        self.db = db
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
    ) -> tuple[InferenceResponse, RoutePlan]:
        """Route, dispatch under concurrency guards, track usage, and fall back safely on error."""
        tried: set[tuple[str, str]] = set()
        last_error: InferenceError | None = None
        last_plan: RoutePlan | None = None

        for attempt_idx in range(max_fallbacks):
            plan = self.router.route(
                requirement,
                models=models,
                request_id=request_id,
                persist=True,
                exclude_pairs=tried,
            )
            last_plan = plan
            if plan.selected is None:
                break

            candidate = plan.selected
            tried.add((candidate.provider_type, candidate.model_id))
            adapter = self.adapters.get(candidate.provider_type)
            if adapter is None:
                continue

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
                max_output_tokens=requirement.max_output_tokens,
                response_format=response_format,  # type: ignore[arg-type]
                tools=list(tools or []),
            )

            try:
                response = await self._execute_single(
                    adapter=adapter,
                    request=req,
                    routing_mode=plan.mode.value,
                )
                return response, plan
            except InferenceError as exc:
                last_error = exc
                if exc.info.rate_limited:
                    self.rate_limiter.record_rate_limit(
                        provider_type=candidate.provider_type,
                        model_id=candidate.model_id,
                        limit_type="429",
                        response_code=exc.info.status_code,
                        retry_after_seconds=exc.info.retry_after_seconds,
                        snapshot=exc.info.rate_limit,
                    )
                # Do NOT blindly retry quota-exhausted providers — fall through to next candidate
                continue

        if last_error is not None:
            raise last_error
        raise NoEligibleModelError(
            last_plan.reason if last_plan else "No eligible inference model found",
            route_plan=last_plan,
        )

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

        async with self._global_sem:
            async with provider_sem:
                self._active_counts[provider_type] = self._active_counts.get(provider_type, 0) + 1
                try:
                    for attempt in range(max_attempts):
                        run = self.usage_tracker.start_run(
                            request_id=request.request_id,
                            provider_type=provider_type,
                            model_id=request.model_id,
                            routing_mode=routing_mode,
                            task_id=request.task_id,
                            retry_count=attempt,
                        )
                        try:
                            response = await adapter.generate(request)
                            self.rate_limiter.record_snapshot(
                                provider_type, response.rate_limit, model_id=request.model_id
                            )
                            self.usage_tracker.complete_run(run, response)
                            return response
                        except InferenceError as exc:
                            self.usage_tracker.fail_run(run, exc.info)
                            # Never retry quota-exhausted or non-retryable errors on same model
                            if (
                                not exc.info.retryable
                                or exc.info.rate_limited
                                or exc.info.quota_exhausted
                                or attempt + 1 >= max_attempts
                            ):
                                raise
                            delay = self.config.retries.base_delay_seconds * (
                                (2**attempt) if self.config.retries.exponential_backoff else 1
                            )
                            if delay > 0:
                                await asyncio.sleep(delay)
                finally:
                    self._active_counts[provider_type] = max(
                        0, self._active_counts.get(provider_type, 1) - 1
                    )
        raise RuntimeError("Unreachable inference retry exit")
