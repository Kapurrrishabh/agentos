"""Per-model health tracking and circuit-breaker status for inference providers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime


@dataclass
class ModelHealthRecord:
    provider_type: str
    model_id: str
    consecutive_failures: int = 0
    total_successes: int = 0
    total_failures: int = 0
    last_error: str | None = None
    last_checked_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def status(self) -> str:
        if self.consecutive_failures >= 3:
            return "OFFLINE"
        if self.consecutive_failures >= 1:
            return "DEGRADED"
        return "HEALTHY"


class ModelHealthMonitor:
    def __init__(self) -> None:
        self._records: dict[tuple[str, str], ModelHealthRecord] = {}

    def record_success(self, provider_type: str, model_id: str) -> ModelHealthRecord:
        key = (provider_type, model_id)
        rec = self._records.get(key) or ModelHealthRecord(provider_type, model_id)
        rec.consecutive_failures = 0
        rec.total_successes += 1
        rec.last_error = None
        rec.last_checked_at = datetime.now(UTC)
        self._records[key] = rec
        return rec

    def record_failure(self, provider_type: str, model_id: str, error: str) -> ModelHealthRecord:
        key = (provider_type, model_id)
        rec = self._records.get(key) or ModelHealthRecord(provider_type, model_id)
        rec.consecutive_failures += 1
        rec.total_failures += 1
        rec.last_error = error
        rec.last_checked_at = datetime.now(UTC)
        self._records[key] = rec
        return rec

    def get(self, provider_type: str, model_id: str) -> ModelHealthRecord | None:
        return self._records.get((provider_type, model_id))

    def is_healthy(self, provider_type: str, model_id: str) -> bool:
        rec = self.get(provider_type, model_id)
        return rec is None or rec.status != "OFFLINE"
