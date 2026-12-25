"""Adaptive resource manager monitoring memory, RSS, CPU, residency, and rate limits."""

from __future__ import annotations

import asyncio
import os
import re
import resource
import subprocess
import threading
import time
from collections.abc import Callable
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from app.config import get_settings

# What a coding agent and its programs take beside another one. Codex was measured at 200 MB.
NEXT_AGENT_NEEDS_MB = 256


class ExecutionCategory(StrEnum):
    LOCAL_OLLAMA = "local_ollama"
    HOSTED_INFERENCE = "hosted_inference"
    CODING_AGENT = "coding_agent"
    BROWSER_SEARCH = "browser_search"
    PAGE_BROWSER = "page_browser"  # A real browser for one page. It needs as much as a model.
    LIGHT_TOOL = "light_tool"


class ResourceLimits(BaseModel):
    """Dynamic concurrency limits (8 GB Mac conservative defaults, NOT permanent caps)."""

    model_config = ConfigDict(extra="forbid")

    max_coding_agents: int = Field(
        default_factory=lambda: get_settings().coding_agents, ge=1, le=8
    )
    max_local_ollama_workers: int = Field(default=1, ge=1, le=4)
    max_loaded_ollama_models: int = Field(default=1, ge=1, le=4)
    # Three free workers for each senior, as the owner asked. They run elsewhere, not on this Mac.
    max_hosted_inference_workers: int = Field(default=3, ge=1, le=16)
    max_browser_search_workers: int = Field(default=2, ge=1, le=8)
    max_light_tools: int = Field(default=2, ge=1, le=8)
    max_per_provider: int = Field(default=2, ge=1, le=16)
    max_per_model: int = Field(default=2, ge=1, le=16)
    max_per_project: int = Field(default=4, ge=1, le=32)
    min_free_memory_mb: int = Field(default=512, ge=64)
    pressure_memory_mb: int = Field(default=768, ge=128)


class ResourceSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    free_memory_mb: float | None = None
    process_rss_mb: float = 0.0
    cpu_load_1m: float = 0.0
    active_by_category: dict[str, int] = Field(default_factory=dict)
    loaded_ollama_models: list[str] = Field(default_factory=list)
    provider_active: dict[str, int] = Field(default_factory=dict)
    model_active: dict[str, int] = Field(default_factory=dict)
    project_active: dict[str, int] = Field(default_factory=dict)
    queue_depth: int = 0
    rate_limited_providers: list[str] = Field(default_factory=list)
    under_memory_pressure: bool = False


class AdmissionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    admitted: bool
    reason: str
    backpressure: bool = False
    unload_ollama_models: list[str] = Field(default_factory=list)


_VM_STAT_PAGE_SIZE_RE = re.compile(r"page size of\s+(\d+)\s+bytes", re.IGNORECASE)
_VM_STAT_RECLAIMABLE_LABELS = (
    "Pages free:",
    "Pages inactive:",
    "Pages speculative:",
    "Pages purgeable:",
)


def parse_vm_stat_free_and_reclaimable_mb(output: str) -> float | None:
    """Parse macOS ``vm_stat`` dynamically using its reported page size."""
    if not output:
        return None
    page_size: int | None = None
    reclaimable_pages = 0
    matched_any = False
    for line in output.splitlines():
        if page_size is None:
            m = _VM_STAT_PAGE_SIZE_RE.search(line)
            if m:
                page_size = int(m.group(1))
                continue
        for label in _VM_STAT_RECLAIMABLE_LABELS:
            if line.startswith(label):
                digits = "".join(ch for ch in line if ch.isdigit())
                if digits:
                    reclaimable_pages += int(digits)
                    matched_any = True
                break
    if not page_size or page_size <= 0 or not matched_any:
        return None
    return round(reclaimable_pages * page_size / (1024 * 1024), 1)


def default_free_memory_mb() -> float | None:
    try:
        proc = subprocess.run(
            ["vm_stat"],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
        if proc.returncode == 0:
            return parse_vm_stat_free_and_reclaimable_mb(proc.stdout)
    except (OSError, subprocess.SubprocessError):
        return None
    return None


async def async_free_memory_mb(timeout: float = 2.0) -> float | None:
    """Non-blocking macOS ``vm_stat`` probe returning free + reclaimable memory in MB."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "vm_stat",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_b, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        if proc.returncode == 0:
            return parse_vm_stat_free_and_reclaimable_mb(
                stdout_b.decode("utf-8", errors="replace")
            )
    except (OSError, TimeoutError):
        return None
    return None


class ResourceLease:
    """Single-use locked lease preventing accidental double-release of capacity counters."""

    def __init__(self, release_fn: Callable[[], None]) -> None:
        self._release_fn = release_fn
        self._lock = threading.Lock()
        self._released = False

    @property
    def released(self) -> bool:
        with self._lock:
            return self._released

    def release(self) -> bool:
        with self._lock:
            if self._released:
                return False
            self._released = True
        self._release_fn()
        return True

    def __enter__(self) -> ResourceLease:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def _process_rss_mb() -> float:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS returns bytes; Linux returns kilobytes.
    if os.uname().sysname == "Darwin":
        return round(rss / (1024 * 1024), 2)
    return round(rss / 1024, 2)


class AdaptiveResourceManager:
    """Dynamically admits/defers workers across local, hosted, coding, and search workloads."""

    def __init__(
        self,
        limits: ResourceLimits | None = None,
        *,
        memory_probe: Callable[[], float | None] | None = None,
    ) -> None:
        self.limits = limits or ResourceLimits()
        self._memory_probe = memory_probe or default_free_memory_mb
        self._active_cat: dict[str, int] = {c.value: 0 for c in ExecutionCategory}
        self._provider_active: dict[str, int] = {}
        self._model_active: dict[str, int] = {}
        self._project_active: dict[str, int] = {}
        self._loaded_ollama: list[str] = []
        self._rate_limit_until: dict[str, float] = {}
        self._lock = threading.Lock()
        self.queue_depth = 0

    def _category_limit(self, category: ExecutionCategory, under_pressure: bool) -> int:
        base = {
            ExecutionCategory.CODING_AGENT: self.limits.max_coding_agents,
            ExecutionCategory.LOCAL_OLLAMA: self.limits.max_local_ollama_workers,
            ExecutionCategory.HOSTED_INFERENCE: self.limits.max_hosted_inference_workers,
            ExecutionCategory.BROWSER_SEARCH: self.limits.max_browser_search_workers,
            ExecutionCategory.PAGE_BROWSER: 1,
            ExecutionCategory.LIGHT_TOOL: self.limits.max_light_tools,
        }[category]
        if under_pressure and category in {
            ExecutionCategory.CODING_AGENT,
            ExecutionCategory.LOCAL_OLLAMA,
        }:
            return 1
        return base

    def no_room_beside(
        self, at_work: int, *, free_mb: float | None = None, just_begun: int = 0
    ) -> str | None:
        """Why no coding agent can begin while ``at_work`` others run in other windows.

        What those need is in use already, so only the next one has to fit, and those that have
        ``just_begun`` and do not show in ``free_mb`` yet.
        """
        most = self.limits.max_coding_agents
        if at_work >= most:
            many = "agents are" if at_work > 1 else "agent is"
            return (
                f"{at_work} coding {many} already running, and AgentOS runs at most {most} "
                "at a time on this Mac."
            )
        needed = self.limits.pressure_memory_mb + NEXT_AGENT_NEEDS_MB * (1 + just_begun)
        if at_work and free_mb is not None and free_mb < needed:
            return (
                "Another coding agent is already running, and there is not enough memory for "
                f"one more ({free_mb:.0f} MB free, {needed} MB needed)."
            )
        return None

    def free_memory_mb(self) -> float | None:
        return self._memory_probe()

    def snapshot(self) -> ResourceSnapshot:
        free_mb = self._memory_probe()
        now = time.monotonic()
        limited = sorted(p for p, exp in self._rate_limit_until.items() if exp > now)
        pressure = free_mb is not None and free_mb < self.limits.pressure_memory_mb
        try:
            load1 = round(os.getloadavg()[0], 2)
        except OSError:
            load1 = 0.0
        return ResourceSnapshot(
            free_memory_mb=free_mb,
            process_rss_mb=_process_rss_mb(),
            cpu_load_1m=load1,
            active_by_category=dict(self._active_cat),
            loaded_ollama_models=list(self._loaded_ollama),
            provider_active=dict(self._provider_active),
            model_active=dict(self._model_active),
            project_active=dict(self._project_active),
            queue_depth=self.queue_depth,
            rate_limited_providers=limited,
            under_memory_pressure=pressure,
        )

    def mark_rate_limited(self, provider_type: str, cooldown_seconds: float = 30.0) -> None:
        self._rate_limit_until[provider_type.lower()] = time.monotonic() + max(
            1.0, cooldown_seconds
        )

    def should_unload_ollama_model(self, model_id: str | None = None) -> bool:
        free_mb = self._memory_probe()
        if free_mb is not None and free_mb < self.limits.pressure_memory_mb:
            return bool(self._loaded_ollama)
        if model_id and model_id not in self._loaded_ollama:
            return len(self._loaded_ollama) >= self.limits.max_loaded_ollama_models
        return False

    def admit_lease(
        self,
        category: ExecutionCategory,
        *,
        provider_type: str,
        model_id: str | None = None,
        project_id: str = "default",
    ) -> tuple[AdmissionDecision, ResourceLease | None]:
        """Atomically admit under lock and return a single-use ``ResourceLease``."""
        with self._lock:
            decision = self._admit_unlocked(
                category,
                provider_type=provider_type,
                model_id=model_id,
                project_id=project_id,
            )
            if not decision.admitted:
                return decision, None
            lease = ResourceLease(
                lambda: self.release(
                    category,
                    provider_type=provider_type,
                    model_id=model_id,
                    project_id=project_id,
                )
            )
            return decision, lease

    async def lease_when_free(
        self,
        category: ExecutionCategory,
        *,
        provider_type: str,
        model_id: str | None = None,
        project_id: str = "default",
        patience_seconds: float = 300.0,
        poll_seconds: float = 0.1,
    ) -> tuple[AdmissionDecision, ResourceLease | None]:
        """Wait for a free slot. Too little memory is reported at once: waiting frees none."""
        deadline = time.monotonic() + patience_seconds
        guard = threading.Lock()
        given: list[ResourceLease] = []
        gone = False

        def admit() -> tuple[AdmissionDecision, ResourceLease | None]:
            decision, lease = self.admit_lease(
                category, provider_type=provider_type, model_id=model_id, project_id=project_id
            )
            with guard:
                if lease is not None and gone:
                    lease.release()
                elif lease is not None:
                    given.append(lease)
            return decision, lease

        while True:
            try:
                decision, lease = await asyncio.to_thread(admit)
            except BaseException:
                # The thread goes on without us. Whatever it got or still gets is given back.
                with guard:
                    gone = True
                    for late in given:
                        late.release()
                raise
            hopeless = "memory pressure" in decision.reason
            if lease is not None or hopeless or time.monotonic() >= deadline:
                return decision, lease
            await asyncio.sleep(poll_seconds)

    def admit(
        self,
        category: ExecutionCategory,
        *,
        provider_type: str,
        model_id: str | None = None,
        project_id: str = "default",
    ) -> AdmissionDecision:
        with self._lock:
            return self._admit_unlocked(
                category,
                provider_type=provider_type,
                model_id=model_id,
                project_id=project_id,
            )

    def _admit_unlocked(
        self,
        category: ExecutionCategory,
        *,
        provider_type: str,
        model_id: str | None = None,
        project_id: str = "default",
    ) -> AdmissionDecision:
        ptype = provider_type.lower()
        now = time.monotonic()
        if self._rate_limit_until.get(ptype, 0.0) > now:
            return AdmissionDecision(
                admitted=False,
                reason=f"Provider '{ptype}' is in rate-limit cooldown.",
                backpressure=True,
            )

        free_mb = self._memory_probe()
        pressure = free_mb is not None and free_mb < self.limits.pressure_memory_mb
        critical = free_mb is not None and free_mb < self.limits.min_free_memory_mb

        if critical and category in {
            ExecutionCategory.CODING_AGENT,
            ExecutionCategory.LOCAL_OLLAMA,
        }:
            return AdmissionDecision(
                admitted=False,
                reason=(
                    f"Critical memory pressure ({free_mb:.0f} MB < "
                    f"{self.limits.min_free_memory_mb} MB); deferring {category.value}."
                ),
                backpressure=True,
                unload_ollama_models=list(self._loaded_ollama),
            )

        # On a Mac with 8 GB there is room for a local model or a browser, not for both.
        heavy = {
            ExecutionCategory.PAGE_BROWSER: ExecutionCategory.LOCAL_OLLAMA,
            ExecutionCategory.LOCAL_OLLAMA: ExecutionCategory.PAGE_BROWSER,
        }
        if (other := heavy.get(category)) is not None and self._active_cat.get(other.value, 0):
            return AdmissionDecision(
                admitted=False,
                reason=f"Category '{other.value}' is active and needs the memory.",
                backpressure=True,
            )

        cat_limit = self._category_limit(category, pressure)
        if self._active_cat.get(category.value, 0) >= cat_limit:
            return AdmissionDecision(
                admitted=False,
                reason=f"Category '{category.value}' at concurrency limit ({cat_limit}).",
                backpressure=True,
            )
        if self._provider_active.get(ptype, 0) >= self.limits.max_per_provider:
            return AdmissionDecision(
                admitted=False,
                reason=f"Provider '{ptype}' at concurrency limit ({self.limits.max_per_provider}).",
                backpressure=True,
            )
        if model_id and self._model_active.get(model_id, 0) >= self.limits.max_per_model:
            return AdmissionDecision(
                admitted=False,
                reason=f"Model '{model_id}' at concurrency limit ({self.limits.max_per_model}).",
                backpressure=True,
            )
        if self._project_active.get(project_id, 0) >= self.limits.max_per_project:
            return AdmissionDecision(
                admitted=False,
                reason=(
                    f"Project '{project_id}' at concurrency limit "
                    f"({self.limits.max_per_project})."
                ),
                backpressure=True,
            )

        unload_list: list[str] = []
        if category == ExecutionCategory.LOCAL_OLLAMA and model_id:
            if model_id not in self._loaded_ollama:
                if len(self._loaded_ollama) >= self.limits.max_loaded_ollama_models:
                    unload_list = list(self._loaded_ollama)
                    self._loaded_ollama.clear()
                self._loaded_ollama.append(model_id)

        self._active_cat[category.value] = self._active_cat.get(category.value, 0) + 1
        self._provider_active[ptype] = self._provider_active.get(ptype, 0) + 1
        if model_id:
            self._model_active[model_id] = self._model_active.get(model_id, 0) + 1
        self._project_active[project_id] = self._project_active.get(project_id, 0) + 1
        return AdmissionDecision(
            admitted=True,
            reason="Admitted within resource limits.",
            unload_ollama_models=unload_list,
        )

    def release(
        self,
        category: ExecutionCategory,
        *,
        provider_type: str,
        model_id: str | None = None,
        project_id: str = "default",
    ) -> None:
        ptype = provider_type.lower()
        with self._lock:
            self._active_cat[category.value] = max(0, self._active_cat.get(category.value, 0) - 1)
            self._provider_active[ptype] = max(0, self._provider_active.get(ptype, 0) - 1)
            if model_id:
                self._model_active[model_id] = max(0, self._model_active.get(model_id, 0) - 1)
            self._project_active[project_id] = max(0, self._project_active.get(project_id, 0) - 1)
