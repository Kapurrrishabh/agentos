"""Budget, cost-policy, and paid-spend enforcement with truthful UNKNOWN handling."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database.models import WorkerRun
from app.inference.config import SENIOR_REQUESTS, PaidApiUsageConfig
from app.inference.schemas.capability import BudgetPolicy, CostClassification
from app.inference.schemas.model import ModelProfileInfo


class BudgetExceededError(RuntimeError):
    """Raised when an inference request violates configured budget or paid-API policies."""


class BudgetManager:
    def __init__(self, db: Session, config: PaidApiUsageConfig | None = None) -> None:
        self.db = db
        self.config = config or PaidApiUsageConfig()

    def daily_usage(self, *, provider_type: str | None = None) -> dict[str, int]:
        since = datetime.now(UTC) - timedelta(days=1)
        query = self.db.query(
            func.count(WorkerRun.id),
            func.coalesce(func.sum(WorkerRun.total_tokens), 0),
        ).filter(WorkerRun.created_at >= since)
        if provider_type is not None:
            query = query.filter(WorkerRun.provider_type == provider_type)
        reqs, tokens = query.one()
        return {"requests": int(reqs or 0), "tokens": int(tokens or 0)}

    def _last_day(self, provider_type: str, model_id: str) -> list[tuple[datetime, int]]:
        """What counts against the daily limit: work at senior level, or small jobs, never both.

        Otherwise one kind could use up what the other one needs.
        """
        at_senior_level = WorkerRun.request_id.startswith(SENIOR_REQUESTS)
        query = self.db.query(WorkerRun.created_at, WorkerRun.total_tokens).filter(
            WorkerRun.provider_type == provider_type,
            WorkerRun.created_at >= datetime.now(UTC) - timedelta(days=1),
        )
        if self.config.senior:
            query = query.filter(at_senior_level, WorkerRun.model_id == model_id)
        else:
            query = query.filter(~at_senior_level)
        return [(at, tokens or 0) for at, tokens in query.order_by(WorkerRun.created_at)]

    def free_again(self, provider_type: str, model_id: str, tokens: int) -> timedelta:
        """How long until the last 24 hours leave room for a request of ``tokens`` again."""
        now = datetime.now(UTC)
        rows = self._last_day(provider_type, model_id)
        used, requests = sum(count for _at, count in rows), len(rows)
        for at, count in rows:
            used -= count
            requests -= 1
            few = self.config.daily_request_limit is None or (
                requests < self.config.daily_request_limit
            )
            if few and used + tokens <= (self.config.daily_token_limit or used + tokens):
                return max(timedelta(0), at.replace(tzinfo=UTC) + timedelta(days=1) - now)
        return timedelta(days=1)

    def monthly_spend_usd(self) -> float:
        since = datetime.now(UTC) - timedelta(days=30)
        total = (
            self.db.query(func.coalesce(func.sum(WorkerRun.actual_cost), 0.0))
            .filter(WorkerRun.created_at >= since)
            .scalar()
        )
        return float(total or 0.0)

    def task_spend_usd(self, task_id: str) -> float:
        total = (
            self.db.query(func.coalesce(func.sum(WorkerRun.actual_cost), 0.0))
            .filter(WorkerRun.task_id == task_id)
            .scalar()
        )
        return float(total or 0.0)

    def check_model_allowed(
        self,
        model: ModelProfileInfo,
        *,
        budget_policy: BudgetPolicy,
        requested_tokens: int,
        task_id: str | None = None,
        max_estimated_cost_usd: float | None = None,
    ) -> tuple[bool, str | None]:
        """Enforce paid_api_usage.enabled=False default and configured spend/token ceilings."""
        if requested_tokens > self.config.per_request_max_tokens:
            return False, f"exceeds_per_request_max_tokens:{self.config.per_request_max_tokens}"

        # Free local models never incur hosted API billing
        if model.cost_classification == CostClassification.FREE_LOCAL:
            return True, None

        # Unknown or unverified hosted billing MUST NOT be treated as free when paid is disabled
        is_paid_or_unverified = model.cost_classification in {
            CostClassification.PAID,
            CostClassification.UNKNOWN,
            CostClassification.FREE_TIER_UNVERIFIED,
        }
        if (
            model.cost_classification == CostClassification.PAID
            and not self.config.enabled
            and not model.billing.paid_usage_authorized
        ):
            return False, "paid_api_usage_disabled"

        if (
            budget_policy == BudgetPolicy.FREE_ONLY
            or (self.config.free_only and not self.config.enabled)
        ) and model.cost_classification not in {
            CostClassification.FREE_LOCAL,
            CostClassification.FREE_TIER_VERIFIED,
        }:
            return False, "free_only_policy_blocks_unverified_or_paid_model"

        if (
            is_paid_or_unverified
            and not self.config.enabled
            and model.cost_classification == CostClassification.PAID
        ):
            return False, "paid_api_usage_disabled"

        if max_estimated_cost_usd == 0.0 and is_paid_or_unverified:
            return False, "zero_cost_cap_blocks_unverified_or_paid_model"

        counted = self._last_day(model.provider_type, model.model_id)
        usage = {"requests": len(counted), "tokens": sum(tokens for _at, tokens in counted)}
        if (
            self.config.daily_request_limit is not None
            and usage["requests"] >= self.config.daily_request_limit
        ):
            return False, "daily_request_limit_reached"
        if (
            self.config.daily_token_limit is not None
            and usage["tokens"] + requested_tokens > self.config.daily_token_limit
        ):
            return False, "daily_token_limit_reached"

        if self.config.enabled and self.config.monthly_spend_ceiling_usd >= 0.0:
            if self.monthly_spend_usd() >= self.config.monthly_spend_ceiling_usd:
                return False, "monthly_spend_ceiling_reached"

        if task_id is not None and self.config.per_task_budget_usd is not None:
            if self.task_spend_usd(task_id) >= self.config.per_task_budget_usd:
                return False, "per_task_budget_reached"

        return True, None
