"""Send a change back to the agent that made it, with the reason why it was not accepted.

The earlier work stays in the task's workspace, so a correction pays for the correction only and
not for planning and making the whole change again.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.dag_scheduler import DAGScheduler
from app.core.task_state import transition_task
from app.database.models import (
    Artifact,
    IntegrationCheck,
    IntegrationProposal,
    Project,
    Task,
    TaskCheckpoint,
    TaskStatus,
    Workspace,
)
from app.memory.issues import correction_started
from app.services.review_state import latest_proposal, review_of
from app.services.workspace_service import WorkspaceService
from app.workspaces.proposals import IntegrationProposalService, ProposalStatus

# The kind of artifact in which a change proposed by free models is kept.
WORKER_PATCH = "worker_patch"
CORRECTION_CHECKPOINT = "correction"
MAX_OUTPUT_CHARS = 3000


def failed_check_output(db: Session, proposal: IntegrationProposal, *, limit: int) -> str:
    """The end of what each failed check printed. Secrets were removed when it was stored."""
    parts: list[str] = []
    for check in (proposal.verification_json or {}).get("checks") or []:
        row = db.get(IntegrationCheck, check.get("id")) if check.get("id") else None
        if row is None or not check.get("executed") or check.get("status") == "PASSED":
            continue
        text = "\n".join(part.strip("\n") for part in (row.stdout, row.stderr) if part.strip())
        cut = text[-limit:]
        shown = f"[shortened]\n{cut}" if len(text) > len(cut) else cut
        parts.append(f"$ {row.command}  (exit code {row.exit_code})\n{shown}")
    return "\n\n".join(parts)


def can_be_corrected(db: Session, proposal: IntegrationProposal) -> bool:
    """Whether the agent can do something about it.

    A check that waits for the person's approval, or a program that is missing, is not the
    agent's to solve, and asking it would only spend a turn.
    """
    if proposal.status == ProposalStatus.REJECTED.value:
        return True
    if proposal.status != ProposalStatus.CHECKS_FAILED.value:
        return False
    return has_conflicts(proposal) or any(
        check.get("executed") and check.get("status") != "PASSED"
        for check in (proposal.verification_json or {}).get("checks") or []
    )


def has_conflicts(proposal: IntegrationProposal) -> bool:
    found = (proposal.conflicts_json or {}).get("merge_conflicts") or {}
    return bool(found.get("has_conflicts"))


def _is_marked(workspace: Workspace, name: str) -> bool:
    """Git marks conflicts in text only. Of a binary file it keeps one version."""
    path = Path(workspace.worktree_path) / name
    return path.is_file() and not path.is_symlink() and b"<<<<<<< " in path.read_bytes()


def reopen_for_correction(db: Session, task: Task) -> str | None:
    """Make a task whose change was not accepted ready again. Returns the reason, if it was."""
    proposal = latest_proposal(db, task)
    if (
        task.status != TaskStatus.VERIFYING.value
        or proposal is None
        or not can_be_corrected(db, proposal)
    ):
        return None
    rejected = proposal.status == ProposalStatus.REJECTED.value
    said = proposal.rejected_reason if rejected else proposal.error_message
    reason = said or ("rejected" if rejected else "checks failed")
    review = review_of(db, proposal)
    payload: dict[str, object] = {
        "proposal_id": proposal.id,
        "diff_hash": proposal.diff_hash,
        "said_by": "person" if rejected else "checks",
        "reason": reason,
        "output": failed_check_output(db, proposal, limit=MAX_OUTPUT_CHARS),
        "review_task_id": review.id if review is not None else "",
    }
    workspace = db.get(Workspace, proposal.workspace_id)
    if has_conflicts(proposal) and workspace is not None:
        # Before anything else changes: if this fails, the change stays as it is.
        service, project = WorkspaceService(db), db.get(Project, proposal.project_id)
        # Only the agent's own part, not commits of the person that the branch was built on.
        start = service.start_of_change(workspace, project) if project is not None else None
        both = service.replay_on(
            workspace, start or proposal.base_commit, proposal.head_commit, proposal.target_branch
        )
        payload["marked"] = [name for name in both if _is_marked(workspace, name)]
        payload["replaced"] = [name for name in both if not _is_marked(workspace, name)]
    IntegrationProposalService(db).cancel(
        proposal.id, actor="agentos", reason=f"Sent back for correction: {reason}"
    )
    db.add(
        TaskCheckpoint(
            task_id=task.id, checkpoint_type=CORRECTION_CHECKPOINT, payload_json=payload
        )
    )
    transition_task(task.status, TaskStatus.FAILED)
    task.status = TaskStatus.FAILED.value
    task.error_message = reason
    db.commit()
    DAGScheduler(db).retry(task.id)
    correction_started(db, task)
    return reason


def newest_patch(db: Session, task: Task) -> Artifact | None:
    """What a free model proposed for ``task`` as it stands now.

    A proposal from before the change was sent back is a part of that change already.
    """
    asked = _correction_row(db, task)
    patch = (
        db.query(Artifact)
        .filter(Artifact.task_id == task.id, Artifact.artifact_type == WORKER_PATCH)
        .order_by(Artifact.created_at.desc())
        .first()
    )
    if patch is None or (asked is not None and patch.created_at <= asked.created_at):
        return None
    return patch


def requested_correction(db: Session, task: Task) -> dict[str, Any] | None:
    row = _correction_row(db, task)
    return dict(row.payload_json or {}) if row is not None else None


def _correction_row(db: Session, task: Task) -> TaskCheckpoint | None:
    return (
        db.query(TaskCheckpoint)
        .filter(
            TaskCheckpoint.task_id == task.id,
            TaskCheckpoint.checkpoint_type == CORRECTION_CHECKPOINT,
        )
        .order_by(TaskCheckpoint.created_at.desc())
        .first()
    )
