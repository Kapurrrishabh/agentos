"""Verification and bounded self-correction pipeline reusing M5 integration services."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.models import Artifact, IntegrationProposal, Project, Task, Workspace
from app.verification.reviewer import IndependentReviewer
from app.verification.schemas import CorrectionAttemptRecord, ReviewReport
from app.workspaces.integration import GitIntegrationManager
from app.workspaces.ownership import FileOwnershipManager
from app.workspaces.proposals import IntegrationProposalService
from app.workspaces.verification import VerificationCommand

WorkerFixFn = Callable[[int, str, list[str], ReviewReport | None], Awaitable[dict[str, object]]]


class VerificationPipelineResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passed: bool
    escalated_to_senior: bool
    proposal_id: str | None = None
    proposal_status: str | None = None
    attempts: list[CorrectionAttemptRecord] = Field(default_factory=list)
    latest_review: ReviewReport | None = None
    reason: str = ""


class VerificationPipeline:
    """Orchestrates M5 real checks, independent review, and bounded correction loops."""

    def __init__(
        self,
        db: Session,
        *,
        reviewer: IndependentReviewer | None = None,
        proposals: IntegrationProposalService | None = None,
        ownership: FileOwnershipManager | None = None,
        git_manager: GitIntegrationManager | None = None,
        max_worker_corrections: int = 2,
        max_alt_workers: int = 1,
    ) -> None:
        self.db = db
        self.reviewer = reviewer or IndependentReviewer(db)
        self.proposals = proposals or IntegrationProposalService(db)
        self.ownership = ownership or FileOwnershipManager(db)
        self.git_manager = git_manager or GitIntegrationManager(db)
        self.max_worker_corrections = max(0, max_worker_corrections)
        self.max_alt_workers = max(0, max_alt_workers)

    def _record_attempt(
        self, project_id: str, task_id: str, record: CorrectionAttemptRecord
    ) -> None:
        self.db.add(
            Artifact(
                project_id=project_id,
                task_id=task_id,
                artifact_type="correction_attempt",
                metadata_json=record.model_dump(mode="json"),
            )
        )
        self.db.commit()

    async def verify_and_correct(
        self,
        *,
        project: Project,
        task: Task,
        workspace: Workspace,
        author_provider: str,
        author_model: str,
        task_type: str = "code_generation",
        risk_level: str = "medium",
        verification_commands: list[VerificationCommand] | None = None,
        run_verification: bool = True,
        worker_fix_fn: WorkerFixFn | None = None,
        alt_worker_fix_fn: WorkerFixFn | None = None,
        target_branch: str | None = None,
    ) -> VerificationPipelineResult:
        """Run checks + independent review; bound corrections to 2 primary + 1 alt worker."""
        attempts: list[CorrectionAttemptRecord] = []
        latest_review: ReviewReport | None = None
        latest_proposal: IntegrationProposal | None = None

        # Total bounded schedule: initial check (0), up to 2 primary corrections, up to 1 alt worker
        plan_roles: list[tuple[str, WorkerFixFn | None]] = [("initial", None)]
        if worker_fix_fn is not None:
            for _ in range(self.max_worker_corrections):
                plan_roles.append(("primary_worker", worker_fix_fn))
        if alt_worker_fix_fn is not None:
            for _ in range(self.max_alt_workers):
                plan_roles.append(("alt_worker", alt_worker_fix_fn))

        for idx, (role, fix_fn) in enumerate(plan_roles):
            if fix_fn is not None:
                prev_failed = (
                    list((latest_proposal.verification_json or {}).get("failed_checks", []))
                    if latest_proposal is not None
                    else []
                )
                fix_meta = await fix_fn(idx, role, prev_failed, latest_review)
                current_provider = str(fix_meta.get("provider_type", author_provider))
                current_model = str(fix_meta.get("model_id", author_model))
                tokens_used = (
                    int(fix_meta["tokens_used"])
                    if isinstance(fix_meta.get("tokens_used"), int)
                    else None
                )
            else:
                current_provider = author_provider
                current_model = author_model
                tokens_used = None

            # Always produce/refresh an M5 proposal using real command execution evidence
            if latest_proposal is None:
                latest_proposal = self.proposals.create_proposal(
                    project_id=project.id,
                    task_id=task.id,
                    workspace_id=workspace.id,
                    target_branch=target_branch,
                    run_verification=run_verification,
                    verification_commands=verification_commands,
                )
            else:
                latest_proposal = self.proposals.refresh_proposal(
                    latest_proposal.id,
                    run_verification=run_verification,
                    verification_commands=verification_commands,
                )

            ver = dict(latest_proposal.verification_json or {})
            failed_checks = list(ver.get("failed_checks", []))
            ownership_info = (latest_proposal.conflicts_json or {}).get("ownership_validation", {})
            ownership_valid = bool(ownership_info.get("valid", True))
            checks_ok = bool(ver.get("all_passed", False)) and ownership_valid

            review_ok: bool | None = None
            if checks_ok:
                latest_review = await self.reviewer.review(
                    project=project,
                    task=task,
                    diff_text=latest_proposal.diff_text,
                    changed_files=list(latest_proposal.changed_files_json or []),
                    author_provider=current_provider,
                    author_model=current_model,
                    task_type=task_type,
                    risk_level=risk_level,
                )
                review_ok = latest_review.approved

            rec = CorrectionAttemptRecord(
                attempt_number=idx,
                role="alt_worker" if role == "alt_worker" else "primary_worker",
                provider_type=current_provider,
                model_id=current_model,
                diff_hash=latest_proposal.diff_hash,
                verification_passed=checks_ok,
                failed_checks=failed_checks + ([] if ownership_valid else ["ownership_violation"]),
                review_approved=review_ok,
                tokens_used=tokens_used,
                summary=(
                    "passed"
                    if (checks_ok and review_ok)
                    else (
                        latest_review.summary
                        if (checks_ok and latest_review)
                        else str(failed_checks)
                    )
                ),
            )
            attempts.append(rec)
            self._record_attempt(project.id, task.id, rec)

            if checks_ok and review_ok:
                return VerificationPipelineResult(
                    passed=True,
                    escalated_to_senior=False,
                    proposal_id=latest_proposal.id,
                    proposal_status=latest_proposal.status,
                    attempts=attempts,
                    latest_review=latest_review,
                    reason=f"Verified and reviewed after {len(attempts)} attempt(s).",
                )

        return VerificationPipelineResult(
            passed=False,
            escalated_to_senior=True,
            proposal_id=latest_proposal.id if latest_proposal else None,
            proposal_status=latest_proposal.status if latest_proposal else None,
            attempts=attempts,
            latest_review=latest_review,
            reason=(
                f"Exhausted bounded correction loop ({len(attempts)} attempts); "
                "escalate to senior coding agent."
            ),
        )
