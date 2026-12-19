"""Pydantic-validated review findings and bounded self-correction contracts."""

from __future__ import annotations

from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


class ReviewFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    finding_id: str = Field(default_factory=lambda: f"rf-{uuid4().hex[:10]}")
    severity: Literal["info", "low", "medium", "high", "critical"]
    file: str
    line_range: str = ""
    explanation: str
    evidence: str
    suggested_correction: str = ""
    review_model: str
    verification_result: Literal["confirmed", "needs_fix", "informational"] = "needs_fix"


class ReviewReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewer_provider: str
    reviewer_model: str
    approved: bool
    summary: str
    findings: list[ReviewFinding] = Field(default_factory=list)
    skipped_reason: str | None = None
    requires_escalation: bool = False


class CorrectionAttemptRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt_number: int
    role: Literal["primary_worker", "alt_worker"]
    provider_type: str
    model_id: str
    diff_hash: str | None = None
    verification_passed: bool
    failed_checks: list[str] = Field(default_factory=list)
    review_approved: bool | None = None
    tokens_used: int | None = None
    summary: str = ""
