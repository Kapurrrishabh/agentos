from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Base
from app.services.approval_service import ApprovalService


def test_approval_resolution_is_audited(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'approval.db'}")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    approval = ApprovalService(db).create(
        task_id="task-1",
        session_id="session-1",
        action_type="shell",
        action_description="git status",
        risk_classification="low",
        timeout_seconds=60,
    )
    resolved = ApprovalService(db).resolve(approval.id, approved=True, resolved_by="tester")
    assert resolved is not None
    assert resolved.approval_status == "approved"
    assert resolved.resolved_by == "tester"


def test_approval_timeout_is_persistent(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'timeout.db'}")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    approval = ApprovalService(db).create(
        task_id="task-1",
        session_id="session-1",
        action_type="shell",
        action_description="rm -rf temp",
        risk_classification="high",
        timeout_seconds=1,
    )
    approval.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db.commit()
    expired = ApprovalService(db).expire_pending()
    db.refresh(approval)
    assert expired == 1
    assert approval.approval_status == "expired"
