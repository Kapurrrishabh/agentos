"""Bounded priority and fairness queue for inference requests."""

from __future__ import annotations

import asyncio
import heapq
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.database.models import WorkerRun
from app.inference.schemas.request import InferenceRequest


@dataclass(order=True)
class QueuedInferenceItem:
    sort_key: tuple[int, float, int]
    request: InferenceRequest = field(compare=False)
    provider_type: str = field(compare=False)
    deadline_monotonic: float | None = field(compare=False, default=None)
    enqueued_at: datetime = field(compare=False, default_factory=lambda: datetime.now(UTC))
    cancelled: bool = field(compare=False, default=False)


class InferenceQueue:
    """In-memory bounded priority queue with fair FIFO tie-breaking and SQLite recovery helper."""

    def __init__(self, *, max_size: int = 100) -> None:
        self.max_size = max(1, max_size)
        self._heap: list[QueuedInferenceItem] = []
        self._seq = 0
        self._by_request_id: dict[str, QueuedInferenceItem] = {}

    def __len__(self) -> int:
        return sum(1 for item in self._heap if not item.cancelled)

    def enqueue(
        self,
        request: InferenceRequest,
        *,
        provider_type: str,
        priority: int = 100,
        queue_timeout_seconds: float | None = None,
    ) -> QueuedInferenceItem:
        if len(self) >= self.max_size:
            raise RuntimeError(f"Inference queue is full (max_size={self.max_size})")
        self._seq += 1
        loop_time = asyncio.get_running_loop().time() if _has_running_loop() else 0.0
        deadline = (loop_time + queue_timeout_seconds) if queue_timeout_seconds else None
        # Higher priority value pops first via negated priority
        item = QueuedInferenceItem(
            sort_key=(-priority, loop_time, self._seq),
            request=request,
            provider_type=provider_type,
            deadline_monotonic=deadline,
        )
        heapq.heappush(self._heap, item)
        self._by_request_id[request.request_id] = item
        return item

    def pop_next(self) -> QueuedInferenceItem | None:
        now = asyncio.get_running_loop().time() if _has_running_loop() else 0.0
        while self._heap:
            item = heapq.heappop(self._heap)
            self._by_request_id.pop(item.request.request_id, None)
            if item.cancelled:
                continue
            if item.deadline_monotonic is not None and now > item.deadline_monotonic:
                continue
            return item
        return None

    def cancel(self, request_id: str) -> bool:
        item = self._by_request_id.pop(request_id, None)
        if item is None:
            return False
        item.cancelled = True
        return True

    def snapshot(self) -> list[dict[str, object]]:
        items = sorted(
            (i for i in self._heap if not i.cancelled),
            key=lambda i: i.sort_key,
        )
        return [
            {
                "request_id": item.request.request_id,
                "provider_type": item.provider_type,
                "model_id": item.request.model_id,
                "task_id": item.request.task_id,
                "enqueued_at": item.enqueued_at.isoformat(),
            }
            for item in items
        ]

    def drain(self) -> list[QueuedInferenceItem]:
        drained: list[QueuedInferenceItem] = []
        while (item := self.pop_next()) is not None:
            drained.append(item)
        return drained

    @staticmethod
    def recover_persisted_runs(db: Session) -> list[WorkerRun]:
        """Inspect queued or interrupted WorkerRun records after an AgentOS restart."""
        return (
            db.query(WorkerRun)
            .filter(WorkerRun.execution_status.in_(("queued", "running")))
            .order_by(WorkerRun.created_at.asc())
            .all()
        )


def _has_running_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False
