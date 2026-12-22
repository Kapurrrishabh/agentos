from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.database.models import (
    Approval,
    AuditLog,
    IntegrationApprovalHistory,
    IntegrationProposal,
)

MERGE_APPROVAL_ACTION = "integration_merge_approval"
# A merge approval stays usable for a day; the diff hash still has to match exactly.
MERGE_APPROVAL_SECONDS = 24 * 60 * 60


class MergeApprovalError(PermissionError):
    """The stored approval does not cover this merge."""


class ApprovalService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def verify_for_merge(self, proposal: IntegrationProposal) -> Approval:
        """Re-read the approval from the database right before a merge; fail closed.

        The proposal's own status and hash are not proof. The approval row must exist, be an
        approved and unexpired merge approval, and its history entry must tie it to this
        proposal and to this exact diff.
        """
        approval = (
            self.db.query(Approval)
            .populate_existing()
            .filter(Approval.id == proposal.approval_id)
            .one_or_none()
            if proposal.approval_id
            else None
        )
        if approval is None:
            raise MergeApprovalError("APPROVAL_MISSING: no approval record exists for this merge.")
        if approval.action_type != MERGE_APPROVAL_ACTION or approval.task_id != proposal.task_id:
            raise MergeApprovalError("APPROVAL_MISMATCH: the approval is for something else.")
        if approval.approval_status != "approved":
            raise MergeApprovalError(
                f"APPROVAL_NOT_GRANTED: the approval is '{approval.approval_status}'."
            )
        expires_at = approval.expires_at
        if expires_at is not None and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at is None or expires_at <= datetime.now(UTC):
            raise MergeApprovalError("APPROVAL_EXPIRED: approve the proposal again.")
        bound = (
            self.db.query(IntegrationApprovalHistory)
            .filter(
                IntegrationApprovalHistory.approval_id == approval.id,
                IntegrationApprovalHistory.proposal_id == proposal.id,
                IntegrationApprovalHistory.action == "approved",
                IntegrationApprovalHistory.diff_hash == proposal.diff_hash,
            )
            .count()
        )
        if not bound:
            raise MergeApprovalError("APPROVAL_DIFF_MISMATCH: the approval is for another diff.")
        return approval

    def create(
        self,
        *,
        task_id: str,
        session_id: str | None,
        action_type: str,
        action_description: str,
        risk_classification: str = "medium",
        timeout_seconds: int = 300,
    ) -> Approval:
        approval = Approval(
            task_id=task_id,
            session_id=session_id,
            action_type=action_type,
            action_description=action_description,
            risk_classification=risk_classification,
            approval_status="pending",
            expires_at=datetime.now(UTC) + timedelta(seconds=timeout_seconds),
        )
        self.db.add(approval)
        self.db.commit()
        self.db.refresh(approval)
        return approval

    def expire_pending(self) -> int:
        now = datetime.now(UTC)
        pending = (
            self.db.query(Approval)
            .filter(Approval.approval_status == "pending")
            .filter(Approval.expires_at.is_not(None))
            .filter(Approval.expires_at <= now)
            .all()
        )
        for approval in pending:
            approval.approval_status = "expired"
            approval.resolved_at = now
            approval.resolved_by = "timeout"
            self.db.add(
                AuditLog(
                    actor_type="system",
                    actor_id=None,
                    action="approval_expired",
                    resource_type="approval",
                    resource_id=approval.id,
                    result="expired",
                    metadata_json={"approval_id": approval.id},
                )
            )
        self.db.commit()
        return len(pending)

    def resolve(
        self,
        approval_id: str,
        approved: bool,
        resolved_by: str = "cli",
    ) -> Approval | None:
        approval = self.db.get(Approval, approval_id)
        if approval is None:
            return None
        if approval.approval_status != "pending":
            return approval
        approval.approval_status = "approved" if approved else "rejected"
        approval.resolved_at = datetime.now(UTC)
        approval.resolved_by = resolved_by
        self.db.add(approval)
        self.db.add(
            AuditLog(
                actor_type="user",
                actor_id=resolved_by,
                action="approval_resolved",
                resource_type="approval",
                resource_id=approval.id,
                result=approval.approval_status,
                metadata_json={
                    "approval_id": approval.id,
                    "session_id": approval.session_id,
                    "action_type": approval.action_type,
                },
            )
        )
        self.db.commit()
        self.db.refresh(approval)
        return approval
