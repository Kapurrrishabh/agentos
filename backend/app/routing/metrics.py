"""Historical performance statistics collector for deterministic adaptive routing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.database.models import Artifact, WorkerRun

MAX_HISTORY = 200
# Older verdicts no longer count. Models and prompts change, and a model that is not asked any
# more could never show that it got better.
VERDICT_DAYS = 7
# Raised whenever AgentOS changes how it asks workers or reads their answers. Verdicts from before
# say little: many "bad" answers were good ones that AgentOS could not read.
ASKING = 2
# Written after a senior agent worked with a draft: whether the draft was of any use.
DRAFT_OUTCOME = "draft_outcome"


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
    # Share of judged outputs that passed the worker output validator, from real runs only.
    quality_pass_rate: float | None = None
    quality_samples: int = 0
    # The same, only for the kind of task that is being routed.
    task_pass_rate: float | None = None
    task_samples: int = 0


class ModelMetricsCollector:
    """Aggregates persisted WorkerRun history into deterministic routing metrics."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def stats_for(
        self, provider_type: str, model_id: str, task_type: str | None = None
    ) -> ModelPerformanceStats:
        runs = (
            self.db.query(WorkerRun)
            .filter(
                WorkerRun.provider_type == provider_type,
                WorkerRun.model_id == model_id,
                WorkerRun.execution_status.in_(("completed", "failed", "rate_limited")),
            )
            .order_by(WorkerRun.created_at.desc())
            .limit(MAX_HISTORY)
            .all()
        )
        judged = self._quality_verdicts(provider_type, model_id)
        verdicts = [passed for _kind, passed in judged]
        alike = [passed for kind, passed in judged if kind == task_type]
        quality = {
            "quality_pass_rate": (sum(verdicts) / len(verdicts)) if verdicts else None,
            "quality_samples": len(verdicts),
            "task_pass_rate": (sum(alike) / len(alike)) if alike else None,
            "task_samples": len(alike),
        }
        total = len(runs)
        if total == 0:
            return ModelPerformanceStats(
                provider_type=provider_type,
                model_id=model_id,
                total_runs=0,
                completed_runs=0,
                failed_runs=0,
                rate_limited_runs=0,
                **quality,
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
            **quality,
        )

    def _quality_verdicts(self, provider_type: str, model_id: str) -> list[tuple[str, bool]]:
        """Every judged answer of a model with its task type: checked ones, and drafts by use."""
        rows = (
            self.db.query(Artifact.metadata_json)
            .filter(
                Artifact.artifact_type.in_(("delegation_result", DRAFT_OUTCOME)),
                Artifact.created_at >= datetime.now(UTC) - timedelta(days=VERDICT_DAYS),
            )
            .order_by(Artifact.created_at.desc())
            .limit(MAX_HISTORY)
            .all()
        )
        verdicts: list[tuple[str, bool]] = []
        for (meta,) in rows:
            meta = meta or {}
            if meta.get("asking") != ASKING:
                continue
            kind = str(meta.get("task_type") or "")
            # A delegation can ask several models. Each answer counts for the one that gave it.
            checked = (meta.get("quality_report") or {}).get("passed", meta.get("passed"))
            answers = meta.get("answers") or [{**meta, "passed": checked}]
            # A second try of the same model at the same job is not a second job.
            last = {(item.get("provider_type"), item.get("model_id")): item for item in answers}
            for answer in last.values():
                if meta.get("draft") and answer.get("passed"):
                    continue  # Not a success yet. The senior's verdict comes separately.
                same = (answer.get("provider_type"), answer.get("model_id")) == (
                    provider_type,
                    model_id,
                )
                if same and isinstance(answer.get("passed"), bool):
                    verdicts.append((kind, answer["passed"]))
        return verdicts
