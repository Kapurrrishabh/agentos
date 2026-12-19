"""Historical performance statistics collector for deterministic adaptive routing."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.database.models import WorkerRun


class ModelPerformanceStats(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_type: str
    model_id: str
    total_runs: int
    completed_runs: int
    failed_runs: int
    rate_limited_runs: int
    success_rate: float | None = None
    avg_latency_seconds: float | None = None
    avg_retries: float | None = None
    reliability_score: float | None = None


class ModelMetricsCollector:
    """Aggregates persisted WorkerRun history into deterministic routing metrics."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def stats_for(self, provider_type: str, model_id: str) -> ModelPerformanceStats:
        runs = (
            self.db.query(WorkerRun)
            .filter(
                WorkerRun.provider_type == provider_type,
                WorkerRun.model_id == model_id,
            )
            .all()
        )
        total = len(runs)
        if total == 0:
            return ModelPerformanceStats(
                provider_type=provider_type,
                model_id=model_id,
                total_runs=0,
                completed_runs=0,
                failed_runs=0,
                rate_limited_runs=0,
            )
        completed = sum(1 for r in runs if r.execution_status == "completed")
        failed = sum(1 for r in runs if r.execution_status == "failed")
        rate_limited = sum(1 for r in runs if r.execution_status == "rate_limited")
        durations = [r.duration_seconds for r in runs if r.duration_seconds is not None]
        success_rate = completed / total
        avg_latency = (sum(durations) / len(durations)) if durations else None
        avg_retries = sum(r.retry_count for r in runs) / total
        # Deterministic 0..100 reliability score penalized by failures, 429s, and retries
        reliability = max(
            0.0,
            min(100.0, success_rate * 100.0 - rate_limited * 5.0 - avg_retries * 8.0),
        )
        return ModelPerformanceStats(
            provider_type=provider_type,
            model_id=model_id,
            total_runs=total,
            completed_runs=completed,
            failed_runs=failed,
            rate_limited_runs=rate_limited,
            success_rate=round(success_rate, 4),
            avg_latency_seconds=round(avg_latency, 4) if avg_latency is not None else None,
            avg_retries=round(avg_retries, 4),
            reliability_score=round(reliability, 2),
        )
