"""Inference worker pool, model registry, intelligent routing, and resource optimisation."""

from app.inference.base import InferenceError, InferenceProvider
from app.inference.budget_manager import BudgetExceededError, BudgetManager
from app.inference.capability_manager import CapabilityManager
from app.inference.config import InferenceConfig
from app.inference.context_manager import ContextManager, ContextPacket
from app.inference.discovery import build_default_inference_providers, discover_inference_ecosystem
from app.inference.eligibility import (
    EligibilityEngine,
    EligibilityRecord,
    FreeEligibilityStatus,
)
from app.inference.model_health import ModelHealthMonitor, ModelHealthRecord
from app.inference.queue import InferenceQueue
from app.inference.rate_limiter import RateLimiter
from app.inference.registry import InferenceModelRegistry
from app.inference.router import InferenceRouter, RouteCandidate, RoutePlan
from app.inference.tools import InferenceToolExecutor, ToolExecutionResult
from app.inference.usage_tracker import UsageTracker
from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError

__all__ = [
    "BudgetExceededError",
    "BudgetManager",
    "CapabilityManager",
    "ContextManager",
    "ContextPacket",
    "EligibilityEngine",
    "EligibilityRecord",
    "FreeEligibilityStatus",
    "InferenceConfig",
    "InferenceError",
    "InferenceModelRegistry",
    "InferenceProvider",
    "InferenceQueue",
    "InferenceRouter",
    "InferenceToolExecutor",
    "InferenceWorkerPool",
    "ModelHealthMonitor",
    "ModelHealthRecord",
    "NoEligibleModelError",
    "RateLimiter",
    "RouteCandidate",
    "RoutePlan",
    "ToolExecutionResult",
    "UsageTracker",
    "build_default_inference_providers",
    "discover_inference_ecosystem",
]
