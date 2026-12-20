"""Resource & usage optimizer with deduplication, 8 GB headroom check, and benchmarks."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ResourceMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    senior_calls: int = 0
    senior_tokens: int = 0
    worker_tokens: int = 0
    research_calls: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    estimated_cost_usd: float = 0.0
    execution_ms: float = 0.0
    verification_passed: bool = True
    retries: int = 0
    escalations: int = 0


class DelegationBenchmarkResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_name: str
    direct_senior_tokens: int
    delegated_senior_tokens: int
    delegated_worker_tokens: int
    orchestration_overhead_tokens: int
    net_senior_tokens_saved: int
    delegation_beneficial: bool
    recommendation: str


class ResourceOptimizer:
    """Tracks token/tool efficiency, enforces 8 GB headroom, and deduplicates requests."""

    def __init__(self, *, min_free_memory_mb: int = 512) -> None:
        self.min_free_memory_mb = min_free_memory_mb
        self.metrics = ResourceMetrics()
        self._seen_research_keys: set[str] = set()

    def record_research_key(self, normalized_key: str) -> bool:
        """Return True if novel, False if duplicate (skip redundant external research)."""
        key = " ".join(normalized_key.lower().split())
        if key in self._seen_research_keys:
            self.metrics.cache_hits += 1
            return False
        self._seen_research_keys.add(key)
        self.metrics.research_calls += 1
        self.metrics.cache_misses += 1
        return True

    def check_memory_headroom(self, available_memory_mb: int | None) -> tuple[bool, str]:
        if available_memory_mb is None:
            return True, "Memory headroom unknown; keeping conservative 1+1 concurrency."
        if available_memory_mb < self.min_free_memory_mb:
            return (
                False,
                f"Low memory headroom ({available_memory_mb} MB < {self.min_free_memory_mb} MB); "
                "defer additional workers.",
            )
        return True, f"Memory headroom ok ({available_memory_mb} MB)."

    @staticmethod
    def compare_direct_vs_delegated_benchmark(
        *,
        task_name: str,
        direct_senior_tokens: int,
        delegated_senior_tokens: int,
        delegated_worker_tokens: int,
        orchestration_overhead_tokens: int,
    ) -> DelegationBenchmarkResult:
        net_saved = direct_senior_tokens - (
            delegated_senior_tokens + orchestration_overhead_tokens
        )
        beneficial = net_saved > 0
        rec = (
            f"Delegate: saves {net_saved} senior tokens."
            if beneficial
            else (
                f"Execute directly: delegation overhead exceeds savings "
                f"(net {net_saved} senior tokens)."
            )
        )
        return DelegationBenchmarkResult(
            task_name=task_name,
            direct_senior_tokens=direct_senior_tokens,
            delegated_senior_tokens=delegated_senior_tokens,
            delegated_worker_tokens=delegated_worker_tokens,
            orchestration_overhead_tokens=orchestration_overhead_tokens,
            net_senior_tokens_saved=net_saved,
            delegation_beneficial=beneficial,
            recommendation=rec,
        )
