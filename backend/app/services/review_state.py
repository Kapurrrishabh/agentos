"""Remember which version of a change a senior agent reviewed."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.roles import REVIEWER_ROLES
from app.database.models import (
    IntegrationProposal,
    Task,
    TaskCheckpoint,
    TaskDependency,
    TaskStatus,
)
from app.services.companion_steps import change_under_review

REVIEWED_CHECKPOINT = "reviewed_change"


def latest_proposal(db: Session, task: Task) -> IntegrationProposal | None:
    return (
        db.query(IntegrationProposal)
        .filter(IntegrationProposal.task_id == task.id)
        .order_by(IntegrationProposal.created_at.desc())
        .first()
    )


def proposal_under_review(db: Session, review: Task) -> IntegrationProposal | None:
    """The waiting proposal that ``review`` is about, if there is one."""
    if review.role_required not in REVIEWER_ROLES:
        return None
    for row in db.query(TaskDependency).filter(TaskDependency.task_id == review.id):
        step = db.get(Task, row.depends_on_task_id)
        change = change_under_review(db, step) if step is not None else None
        if change is not None:
            return latest_proposal(db, change)
    return None


def record_review(db: Session, review: Task) -> None:
    proposal = proposal_under_review(db, review)
    if proposal is None:
        return
    db.add(
        TaskCheckpoint(
            task_id=review.id,
            checkpoint_type=REVIEWED_CHECKPOINT,
            payload_json={"proposal_id": proposal.id, "diff_hash": proposal.diff_hash},
        )
    )
    db.commit()


def _reviews(db: Session, proposal: IntegrationProposal) -> list[tuple[Task, dict[str, str]]]:
    """Finished reviews of any version of this task's change, newest first."""
    versions = {
        row.id for row in db.query(IntegrationProposal.id).filter_by(task_id=proposal.task_id)
    }
    task = db.get(Task, proposal.task_id)
    rows = (
        db.query(TaskCheckpoint, Task)
        .join(Task, TaskCheckpoint.task_id == Task.id)
        .filter(
            TaskCheckpoint.checkpoint_type == REVIEWED_CHECKPOINT,
            Task.parent_task_id == (task.parent_task_id if task is not None else None),
        )
        .order_by(TaskCheckpoint.created_at.desc())
        .all()
    )
    found = [(review, dict(row.payload_json or {})) for row, review in rows]
    return [(review, seen) for review, seen in found if seen.get("proposal_id") in versions]


def review_of(db: Session, proposal: IntegrationProposal) -> Task | None:
    """The newest review of exactly this proposal."""
    for review, seen in _reviews(db, proposal):
        if seen.get("proposal_id") == proposal.id:
            return review
    return None


def review_notice(db: Session, proposal: IntegrationProposal) -> tuple[str, Task] | None:
    """What a person should know about reviews before approving, and the step to run for one."""
    task = db.get(Task, proposal.task_id)
    if task is None or task.parent_task_id is None:
        return None
    steps = (
        db.query(Task)
        .filter(Task.parent_task_id == task.parent_task_id, Task.role_required.in_(REVIEWER_ROLES))
        .order_by(Task.created_at)
        .all()
    )
    reviews = _reviews(db, proposal)
    seen_now = {
        review.role_required
        for review, seen in reviews
        if seen.get("diff_hash") == proposal.diff_hash
    }
    if "security_reviewer" in seen_now:
        return None  # It covers the code as well.
    for step in steps:
        # A review that failed or was interrupted has not been done either.
        waits = step.status not in {TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value}
        if step.role_required == "security_reviewer" and waits:
            about = proposal_under_review(db, step)
            if about is not None and about.id == proposal.id:
                return (
                    "The security review of this change has not been done. To do it before the "
                    "merge",
                    step,
                )
    # A code review does not replace a security review of an earlier version.
    for role in ("security_reviewer", "code_reviewer"):
        earlier = [review for review, _seen in reviews if review.role_required == role]
        if earlier and role not in seen_now:
            kind = "the security review" if role == "security_reviewer" else "the review"
            return (f"This is not the version that {kind} saw. For a new review", earlier[0])
    if reviews:
        return None
    # The review may have been done on the code alone, before the tests and docs were written.
    for step in steps:
        needs = db.query(TaskDependency).filter_by(task_id=step.id, depends_on_task_id=task.id)
        if step.status == TaskStatus.COMPLETED.value and needs.count():
            return ("The review did not cover this change. For a review of it", step)
    return None
