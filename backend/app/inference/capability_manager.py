"""Dynamic model capability matching and profile verification helpers."""

from __future__ import annotations

from app.inference.schemas.capability import ModelCapabilities, TaskProfile
from app.inference.schemas.model import ModelProfileInfo

CAPABILITY_ALIAS: dict[str, str] = {
    "tool_calling": "tool_calling",
    "tools": "tool_calling",
    "function_calling": "tool_calling",
    "structured_output": "structured_output",
    "structured_json": "structured_output",
    "json": "structured_output",
    "streaming": "streaming",
    "reasoning": "reasoning",
    "thinking": "reasoning",
    "code_generation": "code_generation",
    "coding": "code_generation",
    "vision": "vision",
}


class CapabilityManager:
    def satisfies(self, model: ModelProfileInfo, required: list[str]) -> tuple[bool, list[str]]:
        """Return `(ok, reasons)`. Unknown capabilities never pass strict requirements."""
        caps = model.capabilities
        missing: list[str] = []
        for req in required:
            key = CAPABILITY_ALIAS.get(req.lower(), req.lower())
            if not hasattr(caps, key):
                if key not in {c.lower() for c in caps.raw_capabilities}:
                    missing.append(f"unknown_capability:{req}")
                continue
            val = getattr(caps, key)
            if val is not True:
                missing.append(f"missing_{key}" if val is False else f"unverified_{key}")
        return (not missing, missing)

    def profile_match_score(self, model: ModelProfileInfo, profile: TaskProfile | None) -> float:
        """Return a 0..100 score for how well a model's declared profile fits a task profile."""
        if profile is None:
            return 60.0
        if profile in model.capabilities.supported_profiles:
            return 90.0
        if model.capabilities.code_generation and profile in {
            TaskProfile.CODE_GENERATION,
            TaskProfile.TEST_GENERATION,
            TaskProfile.CODE_REVIEW,
        }:
            return 75.0
        return 40.0

    def to_storage_dict(self, caps: ModelCapabilities) -> dict[str, object]:
        return caps.model_dump(mode="json")

    def from_storage_dict(self, data: dict[str, object] | None) -> ModelCapabilities:
        if not data:
            return ModelCapabilities()
        return ModelCapabilities.model_validate(data)
