from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.database.models import Approval, AuditLog


class ApprovalService:
    def __init__(self, db: Session) -> None:
        self.db = db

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
