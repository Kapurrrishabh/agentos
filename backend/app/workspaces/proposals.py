"""Integration proposal lifecycle, verification gating, diff-hash approval, and safe apply."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.liveness import is_owner_alive, process_token
from app.database.models import (
    Artifact,
    AuditLog,
    IntegrationApprovalHistory,
    IntegrationCheck,
    IntegrationProposal,
    Project,
    ProposalStatus,
    Task,
    TaskCheckpoint,
    TaskStatus,
    Workspace,
)
from app.memory.issues import (
    change_merged,
    change_undone,
    issue_from_person,
    issues_from_checks,
    new_version,
)
from app.observability.logger import log_event
from app.security.file_policy import is_sensitive_name
from app.security.git import read_blobs, run_git
from app.security.redaction import SecretRedactor
from app.services import outcomes
from app.services.approval_service import (
    MERGE_APPROVAL_ACTION,
    MERGE_APPROVAL_SECONDS,
    ApprovalService,
    MergeApprovalError,
)
from app.workspaces.integration import (
    GitIntegrationError,
    GitIntegrationManager,
    MainBranchProtectionError,
)
from app.workspaces.ownership import FileOwnershipManager
from app.workspaces.verification import (
    VALID_CHECK_TYPES,
    VerificationCommand,
    VerificationRunner,
)
from app.workspaces.verification_approval import REASON_EXECUTABLE_NOT_FOUND


class ProposalError(RuntimeError):
    """Base error for integration proposal operations."""


class InvalidProposalTransitionError(ValueError):
    """Raised when a proposal state transition is invalid."""


class UnverifiedProposalError(ProposalError):
    """Raised when approving a change with no passing checks without saying so explicitly."""


class StaleProposalError(ProposalError):
    """Raised when the source branch or diff hash changed after proposal creation or approval."""


PROPOSAL_WORK_CHECKPOINT = "proposal_work"
NO_REASON = "The reviewer gave no reason"
FOUND_IN_TARGET = "found_in_target"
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
            ProposalStatus.PREFLIGHT_FAILED,
            ProposalStatus.MERGE_IN_PROGRESS,
            ProposalStatus.READY_FOR_REVIEW,
            ProposalStatus.CHECKS_FAILED,
            ProposalStatus.REJECTED,
            ProposalStatus.CANCELLED,
        }
    ),
    ProposalStatus.PREFLIGHT_FAILED: frozenset(
        {
            ProposalStatus.CHECKS_FAILED,
            ProposalStatus.APPROVED,
            ProposalStatus.MERGE_IN_PROGRESS,
            ProposalStatus.VALIDATING,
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


def _only_missing_programs(verification: dict[str, object]) -> bool:
    """Whether nothing failed, but some checks need a program that is not installed.

    Running them again cannot help, so the person decides: approve() then asks them to accept
    the change as unverified.
    """
    checks = verification.get("checks")
    open_checks = [
        check
        for check in (checks if isinstance(checks, list) else [])
        if check.get("status") != "PASSED"
    ]
    return bool(open_checks) and all(
        check.get("reason_code") == REASON_EXECUTABLE_NOT_FOUND for check in open_checks
    )


def missing_programs(verification: dict[str, object] | None) -> str | None:
    """Explain checks that could not start because their program is not installed."""
    checks = (verification or {}).get("checks")
    commands = [
        str(check.get("command"))
        for check in (checks if isinstance(checks, list) else [])
        if check.get("reason_code") == REASON_EXECUTABLE_NOT_FOUND
    ]
    if not commands:
        return None
    return (
        f"Not run, because the program was not found: {'; '.join(commands)}. Install it, or give "
        "its full path in .agentos.json. Programs are looked up in the standard folders only"
    )


CHECKS_WAIT = "These checks need your approval before they run"


def checks_wait_for_person(proposal: IntegrationProposal) -> bool:
    """Whether nothing is wrong with the change: only nobody has allowed its checks yet."""
    return (proposal.error_message or "").startswith(CHECKS_WAIT) and "; " not in str(
        proposal.error_message
    )


def _explain_checks(verification: dict[str, object]) -> str:
    """Say what stopped the checks and what to do about it."""
    names = ", ".join(map(str, verification["failed_checks"])) or "unknown"  # type: ignore[call-overload]
    codes = list(map(str, verification.get("reason_codes") or []))  # type: ignore[call-overload]
    if verification.get("status") == "INVALID_CONFIG":
        allowed = ", ".join(sorted(VALID_CHECK_TYPES | {"tests"}))
        return (
            f"The checks in .agentos.json or pyproject.toml are not valid ({', '.join(codes)}). "
            f"Give each one a command and one of these names: {allowed}"
        )
    waiting = {"APPROVAL_REQUIRED", "APPROVAL_EXPIRED"}
    if codes and all(any(code.endswith(end) for end in waiting) for code in codes):
        return (
            f"{CHECKS_WAIT}: {names}. "
            "Verify the proposal again at a terminal and AgentOS will ask"
        )
    failed = f"failed checks: {names}" + (f" ({', '.join(codes)})" if codes else "")
    missing = missing_programs(verification)
    return f"{failed}. {missing}" if missing else failed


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

    def _follow_target(
        self, project: Project, task: Task, workspace: Workspace, target: str
    ) -> tuple[str, list[str]]:
        """Return the branch the change goes to, and the files where it does not fit on it."""
        service = self.git_manager.workspace_service
        if self.git_manager.resolve_branch_commit(Path(project.root_path), target) is None:
            target = service.target_branch(workspace, project)
        try:
            return target, service.follow_target(project, task, workspace, target)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            raise ProposalError(
                f"'{target}' was rewritten, and the change could not be moved to it: {exc}"
            ) from exc

    def _inspect(
        self,
        project: Project,
        task: Task,
        workspace: Workspace,
        target: str | None,
        unfit: list[str],
    ) -> dict[str, object]:
        """Inspect the change. While it does not fit, compare it with where it began."""
        start = (
            self.git_manager.workspace_service.start_of_change(workspace, project)
            if unfit
            else None
        )
        return self.git_manager.inspect_branch(
            project, task, workspace, base_commit=start, target_branch=target
        )

    def _conflicts(
        self, project: Project, metadata: dict[str, object], target: str, unfit: list[str]
    ) -> dict[str, object]:
        if unfit:
            return {"has_conflicts": True, "conflicting_files": sorted(unfit), "output": ""}
        return self.git_manager.detect_merge_conflicts(
            project, str(metadata["source_branch"]), target
        )

    def _refuse_if_rewritten(self, proposal: IntegrationProposal, actor: str) -> None:
        """Withdraw what was seen or approved if the target branch was rewritten since."""
        project, task, workspace = self._resolve_entities(
            project_id=proposal.project_id,
            task_id=proposal.task_id,
            workspace_id=proposal.workspace_id,
        )
        old_target, old_head = proposal.target_branch, proposal.head_commit
        target, unfit = self._follow_target(project, task, workspace, old_target)
        head = self.git_manager.resolve_branch_commit(
            Path(project.root_path), workspace.branch_name
        )
        if target == old_target and not unfit and head == old_head:
            return
        if unfit or target != old_target or not self._is_descendant(project, old_head, head):
            self.refresh_proposal(proposal.id, run_verification=False)
            if unfit:
                raise GitIntegrationError(proposal.error_message or "merge conflicts")
            if proposal.status == ProposalStatus.CANCELLED.value:
                raise ProposalError(proposal.error_message or "This change is done.")
            raise StaleProposalError(
                f"Your branch is not the one this change was made for any more. The change now "
                f"sits on the current '{target}'. Look at it again, then approve it again."
            )

    def _is_descendant(self, project: Project, old: str, new: str | None) -> bool:
        return new is not None and (
            run_git(
                project.root_path, "merge-base", "--is-ancestor", old, new, check=False
            ).returncode
            == 0
        )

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
        human_actor: str | None = None,
    ) -> IntegrationProposal:
        project, task, workspace = self._resolve_entities(
            project_id=project_id, task_id=task_id, workspace_id=workspace_id
        )
        unfit: list[str] = []
        if target_branch is not None:
            target_branch, unfit = self._follow_target(project, task, workspace, target_branch)
        metadata = self._inspect(project, task, workspace, target_branch, unfit)
        effective_target = str(metadata["target_branch"])
        changed_files = list(metadata["changed_files"])  # type: ignore[arg-type]

        ownership_check = self.ownership_manager.validate_changed_files(
            workspace=workspace, changed_files=changed_files
        )
        overlapping = self.git_manager.detect_overlapping_changes(project, workspace, changed_files)
        merge_conflicts = self._conflicts(project, metadata, effective_target, unfit)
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
        self._note_owner(proposal)
        self.db.commit()
        self.db.refresh(proposal)

        wt_path = Path(workspace.worktree_path)
        working_dir = wt_path if wt_path.is_dir() else Path(project.root_path)
        try:
            verification = self.verification_runner.run_for_proposal(
                proposal,
                working_dir=working_dir,
                commands=verification_commands,
                skip_execution=not run_verification,
                # With a person at the terminal, unapproved commands are shown for approval.
                interactive_tty=human_actor is not None,
                human_actor=human_actor,
            )
            if run_verification and verification.get("status") != "INVALID_CONFIG":
                verification = outcomes.check_outcome(
                    self.db,
                    self.verification_runner,
                    proposal,
                    working_dir,
                    verification,
                    human_actor=human_actor,
                )
            self._stop_if_given_up(proposal)
            proposal.verification_json = verification
            self._record_validation(proposal, ownership_check, merge_conflicts, run_verification)
            self._stop_if_given_up(proposal)
            self.db.commit()
        except BaseException:
            # Also Ctrl+C: the change is finished work, and must never get stuck in its checks.
            self.db.rollback()
            self._settle_checks(proposal)
            raise
        self.db.refresh(proposal)
        return proposal

    def _unsafe_files(self, project: Project, proposal: IntegrationProposal) -> list[str]:
        """Check every committed file for secrets, whoever made the commit."""
        repo = Path(project.root_path)
        redactor = SecretRedactor()
        found: list[str] = []
        commits = run_git(
            repo, "rev-list", f"{proposal.base_commit}..{proposal.head_commit}", check=False
        ).stdout.split()
        for commit in commits:
            # Each commit reaches the target branch, so a secret removed later still counts.
            listed = run_git(
                repo,
                "diff-tree",
                "--no-commit-id",
                "--name-only",
                "--no-renames",
                "--diff-filter=d",
                "--root",
                "-r",
                "-c",  # Also what a merge commit itself changed.
                "-z",
                commit,
                check=False,
            ).stdout.split("\0")
            names = [name for name in listed if name and name not in found]
            for name, content in read_blobs(repo, commit, names):
                if is_sensitive_name(name) or redactor.contains_secret(
                    content, source_code=True, file_name=name
                ):
                    found.append(name)
        return found

    def _record_validation(
        self,
        proposal: IntegrationProposal,
        ownership_check: dict[str, object],
        merge_conflicts: dict[str, object],
        run_verification: bool,
    ) -> None:
        """Move a validated proposal to review, or to CHECKS_FAILED with the reasons."""
        verification = dict(proposal.verification_json or {})
        reasons: list[str] = []
        # Without configured commands there is nothing to fail. The proposal can be reviewed,
        # but approve() then needs the reviewer to accept it as unverified.
        if (
            run_verification
            and not verification["all_passed"]
            and verification.get("status") != "NOT_CONFIGURED"
            and not _only_missing_programs(verification)
        ):
            reasons.append(_explain_checks(verification))
        if not ownership_check["valid"]:
            reasons.append(f"ownership violations: {ownership_check['violations']}")
        if merge_conflicts["has_conflicts"]:
            reasons.append(f"merge conflicts: {merge_conflicts['conflicting_files']}")
        project = self.db.get(Project, proposal.project_id)
        unsafe = self._unsafe_files(project, proposal) if project is not None else []
        if unsafe:
            proposal.diff_text = SecretRedactor().redact_text(proposal.diff_text)
            reasons.append(
                f"files that hold or may hold secrets: {', '.join(unsafe[:5])}. "
                "Cancel this task and plan it again without them"
            )
        proposal.error_message = "; ".join(reasons) or None
        change = self.db.get(Task, proposal.task_id)
        if change is not None:
            new_version(self.db, change, proposal.head_commit)
        issues_from_checks(self.db, proposal)
        self._transition(
            proposal,
            ProposalStatus.CHECKS_FAILED if reasons else ProposalStatus.READY_FOR_REVIEW,
        )

    def refresh_proposal(
        self,
        proposal_id: str,
        *,
        run_verification: bool = True,
        verification_commands: list[VerificationCommand] | None = None,
        human_actor: str | None = None,
    ) -> IntegrationProposal:
        proposal = self.get_proposal(proposal_id)
        self._settle(proposal)
        project, task, workspace = self._resolve_entities(
            project_id=proposal.project_id,
            task_id=proposal.task_id,
            workspace_id=proposal.workspace_id,
        )
        if proposal.status in {
            ProposalStatus.MERGED.value,
            ProposalStatus.CANCELLED.value,
        }:
            return proposal

        target, unfit = self._follow_target(project, task, workspace, proposal.target_branch)
        if target != proposal.target_branch:
            proposal.target_branch = target
            proposal.approved_diff_hash = None
        metadata = self._inspect(project, task, workspace, target, unfit)
        if (
            proposal.changed_files_json
            and not unfit
            and self.git_manager.brings_nothing_new(project, str(metadata["head_commit"]), target)
        ):
            return self._close_as_done_by_hand(
                proposal, project, task, workspace, target, str(metadata["head_commit"])
            )
        self._invalidate_approval_if_stale(proposal, metadata)
        if proposal.status == ProposalStatus.APPROVED.value:
            proposal.approved_diff_hash = None
            self._transition(proposal, ProposalStatus.READY_FOR_REVIEW)

        self._transition(proposal, ProposalStatus.VALIDATING)
        changed_files = list(metadata["changed_files"])  # type: ignore[arg-type]
        ownership_check = self.ownership_manager.validate_changed_files(
            workspace=workspace, changed_files=changed_files
        )
        overlapping = self.git_manager.detect_overlapping_changes(project, workspace, changed_files)
        merge_conflicts = self._conflicts(project, metadata, proposal.target_branch, unfit)
        dep_validation = self.git_manager.validate_dependency_branches(project, task)
        proposal.conflicts_json = {
            "merge_conflicts": merge_conflicts,
            "overlapping_changes": overlapping,
            "ownership_validation": ownership_check,
            "dependency_validation": dep_validation,
        }
        self._note_owner(proposal)
        self.db.commit()

        wt_path = Path(workspace.worktree_path)
        working_dir = wt_path if wt_path.is_dir() else Path(project.root_path)
        try:
            verification = self.verification_runner.run_for_proposal(
                proposal,
                working_dir=working_dir,
                commands=verification_commands,
                skip_execution=not run_verification,
                # With a person at the terminal, unapproved commands are shown for approval.
                interactive_tty=human_actor is not None,
                human_actor=human_actor,
            )
            if run_verification and verification.get("status") != "INVALID_CONFIG":
                verification = outcomes.check_outcome(
                    self.db,
                    self.verification_runner,
                    proposal,
                    working_dir,
                    verification,
                    human_actor=human_actor,
                )
            self._stop_if_given_up(proposal)
            proposal.verification_json = verification
            self._record_validation(proposal, ownership_check, merge_conflicts, run_verification)
            self._stop_if_given_up(proposal)
            self.db.commit()
        except BaseException:
            # Also Ctrl+C: the change is finished work, and must never get stuck in its checks.
            self.db.rollback()
            self._settle_checks(proposal)
            raise
        self.db.refresh(proposal)
        return proposal

    def _stop_if_given_up(self, proposal: IntegrationProposal) -> None:
        """Checks take time, and another window may have cancelled the task meanwhile."""
        with self.db.no_autoflush:
            stored = self.db.query(IntegrationProposal.status).filter_by(id=proposal.id).scalar()
        if stored == ProposalStatus.CANCELLED.value:
            raise ProposalError("This change was cancelled while its checks ran.")

    def _refuse_for_cancelled_task(self, task: Task) -> None:
        self.db.refresh(task)
        if task.status == TaskStatus.CANCELLED.value:
            raise ProposalError("The task of this change was cancelled, so it is not merged.")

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
        accept_unverified: bool = False,
    ) -> IntegrationProposal:
        """Approve the exact current diff.

        ``accept_unverified`` is the person's explicit choice to approve a change whose checks
        did not run; the choice is written to the approval history.
        """
        proposal = self.get_proposal(proposal_id)
        self._settle(proposal)
        project, task, workspace = self._resolve_entities(
            project_id=proposal.project_id,
            task_id=proposal.task_id,
            workspace_id=proposal.workspace_id,
        )
        self._refuse_for_cancelled_task(task)
        if proposal.status == ProposalStatus.READY_FOR_REVIEW.value:
            self._refuse_if_rewritten(proposal, actor)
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

        if not proposal.changed_files_json:
            raise ProposalError(f"Proposal {proposal.id} contains no changes to approve.")
        verified = (proposal.verification_json or {}).get("all_passed") is True
        if not verified and not accept_unverified:
            raise UnverifiedProposalError(
                f"No checks have passed for proposal {proposal.id}. Add verification commands "
                "and re-run them, or approve it explicitly as unverified."
            )

        is_protected = self.git_manager.is_protected_branch(project, proposal.target_branch)
        approval = self.approval_service.create(
            task_id=proposal.task_id,
            session_id=None,
            action_type=MERGE_APPROVAL_ACTION,
            action_description=(
                f"Approve integration proposal {proposal.id} "
                f"({proposal.source_branch} -> {proposal.target_branch}) "
                f"v{proposal.version} diff={proposal.diff_hash[:12]}"
            ),
            risk_classification="high" if is_protected else "medium",
            timeout_seconds=MERGE_APPROVAL_SECONDS,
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
            metadata={
                "approved_diff_hash": proposal.approved_diff_hash,
                "verified": verified,
            },
        )
        self.db.commit()
        self.db.refresh(proposal)
        return proposal

    def _close_as_done_by_hand(
        self,
        proposal: IntegrationProposal,
        project: Project,
        task: Task,
        workspace: Workspace,
        target: str,
        head: str,
    ) -> IntegrationProposal:
        """Finish a change that the person merged or copied to the target branch themselves."""
        from app.core.task_state import transition_task
        from app.services.companion_steps import complete_covered

        unsaved = self.git_manager.workspace_service.inspect_changes(workspace)["files"]
        if unsaved:
            self.db.rollback()
            raise ProposalError(
                f"This change is already in '{target}', but its workspace has edits that are "
                f"saved nowhere else: {', '.join(list(unsaved)[:5])}. Copy what you need from "  # type: ignore[call-overload]
                f"{workspace.worktree_path}, undo those edits there, then check again."
            )
        base = proposal.base_commit
        if not self._is_descendant(project, base, head):
            head = proposal.head_commit  # Moved to a rewritten branch. Compare the original.
        if not self.git_manager.contains_change(project, base, head, target):
            self.db.rollback()
            raise ProposalError(
                f"Git says this change was merged into '{target}', but its edits are not there "
                "as they were made. They may have been undone or changed since. Nothing was done. "
                "To bring them back, revert the commit that undid them. If you do not need them "
                f"any more, cancel the task: /cancel {task.id[:8]}"
            )
        reason = f"This change is already in '{target}', so nothing is left to merge."
        proposal.approved_diff_hash = None
        if proposal.status == ProposalStatus.APPROVED.value:
            self._transition(proposal, ProposalStatus.READY_FOR_REVIEW)
        self._transition(proposal, ProposalStatus.CANCELLED)
        proposal.error_message = reason
        self._record_history(
            proposal, action=FOUND_IN_TARGET, actor_type="system", actor_id=None, reason=reason
        )
        if task.status == TaskStatus.VERIFYING.value:
            transition_task(task.status, TaskStatus.COMPLETED)
            task.status = TaskStatus.COMPLETED.value
            task.completed_at = datetime.now(UTC)
        self.db.commit()
        complete_covered(self.db, task)
        try:
            self.ownership_manager.release_workspace(workspace.id, actor_id="agentos")
            self.git_manager.workspace_service.cleanup_after_merge(workspace, target)
        except (OSError, PermissionError, ValueError, subprocess.SubprocessError):
            self.db.rollback()  # Cleaning up later does the same.
        self.db.refresh(proposal)
        return proposal

    # -- interrupted work ------------------------------------------------------------------

    def _note_owner(self, proposal: IntegrationProposal) -> None:
        """Remember which AgentOS process works on ``proposal``, to recognise what it left."""
        self.db.add(
            TaskCheckpoint(
                task_id=proposal.task_id,
                checkpoint_type=PROPOSAL_WORK_CHECKPOINT,
                payload_json={"proposal_id": proposal.id, "owner": process_token()},
            )
        )

    def _works_elsewhere(self, proposal: IntegrationProposal) -> bool:
        rows = (
            self.db.query(TaskCheckpoint)
            .filter_by(task_id=proposal.task_id, checkpoint_type=PROPOSAL_WORK_CHECKPOINT)
            .order_by(TaskCheckpoint.created_at.desc())
        )
        for row in rows:
            payload = row.payload_json or {}
            if payload.get("proposal_id") == proposal.id:
                owner = payload.get("owner")
                return owner != process_token() and is_owner_alive(owner)
        return False

    def settle_interrupted(self, project_id: str) -> list[IntegrationProposal]:
        """Finish or put back what a crash or a closed window left in the middle."""
        unfinished = (ProposalStatus.VALIDATING.value, ProposalStatus.MERGE_IN_PROGRESS.value)
        rows = (
            self.db.query(IntegrationProposal)
            .filter(
                IntegrationProposal.project_id == project_id,
                IntegrationProposal.status.in_(unfinished),
            )
            .all()
        )
        # One that another window works on must not keep the others from being settled.
        return [row for row in rows if not self._works_elsewhere(row) and self._settle(row)]

    def note_undone_merges(self, project: Project) -> list[IntegrationProposal]:
        """Say so where a finished change was taken back with ``git revert`` later."""
        rows = (
            self.db.query(IntegrationProposal)
            .filter(
                IntegrationProposal.project_id == project.id,
                IntegrationProposal.status == ProposalStatus.MERGED.value,
                IntegrationProposal.merge_commit.is_not(None),
            )
            .all()
        )
        changed = []
        for target in sorted({row.target_branch for row in rows}):
            here = [row for row in rows if row.target_branch == target]
            undone = self.git_manager.undone_by(
                project, target, [str(row.merge_commit) for row in here]
            )
            for row in here:
                by = undone.get(str(row.merge_commit))
                note = f"Taken back in '{target}' by commit {by[:12]}" if by else None
                noted = (row.error_message or "").startswith("Taken back in ")
                if (note is None and not noted) or note == row.error_message:
                    continue
                row.error_message = note
                action = "merge_undone" if note else "merge_restored"
                self._record_history(row, action=action, actor_type="system", reason=note)
                task = self.db.get(Task, row.task_id)
                if by and task is not None:
                    change_undone(self.db, task, by)
                changed.append(row)
        self.db.commit()
        return changed

    def _settle(self, proposal: IntegrationProposal) -> bool:
        if proposal.status == ProposalStatus.VALIDATING.value:
            if self._works_elsewhere(proposal):
                raise ProposalError("Another AgentOS window is checking this change right now.")
            self._settle_checks(proposal)
            return True
        if proposal.status == ProposalStatus.MERGE_IN_PROGRESS.value:
            if self._works_elsewhere(proposal):
                raise ProposalError("Another AgentOS window is merging this change right now.")
            self._settle_merge(proposal, "agentos")
            return True
        return False

    def _settle_checks(self, proposal: IntegrationProposal) -> None:
        self.db.refresh(proposal)
        if proposal.status != ProposalStatus.VALIDATING.value:
            return
        reason = "The checks were interrupted before they were done"
        proposal.verification_json = {
            "status": "INTERRUPTED",
            "all_passed": False,
            "failed_checks": [],
            "reason_codes": ["INTERRUPTED"],
            "checks": [],
        }
        proposal.error_message = reason
        self._transition(proposal, ProposalStatus.CHECKS_FAILED)
        self._record_history(
            proposal, action="checks_interrupted", actor_type="system", reason=reason
        )
        self.db.commit()

    def _settle_merge(self, proposal: IntegrationProposal, actor: str) -> None:
        """Ask Git whether an interrupted merge took place, and write down the answer."""
        self.db.refresh(proposal)
        if proposal.status != ProposalStatus.MERGE_IN_PROGRESS.value:
            return
        project, task, workspace = self._resolve_entities(
            project_id=proposal.project_id,
            task_id=proposal.task_id,
            workspace_id=proposal.workspace_id,
        )
        merge_commit = self.git_manager.finish_interrupted_merge(project, proposal)
        if merge_commit is not None:
            self._record_merge(proposal, project, task, workspace, merge_commit, actor)
            return
        reason = "The merge was interrupted. Nothing was merged"
        if self.git_manager.open_merge(project) is not None:
            reason += (
                ". A merge is still open in your project and was left as it is. Finish it with "
                "`git commit`, or drop it with `git merge --abort`"
            )
        proposal.error_message = reason
        proposal.approved_diff_hash = None
        self._transition(proposal, ProposalStatus.MERGE_FAILED)
        self._transition(proposal, ProposalStatus.READY_FOR_REVIEW)
        self._record_history(
            proposal,
            action="merge_interrupted",
            actor_type="system",
            approval_id=proposal.approval_id,
            reason=reason,
        )
        self.db.commit()

    def _withdraw_for_conflict(
        self, proposal: IntegrationProposal, conflicts: dict[str, object], actor: str
    ) -> None:
        """The target moved after the approval. The change has to be corrected and approved anew."""
        files = ", ".join(map(str, conflicts["conflicting_files"])) or "unknown files"  # type: ignore[call-overload]
        reason = f"merge conflicts: {proposal.target_branch} changed in the same places ({files})"
        approval_id = proposal.approval_id
        proposal.conflicts_json = {**(proposal.conflicts_json or {}), "merge_conflicts": conflicts}
        proposal.error_message = reason
        proposal.approved_diff_hash = None
        proposal.approval_id = None
        self._transition(proposal, ProposalStatus.CHECKS_FAILED)
        self._record_history(
            proposal,
            action="approval_withdrawn",
            actor_type="system",
            actor_id=actor,
            approval_id=approval_id,
            reason=reason,
        )
        self.db.commit()
        self.db.refresh(proposal)
        raise GitIntegrationError(reason)

    def reject(
        self,
        proposal_id: str,
        *,
        actor: str = "cli",
        reason: str = "Rejected by reviewer",
    ) -> IntegrationProposal:
        proposal = self.get_proposal(proposal_id)
        self._settle(proposal)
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
            action_type=MERGE_APPROVAL_ACTION,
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
        if reason and reason != NO_REASON:
            issue_from_person(self.db, proposal, reason)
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
        if self._settle(proposal) and proposal.status == ProposalStatus.MERGED.value:
            return proposal
        if proposal.status not in {
            ProposalStatus.APPROVED.value,
            ProposalStatus.PREFLIGHT_FAILED.value,
        }:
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

        self._refuse_for_cancelled_task(task)
        self._refuse_if_rewritten(proposal, actor)
        # Invalidate approval immediately if branch/diff drifted since approval
        live = self.git_manager.inspect_branch(
            project, task, workspace, target_branch=proposal.target_branch
        )
        if proposal.changed_files_json and self.git_manager.brings_nothing_new(
            project, str(live["head_commit"]), proposal.target_branch
        ):
            raise ProposalError(
                f"This change is already in '{proposal.target_branch}'. Check it again to finish "
                f"the task: /verify {proposal.id[:8]}"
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

        try:
            self.approval_service.verify_for_merge(proposal)
        except MergeApprovalError as exc:
            proposal.approved_diff_hash = None
            proposal.error_message = str(exc)
            # Back to review, where the proposal can be approved again.
            if proposal.status == ProposalStatus.PREFLIGHT_FAILED.value:
                self._transition(proposal, ProposalStatus.APPROVED)
            self._transition(proposal, ProposalStatus.READY_FOR_REVIEW)
            self._record_history(
                proposal,
                action="invalidated",
                actor_id=actor,
                approval_id=None,
                reason=str(exc),
            )
            self.db.commit()
            raise ProposalError(str(exc)) from exc

        if (
            self.git_manager.is_protected_branch(project, proposal.target_branch)
            and not allow_protected
        ):
            raise MainBranchProtectionError(
                f"Target branch '{proposal.target_branch}' is protected. "
                "Apply again with --allow-protected to confirm."
            )

        # Everything here is fixable by the user, so the proposal stays retryable.
        problem = self.git_manager.preflight_problem(project, proposal.target_branch)
        if problem is None:
            problem = self.git_manager.files_in_the_way(project, proposal.head_commit)
        uncommitted = live["worktree_status"]
        if problem is None and not uncommitted["clean"]:  # type: ignore[index]
            problem = "The task worktree has changes that are not part of the approved commit."
        if problem is not None:
            msg = f"PREFLIGHT_FAILED: {problem}"
            proposal.error_message = msg
            if proposal.status != ProposalStatus.PREFLIGHT_FAILED.value:
                self._transition(proposal, ProposalStatus.PREFLIGHT_FAILED)
            self._record_history(
                proposal,
                action="preflight_failed",
                actor_type="user",
                actor_id=actor,
                approval_id=proposal.approval_id,
                reason=msg,
            )
            self.db.commit()
            self.db.refresh(proposal)
            raise GitIntegrationError(msg)

        conflicts = self.git_manager.detect_merge_conflicts(
            project, proposal.head_commit, proposal.target_branch
        )
        if conflicts["has_conflicts"]:
            self._withdraw_for_conflict(proposal, conflicts, actor)

        self._transition(proposal, ProposalStatus.MERGE_IN_PROGRESS)
        self._note_owner(proposal)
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

        except BaseException:
            self.db.rollback()
            self._settle_merge(proposal, actor)
            raise

        return self._record_merge(
            proposal, project, task, workspace, str(merge_result["merge_commit"]), actor
        )

    def _record_merge(
        self,
        proposal: IntegrationProposal,
        project: Project,
        task: Task,
        workspace: Workspace,
        merge_commit: str,
        actor: str,
    ) -> IntegrationProposal:
        """Write down a merge that Git has done, and tidy up after it."""
        proposal.merge_commit = merge_commit
        proposal.merged_at = datetime.now(UTC)
        proposal.error_message = None
        self._transition(proposal, ProposalStatus.MERGED)
        from app.core.task_state import transition_task
        from app.database.models import TaskStatus

        if task.status == TaskStatus.VERIFYING.value:
            transition_task(task.status, TaskStatus.COMPLETED)
            task.status = TaskStatus.COMPLETED.value
            task.completed_at = datetime.now(UTC)
            self.db.add(task)
        self._record_history(
            proposal,
            action="applied",
            actor_type="user",
            actor_id=actor,
            approval_id=proposal.approval_id,
            reason=f"Merged into {proposal.target_branch}",
            metadata={"merge_commit": proposal.merge_commit},
        )
        change_merged(self.db, task, merge_commit)
        self.db.commit()
        results = (proposal.verification_json or {}).get("results")
        results = results if isinstance(results, dict) else {}
        left: list[str] = []
        try:
            own = outcomes.earlier_results(self.db, project)
            given = outcomes.deliver(project, task, results, left, own)
        except Exception as exc:  # The merge is done and saved, whatever happens to the results.
            self.db.rollback()
            log_event("results_not_delivered", level="ERROR", fields={"error": str(exc)[:300]})
            given, left = [], sorted(results)
        if given or left:
            facts = {**(proposal.verification_json or {}), "delivered": given}
            if left:
                kept = outcomes.results_folder(project.id, task.id)
                facts["not_delivered"] = [str(kept / name) for name in left]
            proposal.verification_json = facts
            self.db.commit()
        from app.services.companion_steps import complete_covered

        complete_covered(self.db, task)
        # The merge is done and recorded. Tidying up afterwards must not turn it into a failure.
        try:
            self.ownership_manager.release_workspace(workspace.id, actor_id=actor)
            self.git_manager.workspace_service.cleanup_after_merge(
                workspace, proposal.target_branch
            )
        except (OSError, PermissionError, ValueError, subprocess.SubprocessError) as exc:
            self.db.rollback()
            proposal.error_message = (
                f"Merged, but the task worktree could not be removed ({exc}). "
                "Run `agentos workspaces gc` later."
            )
            self.db.commit()
        self.db.refresh(proposal)
        return proposal
