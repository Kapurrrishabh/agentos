"""Integration proposal lifecycle, verification gating, diff-hash approval, and safe apply."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from app.database.models import (
    Artifact,
    AuditLog,
    IntegrationApprovalHistory,
    IntegrationCheck,
    IntegrationProposal,
    Project,
    ProposalStatus,
    Task,
    Workspace,
)
from app.services.approval_service import ApprovalService
from app.workspaces.integration import (
    GitIntegrationError,
    GitIntegrationManager,
    MainBranchProtectionError,
)
from app.workspaces.ownership import FileOwnershipManager
from app.workspaces.verification import VerificationCommand, VerificationRunner


class ProposalError(RuntimeError):
    """Base error for integration proposal operations."""


class InvalidProposalTransitionError(ValueError):
    """Raised when a proposal state transition is invalid."""


class StaleProposalError(ProposalError):
    """Raised when the source branch or diff hash changed after proposal creation or approval."""


PROPOSAL_TRANSITIONS: dict[ProposalStatus, frozenset[ProposalStatus]] = {
    ProposalStatus.CREATED: frozenset(
        {
            ProposalStatus.VALIDATING,
            ProposalStatus.CANCELLED,
        }
    ),
    ProposalStatus.VALIDATING: frozenset(
        {
            ProposalStatus.CHECKS_FAILED,
            ProposalStatus.READY_FOR_REVIEW,
            ProposalStatus.CANCELLED,
        }
    ),
    ProposalStatus.CHECKS_FAILED: frozenset(
        {
            ProposalStatus.VALIDATING,
            ProposalStatus.REJECTED,
            ProposalStatus.CANCELLED,
        }
    ),
    ProposalStatus.READY_FOR_REVIEW: frozenset(
        {
            ProposalStatus.VALIDATING,
            ProposalStatus.CHECKS_FAILED,
            ProposalStatus.APPROVED,
            ProposalStatus.REJECTED,
            ProposalStatus.CANCELLED,
        }
    ),
    ProposalStatus.REJECTED: frozenset(
        {
            ProposalStatus.VALIDATING,
            ProposalStatus.CANCELLED,
        }
    ),
    ProposalStatus.APPROVED: frozenset(
        {
            ProposalStatus.MERGE_IN_PROGRESS,
            ProposalStatus.READY_FOR_REVIEW,
            ProposalStatus.CHECKS_FAILED,
            ProposalStatus.REJECTED,
            ProposalStatus.CANCELLED,
        }
    ),
    ProposalStatus.MERGE_IN_PROGRESS: frozenset(
        {
            ProposalStatus.MERGED,
            ProposalStatus.MERGE_FAILED,
        }
    ),
    ProposalStatus.MERGED: frozenset(),
    ProposalStatus.MERGE_FAILED: frozenset(
        {
            ProposalStatus.VALIDATING,
            ProposalStatus.READY_FOR_REVIEW,
            ProposalStatus.APPROVED,
            ProposalStatus.CANCELLED,
        }
    ),
    ProposalStatus.CANCELLED: frozenset(),
}


def transition_proposal(current: str, target: ProposalStatus) -> None:
    try:
        current_status = ProposalStatus(current)
    except ValueError as exc:
        raise InvalidProposalTransitionError(f"Unknown proposal status: {current}") from exc
    if target not in PROPOSAL_TRANSITIONS[current_status]:
        raise InvalidProposalTransitionError(
            f"Invalid proposal transition: {current_status.value} -> {target.value}"
        )


class IntegrationProposalService:
    def __init__(
        self,
        db: Session,
        *,
        git_manager: GitIntegrationManager | None = None,
        verification_runner: VerificationRunner | None = None,
        ownership_manager: FileOwnershipManager | None = None,
        approval_service: ApprovalService | None = None,
    ) -> None:
        self.db = db
        self.git_manager = git_manager or GitIntegrationManager(db)
        self.verification_runner = verification_runner or VerificationRunner(db)
        self.ownership_manager = ownership_manager or FileOwnershipManager(db)
        self.approval_service = approval_service or ApprovalService(db)

    def _record_history(
        self,
        proposal: IntegrationProposal,
        *,
        action: str,
        actor_type: str = "system",
        actor_id: str | None = None,
        approval_id: str | None = None,
        reason: str | None = None,
        metadata: dict[str, object] | None = None,
    ) -> None:
        self.db.add(
            IntegrationApprovalHistory(
                proposal_id=proposal.id,
                approval_id=approval_id,
                proposal_version=proposal.version,
                diff_hash=proposal.diff_hash,
                action=action,
                actor_type=actor_type,
                actor_id=actor_id,
                reason=reason,
                metadata_json=dict(metadata or {}),
            )
        )
        self.db.add(
            AuditLog(
                actor_type=actor_type,
                actor_id=actor_id,
                action=f"integration_proposal_{action}",
                resource_type="integration_proposal",
                resource_id=proposal.id,
                result=proposal.status,
                metadata_json={
                    "proposal_id": proposal.id,
                    "version": proposal.version,
                    "diff_hash": proposal.diff_hash,
                    "source_branch": proposal.source_branch,
                    "target_branch": proposal.target_branch,
                    "reason": reason,
                    **dict(metadata or {}),
                },
            )
        )

    def _transition(self, proposal: IntegrationProposal, target: ProposalStatus) -> None:
        transition_proposal(proposal.status, target)
        proposal.status = target.value
        proposal.updated_at = datetime.now(UTC)
        self.db.add(proposal)

    def _resolve_entities(
        self, *, project_id: str, task_id: str, workspace_id: str
    ) -> tuple[Project, Task, Workspace]:
        project = self.db.get(Project, project_id)
        if project is None:
            raise ValueError(f"Project not found: {project_id}")
        task = self.db.get(Task, task_id)
        if task is None:
            raise ValueError(f"Task not found: {task_id}")
        workspace = self.db.get(Workspace, workspace_id)
        if workspace is None:
            raise ValueError(f"Workspace not found: {workspace_id}")
        if task.project_id != project.id or workspace.project_id != project.id:
            raise PermissionError("Task and workspace must belong to the requested project")
        return project, task, workspace

    def _invalidate_approval_if_stale(
        self,
        proposal: IntegrationProposal,
        live_metadata: dict[str, object],
        *,
        actor_id: str = "system",
    ) -> bool:
        live_diff_hash = str(live_metadata["diff_hash"])
        live_head = str(live_metadata["head_commit"])
        if live_diff_hash == proposal.diff_hash and live_head == proposal.head_commit:
            return False

        was_approved = proposal.status == ProposalStatus.APPROVED.value
        old_hash = proposal.diff_hash
        old_head = proposal.head_commit

        proposal.version += 1
        proposal.head_commit = live_head
        proposal.base_commit = str(live_metadata["base_commit"])
        proposal.changed_files_json = list(live_metadata["changed_files"])  # type: ignore[arg-type]
        proposal.diff_text = str(live_metadata["diff_text"])
        proposal.diff_hash = live_diff_hash
        proposal.approved_diff_hash = None
        proposal.approved_by = None
        proposal.approved_at = None

        if was_approved:
            self._transition(proposal, ProposalStatus.READY_FOR_REVIEW)

        self._record_history(
            proposal,
            action="invalidated",
            actor_type="system",
            actor_id=actor_id,
            approval_id=proposal.approval_id,
            reason="Branch or diff hash changed; previous approval invalidated",
            metadata={
                "old_diff_hash": old_hash,
                "new_diff_hash": live_diff_hash,
                "old_head_commit": old_head,
                "new_head_commit": live_head,
            },
        )
        self.db.commit()
        self.db.refresh(proposal)
        return True

    def create_proposal(
        self,
        *,
        project_id: str,
        task_id: str,
        workspace_id: str,
        target_branch: str | None = None,
        parent_proposal_id: str | None = None,
        run_verification: bool = True,
        verification_commands: list[VerificationCommand] | None = None,
    ) -> IntegrationProposal:
        project, task, workspace = self._resolve_entities(
            project_id=project_id, task_id=task_id, workspace_id=workspace_id
        )
        metadata = self.git_manager.inspect_branch(
            project, task, workspace, target_branch=target_branch
        )
        effective_target = str(metadata["target_branch"])
        changed_files = list(metadata["changed_files"])  # type: ignore[arg-type]

        ownership_check = self.ownership_manager.validate_changed_files(
            workspace=workspace, changed_files=changed_files
        )
        overlapping = self.git_manager.detect_overlapping_changes(project, workspace, changed_files)
        merge_conflicts = self.git_manager.detect_merge_conflicts(
            project, str(metadata["source_branch"]), effective_target
        )
        dep_validation = self.git_manager.validate_dependency_branches(project, task)

        conflicts_payload: dict[str, object] = {
            "merge_conflicts": merge_conflicts,
            "overlapping_changes": overlapping,
            "ownership_validation": ownership_check,
            "dependency_validation": dep_validation,
        }

        proposal = IntegrationProposal(
            project_id=project.id,
            task_id=task.id,
            workspace_id=workspace.id,
            source_branch=str(metadata["source_branch"]),
            target_branch=effective_target,
            base_commit=str(metadata["base_commit"]),
            head_commit=str(metadata["head_commit"]),
            changed_files_json=changed_files,
            diff_text=str(metadata["diff_text"]),
            diff_hash=str(metadata["diff_hash"]),
            conflicts_json=conflicts_payload,
            parent_proposal_id=parent_proposal_id,
            status=ProposalStatus.CREATED.value,
            version=1,
        )
        self.db.add(proposal)
        self.db.flush()
        self._record_history(
            proposal,
            action="requested",
            actor_type="system",
            reason="Integration proposal created from task branch",
        )

        # Persist diff artifact for audit evidence
        self.db.add(
            Artifact(
                project_id=project.id,
                task_id=task.id,
                artifact_type="integration_diff",
                file_path=workspace.worktree_path,
                checksum=proposal.diff_hash,
                metadata_json={
                    "proposal_id": proposal.id,
                    "source_branch": proposal.source_branch,
                    "target_branch": proposal.target_branch,
                    "base_commit": proposal.base_commit,
                    "head_commit": proposal.head_commit,
                    "changed_files": changed_files,
                },
            )
        )

        self._transition(proposal, ProposalStatus.VALIDATING)
        self.db.commit()
        self.db.refresh(proposal)

        wt_path = Path(workspace.worktree_path)
        working_dir = wt_path if wt_path.is_dir() else Path(project.root_path)
        verification = self.verification_runner.run_for_proposal(
            proposal,
            working_dir=working_dir,
            commands=verification_commands,
            skip_execution=not run_verification,
        )
        proposal.verification_json = verification

        has_blockers = (
            not verification["all_passed"]
            or not ownership_check["valid"]
            or bool(merge_conflicts["has_conflicts"])
        )
        if has_blockers:
            reasons: list[str] = []
            if not verification["all_passed"]:
                reasons.append(f"failed checks: {verification['failed_checks']}")
            if not ownership_check["valid"]:
                reasons.append(f"ownership violations: {ownership_check['violations']}")
            if merge_conflicts["has_conflicts"]:
                reasons.append(f"merge conflicts: {merge_conflicts['conflicting_files']}")
            proposal.error_message = "; ".join(reasons)
            self._transition(proposal, ProposalStatus.CHECKS_FAILED)
        else:
            proposal.error_message = None
            self._transition(proposal, ProposalStatus.READY_FOR_REVIEW)

        self.db.commit()
        self.db.refresh(proposal)
        return proposal

    def refresh_proposal(
        self,
        proposal_id: str,
        *,
        run_verification: bool = True,
        verification_commands: list[VerificationCommand] | None = None,
    ) -> IntegrationProposal:
        proposal = self.get_proposal(proposal_id)
        project, task, workspace = self._resolve_entities(
            project_id=proposal.project_id,
            task_id=proposal.task_id,
            workspace_id=proposal.workspace_id,
        )
        metadata = self.git_manager.inspect_branch(
            project, task, workspace, target_branch=proposal.target_branch
        )
        self._invalidate_approval_if_stale(proposal, metadata)

        if proposal.status in {
            ProposalStatus.MERGED.value,
            ProposalStatus.CANCELLED.value,
        }:
            return proposal

        self._transition(proposal, ProposalStatus.VALIDATING)
        changed_files = list(metadata["changed_files"])  # type: ignore[arg-type]
        ownership_check = self.ownership_manager.validate_changed_files(
            workspace=workspace, changed_files=changed_files
        )
        overlapping = self.git_manager.detect_overlapping_changes(project, workspace, changed_files)
        merge_conflicts = self.git_manager.detect_merge_conflicts(
            project, str(metadata["source_branch"]), proposal.target_branch
        )
        dep_validation = self.git_manager.validate_dependency_branches(project, task)
        proposal.conflicts_json = {
            "merge_conflicts": merge_conflicts,
            "overlapping_changes": overlapping,
            "ownership_validation": ownership_check,
            "dependency_validation": dep_validation,
        }
        self.db.commit()

        wt_path = Path(workspace.worktree_path)
        working_dir = wt_path if wt_path.is_dir() else Path(project.root_path)
        verification = self.verification_runner.run_for_proposal(
            proposal,
            working_dir=working_dir,
            commands=verification_commands,
            skip_execution=not run_verification,
        )
        proposal.verification_json = verification

        if (
            not verification["all_passed"]
            or not ownership_check["valid"]
            or bool(merge_conflicts["has_conflicts"])
        ):
            self._transition(proposal, ProposalStatus.CHECKS_FAILED)
        else:
            proposal.error_message = None
            self._transition(proposal, ProposalStatus.READY_FOR_REVIEW)

        self.db.commit()
        self.db.refresh(proposal)
        return proposal

    def get_proposal(self, proposal_id: str) -> IntegrationProposal:
        proposal = self.db.get(IntegrationProposal, proposal_id)
        if proposal is None:
            raise ValueError(f"Integration proposal not found: {proposal_id}")
        return proposal

    def list_proposals(
        self,
        *,
        project_id: str | None = None,
        status: str | None = None,
    ) -> list[IntegrationProposal]:
        query = self.db.query(IntegrationProposal)
        if project_id is not None:
            query = query.filter(IntegrationProposal.project_id == project_id)
        if status is not None:
            query = query.filter(IntegrationProposal.status == status)
        return query.order_by(IntegrationProposal.created_at.desc()).all()

    def get_checks(self, proposal_id: str) -> list[IntegrationCheck]:
        return (
            self.db.query(IntegrationCheck)
            .filter(IntegrationCheck.proposal_id == proposal_id)
            .order_by(IntegrationCheck.executed_at.asc())
            .all()
        )

    def get_history(self, proposal_id: str) -> list[IntegrationApprovalHistory]:
        return (
            self.db.query(IntegrationApprovalHistory)
            .filter(IntegrationApprovalHistory.proposal_id == proposal_id)
            .order_by(IntegrationApprovalHistory.created_at.asc())
            .all()
        )

    def get_summary(self, proposal_id: str) -> dict[str, object]:
        proposal = self.get_proposal(proposal_id)
        task = self.db.get(Task, proposal.task_id)
        project = self.db.get(Project, proposal.project_id)
        checks = self.get_checks(proposal.id)
        history = self.get_history(proposal.id)
        is_protected = (
            self.git_manager.is_protected_branch(project, proposal.target_branch)
            if project is not None
            else True
        )
        return {
            "proposal_id": proposal.id,
            "project_id": proposal.project_id,
            "task_id": proposal.task_id,
            "task_name": task.name if task else "",
            "requesting_agent_id": task.assigned_agent_id if task else None,
            "workspace_id": proposal.workspace_id,
            "source_branch": proposal.source_branch,
            "target_branch": proposal.target_branch,
            "target_protected": is_protected,
            "base_commit": proposal.base_commit,
            "head_commit": proposal.head_commit,
            "changed_files": list(proposal.changed_files_json or []),
            "diff_hash": proposal.diff_hash,
            "approved_diff_hash": proposal.approved_diff_hash,
            "version": proposal.version,
            "status": proposal.status,
            "verification": dict(proposal.verification_json or {}),
            "conflicts": dict(proposal.conflicts_json or {}),
            "error_message": proposal.error_message,
            "approved_by": proposal.approved_by,
            "approved_at": proposal.approved_at.isoformat() if proposal.approved_at else None,
            "rejected_by": proposal.rejected_by,
            "rejected_reason": proposal.rejected_reason,
            "merge_commit": proposal.merge_commit,
            "checks_count": len(checks),
            "history_count": len(history),
        }

    def approve(
        self,
        proposal_id: str,
        *,
        actor: str = "cli",
        note: str | None = None,
    ) -> IntegrationProposal:
        proposal = self.get_proposal(proposal_id)
        project, task, workspace = self._resolve_entities(
            project_id=proposal.project_id,
            task_id=proposal.task_id,
            workspace_id=proposal.workspace_id,
        )
        # Re-verify diff hash hasn't drifted before granting approval
        live = self.git_manager.inspect_branch(
            project, task, workspace, target_branch=proposal.target_branch
        )
        if self._invalidate_approval_if_stale(proposal, live, actor_id=actor):
            raise StaleProposalError(
                f"Proposal {proposal.id} is stale (diff changed); re-validate before approving."
            )

        if proposal.status != ProposalStatus.READY_FOR_REVIEW.value:
            raise InvalidProposalTransitionError(
                f"Proposal {proposal.id} cannot be approved from status {proposal.status}"
            )

        is_protected = self.git_manager.is_protected_branch(project, proposal.target_branch)
        approval = self.approval_service.create(
            task_id=proposal.task_id,
            session_id=None,
            action_type="integration_merge_approval",
            action_description=(
                f"Approve integration proposal {proposal.id} "
                f"({proposal.source_branch} -> {proposal.target_branch}) "
                f"v{proposal.version} diff={proposal.diff_hash[:12]}"
            ),
            risk_classification="high" if is_protected else "medium",
        )
        self.approval_service.resolve(approval.id, approved=True, resolved_by=actor)

        now = datetime.now(UTC)
        proposal.approval_id = approval.id
        proposal.approved_diff_hash = proposal.diff_hash
        proposal.approved_by = actor
        proposal.approved_at = now
        self._transition(proposal, ProposalStatus.APPROVED)
        self._record_history(
            proposal,
            action="approved",
            actor_type="user",
            actor_id=actor,
            approval_id=approval.id,
            reason=note or "Explicitly approved for integration",
            metadata={"approved_diff_hash": proposal.approved_diff_hash},
        )
        self.db.commit()
        self.db.refresh(proposal)
        return proposal

    def reject(
        self,
        proposal_id: str,
        *,
        actor: str = "cli",
        reason: str = "Rejected by reviewer",
    ) -> IntegrationProposal:
        proposal = self.get_proposal(proposal_id)
        if proposal.status not in {
            ProposalStatus.READY_FOR_REVIEW.value,
            ProposalStatus.CHECKS_FAILED.value,
            ProposalStatus.APPROVED.value,
        }:
            raise InvalidProposalTransitionError(
                f"Proposal {proposal.id} cannot be rejected from status {proposal.status}"
            )

        approval = self.approval_service.create(
            task_id=proposal.task_id,
            session_id=None,
            action_type="integration_merge_approval",
            action_description=f"Reject integration proposal {proposal.id}: {reason}",
            risk_classification="medium",
        )
        self.approval_service.resolve(approval.id, approved=False, resolved_by=actor)

        now = datetime.now(UTC)
        proposal.approval_id = approval.id
        proposal.approved_diff_hash = None
        proposal.rejected_by = actor
        proposal.rejected_reason = reason
        proposal.rejected_at = now
        self._transition(proposal, ProposalStatus.REJECTED)
        self._record_history(
            proposal,
            action="rejected",
            actor_type="user",
            actor_id=actor,
            approval_id=approval.id,
            reason=reason,
        )
        self.db.commit()
        self.db.refresh(proposal)
        return proposal

    def cancel(
        self,
        proposal_id: str,
        *,
        actor: str = "cli",
        reason: str = "Cancelled",
    ) -> IntegrationProposal:
        proposal = self.get_proposal(proposal_id)
        self._transition(proposal, ProposalStatus.CANCELLED)
        proposal.error_message = reason
        self._record_history(
            proposal,
            action="cancelled",
            actor_type="user",
            actor_id=actor,
            reason=reason,
        )
        self.db.commit()
        self.db.refresh(proposal)
        return proposal

    def apply(
        self,
        proposal_id: str,
        *,
        actor: str = "cli",
        allow_protected: bool = False,
    ) -> IntegrationProposal:
        """Apply an approved proposal if diff hash is unchanged and target protection allows."""
        proposal = self.get_proposal(proposal_id)
        if proposal.status != ProposalStatus.APPROVED.value:
            raise InvalidProposalTransitionError(
                f"Proposal {proposal.id} must be APPROVED before apply (status={proposal.status})"
            )
        if not proposal.approved_diff_hash:
            raise ProposalError(f"Proposal {proposal.id} has no bound approved_diff_hash")

        project, task, workspace = self._resolve_entities(
            project_id=proposal.project_id,
            task_id=proposal.task_id,
            workspace_id=proposal.workspace_id,
        )

        # Invalidate approval immediately if branch/diff drifted since approval
        live = self.git_manager.inspect_branch(
            project, task, workspace, target_branch=proposal.target_branch
        )
        if self._invalidate_approval_if_stale(proposal, live, actor_id=actor):
            raise StaleProposalError(
                f"Approval invalidated for proposal {proposal.id}: "
                "diff hash changed after approval."
            )
        if proposal.approved_diff_hash != proposal.diff_hash:
            raise StaleProposalError(
                f"Approval diff hash mismatch for proposal {proposal.id}; re-approve required."
            )

        # Protected branch check BEFORE transitioning to MERGE_IN_PROGRESS
        if (
            self.git_manager.is_protected_branch(project, proposal.target_branch)
            and not allow_protected
        ):
            raise MainBranchProtectionError(
                f"Target branch '{proposal.target_branch}' is protected. "
                "Re-run with allow_protected=True / --allow-protected after confirming."
            )

        self._transition(proposal, ProposalStatus.MERGE_IN_PROGRESS)
        self.db.commit()

        try:
            merge_result = self.git_manager.apply_merge(
                project,
                proposal,
                allow_protected_target=allow_protected,
            )
        except (GitIntegrationError, MainBranchProtectionError) as exc:
            proposal.error_message = str(exc)
            self._transition(proposal, ProposalStatus.MERGE_FAILED)
            self._record_history(
                proposal,
                action="merge_failed",
                actor_type="user",
                actor_id=actor,
                approval_id=proposal.approval_id,
                reason=str(exc),
            )
            self.db.commit()
            self.db.refresh(proposal)
            raise

        proposal.merge_commit = str(merge_result["merge_commit"])
        proposal.merged_at = datetime.now(UTC)
        proposal.error_message = None
        self._transition(proposal, ProposalStatus.MERGED)
        self._record_history(
            proposal,
            action="applied",
            actor_type="user",
            actor_id=actor,
            approval_id=proposal.approval_id,
            reason=f"Merged into {proposal.target_branch}",
            metadata={"merge_commit": proposal.merge_commit},
        )
        self.db.commit()
        self.db.refresh(proposal)
        return proposal
