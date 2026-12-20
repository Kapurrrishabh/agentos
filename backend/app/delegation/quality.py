"""Deterministic worker output validation, normalization, and senior-escalation policy."""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

HIGH_RISK_TASK_TYPES: frozenset[str] = frozenset(
    {
        "architecture",
        "security_audit",
        "autonomous_coding",
        "multi_file_refactor",
        "migration",
    }
)

REFUSAL_MARKERS: tuple[str, ...] = (
    "as an ai language model, i cannot",
    "i don't have access to",
    "i do not have access to",
    "unable to access the repository",
)

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)


class QualityCheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passed: bool
    normalized_content: str
    structured_output: dict[str, object] | None = None
    issues: list[str] = Field(default_factory=list)
    requires_escalation: bool = False
    escalation_reason: str | None = None


def _matches_json_type(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return True


def extract_json_object(
    content: str, existing: dict[str, object] | None = None
) -> dict[str, object] | None:
    """Return parsed JSON dict from structured output, raw text, or markdown JSON fence."""
    if isinstance(existing, dict):
        return existing
    stripped = content.strip()
    if not stripped:
        return None
    candidates = [stripped]
    for match in _JSON_FENCE_RE.finditer(stripped):
        candidates.append(match.group(1).strip())
    if "{" in stripped and "}" in stripped:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if end > start:
            candidates.append(stripped[start : end + 1])
    for cand in candidates:
        try:
            parsed = json.loads(cand)
        except (ValueError, TypeError):
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


class WorkerOutputValidator:
    """Validates bounded inference-worker results before allowing child task completion."""

    def should_escalate_before_execution(
        self,
        *,
        task_type: str,
        complexity: str,
        required_capabilities: list[str] | None = None,
    ) -> tuple[bool, str | None]:
        t = task_type.strip().lower()
        c = complexity.strip().lower()
        caps = {x.strip().lower() for x in (required_capabilities or [])}
        if t in HIGH_RISK_TASK_TYPES:
            return (
                True,
                f"Task type '{task_type}' requires a senior coding agent (not a small worker).",
            )
        if c == "high":
            return (
                True,
                "High-complexity tasks must escalate to a senior coding agent.",
            )
        if "autonomous_coding" in caps:
            return (
                True,
                "Autonomous repository coding requires a senior coding agent.",
            )
        return (False, None)

    def validate(
        self,
        content: str,
        *,
        acceptance_criteria: list[str] | None = None,
        expected_output_schema: dict[str, object] | None = None,
        required_terms: list[str] | None = None,
        structured_output: dict[str, object] | None = None,
        context_provided: bool = False,
    ) -> QualityCheckResult:
        normalized = content.strip()
        issues: list[str] = []
        parsed_obj = extract_json_object(normalized, existing=structured_output)

        if not normalized and parsed_obj is None:
            issues.append("Empty worker output.")
            return QualityCheckResult(
                passed=False,
                normalized_content="",
                structured_output=None,
                issues=issues,
                requires_escalation=True,
                escalation_reason="Worker returned empty output.",
            )

        lowered = normalized.lower()
        if context_provided and any(marker in lowered for marker in REFUSAL_MARKERS):
            issues.append("Worker claimed missing access despite supplied context packet.")

        if expected_output_schema is not None:
            if parsed_obj is None:
                issues.append("Expected valid JSON object matching output schema.")
            else:
                req_keys = expected_output_schema.get("required")
                props = expected_output_schema.get("properties")
                if isinstance(req_keys, list):
                    for key in req_keys:
                        if key not in parsed_obj or parsed_obj[key] in (None, "", []):
                            issues.append(f"Missing or empty required JSON field: '{key}'.")
                if isinstance(props, dict):
                    for key, spec in props.items():
                        if key in parsed_obj and isinstance(spec, dict):
                            expected_type = spec.get("type")
                            if isinstance(expected_type, str) and not _matches_json_type(
                                parsed_obj[key], expected_type
                            ):
                                issues.append(
                                    f"JSON field '{key}' expected type '{expected_type}'."
                                )

        if required_terms:
            searchable = (
                json.dumps(parsed_obj, default=str).lower() if parsed_obj is not None else lowered
            )
            missing_terms = [t for t in required_terms if t.strip() and t.lower() not in searchable]
            if missing_terms:
                issues.append(
                    f"Output missing required context terms: {', '.join(missing_terms)}."
                )

        if acceptance_criteria and len(normalized) < 12 and parsed_obj is None:
            issues.append("Output is too short to satisfy acceptance criteria.")

        passed = not issues
        return QualityCheckResult(
            passed=passed,
            normalized_content=normalized,
            structured_output=parsed_obj,
            issues=issues,
            requires_escalation=not passed,
            escalation_reason="; ".join(issues) if not passed else None,
        )
