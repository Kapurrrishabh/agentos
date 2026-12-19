"""Independent AI review orchestration selecting a distinct reviewer model when warranted."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.database.models import Artifact, AuditLog, Project, Task
from app.inference.schemas.capability import TaskProfile
from app.inference.schemas.request import ChatMessage, RoutingRequirement
from app.inference.worker_pool import InferenceWorkerPool
from app.verification.schemas import ReviewReport

ReviewCallable = Callable[[str, str, str], Awaitable[ReviewReport]]


class IndependentReviewer:
    """Runs Pydantic-validated independent code review using a distinct model where required."""

    def __init__(
        self,
        db: Session,
        *,
        worker_pool: InferenceWorkerPool | None = None,
        review_fn: ReviewCallable | None = None,
    ) -> None:
        self.db = db
        self.worker_pool = worker_pool
        self.review_fn = review_fn

    def should_require_independent_review(
        self,
        *,
        task_type: str,
        changed_files: list[str],
        risk_level: str = "medium",
    ) -> bool:
        """Skip multi-model review for trivial docs-only tasks (Part H2)."""
        if risk_level == "low" and task_type.lower() == "documentation":
            return False
        if changed_files and all(f.lower().endswith(".md") for f in changed_files):
            return False
        return True

    async def review(
        self,
        *,
        project: Project,
        task: Task,
        diff_text: str,
        changed_files: list[str],
        author_provider: str,
        author_model: str,
        task_type: str = "code_generation",
        risk_level: str = "medium",
    ) -> ReviewReport:
        if not self.should_require_independent_review(
            task_type=task_type, changed_files=changed_files, risk_level=risk_level
        ):
            report = ReviewReport(
                reviewer_provider="policy",
                reviewer_model="docs_fast_path",
                approved=True,
                summary=(
                    "Trivial documentation change; independent multi-model review not required."
                ),
                skipped_reason="docs_only_low_risk",
            )
            self._persist(project, task, report)
            return report

        if self.review_fn is not None:
            report = await self.review_fn(diff_text, author_provider, author_model)
            self._persist(project, task, report)
            return report

        if self.worker_pool is None:
            report = ReviewReport(
                reviewer_provider="agentos",
                reviewer_model="unavailable",
                approved=False,
                summary="No independent reviewer configured; escalate to senior coding agent.",
                requires_escalation=True,
            )
            self._persist(project, task, report)
            return report

        req = RoutingRequirement(
            task_id=task.id,
            task_type="code_review",
            profile=TaskProfile.CODE_REVIEW,
            required_capabilities=["structured_output"],
            max_output_tokens=1024,
        )
        prompt = (
            "Independently review this Git diff. Return JSON matching ReviewReport "
            "(reviewer_provider, reviewer_model, approved, summary, findings[] with "
            "severity, file, line_range, explanation, evidence, suggested_correction, "
            "review_model).\n"
            f"Changed files: {', '.join(changed_files)}\n\n{diff_text[:4000]}"
        )
        # Prefer a different provider/model than the author
        try:
            response, _plan = await self.worker_pool.execute_routed(
                requirement=req,
                messages=[ChatMessage(role="user", content=prompt)],
                response_format="json",
            )
            if response.provider_type == author_provider and response.model_id == author_model:
                # Explicitly note same-model fallback if no distinct reviewer exists
                report = ReviewReport(
                    reviewer_provider=response.provider_type,
                    reviewer_model=response.model_id,
                    approved=False,
                    summary="Distinct reviewer unavailable; escalating to senior coding agent.",
                    requires_escalation=True,
                )
            else:
                raw = (
                    response.structured_output
                    if isinstance(response.structured_output, dict)
                    else json.loads(response.content)
                )
                raw.setdefault("reviewer_provider", response.provider_type)
                raw.setdefault("reviewer_model", response.model_id)
                report = ReviewReport.model_validate(raw)
        except (ValidationError, ValueError, RuntimeError) as exc:
            report = ReviewReport(
                reviewer_provider="agentos",
                reviewer_model="review_error",
                approved=False,
                summary=f"Review output invalid or unavailable: {exc}",
                requires_escalation=True,
            )

        self._persist(project, task, report)
        return report

    def _persist(self, project: Project, task: Task, report: ReviewReport) -> None:
        self.db.add(
            Artifact(
                project_id=project.id,
                task_id=task.id,
                artifact_type="review_report",
                metadata_json=report.model_dump(mode="json"),
            )
        )
        self.db.add(
            AuditLog(
                actor_type="reviewer",
                actor_id=report.reviewer_model,
                action="independent_review_completed",
                resource_type="task",
                resource_id=task.id,
                result="approved" if report.approved else "changes_requested",
                metadata_json={
                    "reviewer_provider": report.reviewer_provider,
                    "findings_count": len(report.findings),
                    "requires_escalation": report.requires_escalation,
                },
            )
        )
        self.db.commit()
