"""Workspace ownership, locking, verification, and Git integration management."""

from app.workspaces.integration import (
    GitBaselineError,
    GitIntegrationError,
    GitIntegrationManager,
    MainBranchProtectionError,
    compute_diff_hash,
)
from app.workspaces.locks import (
    LockConflictError,
    LockRecoveryError,
    WorkspaceLockError,
    WorkspaceLockManager,
)
from app.workspaces.ownership import (
    FileOwnershipManager,
    InvalidOwnershipPathError,
    OwnershipConflictError,
    OwnershipScope,
    normalize_project_path,
    paths_overlap,
)
from app.workspaces.proposals import (
    IntegrationProposalService,
    InvalidProposalTransitionError,
    ProposalError,
    StaleProposalError,
    transition_proposal,
)
from app.workspaces.verification import VerificationCommand, VerificationRunner
from app.workspaces.verification_approval import (
    NATIVE_PRIVILEGE_WARNING,
    REASON_HUMAN_CONFIRMATION_ALREADY_CONSUMED,
    REASON_INTERACTIVE_TERMINAL_REQUIRED,
    REASON_INVALID_HUMAN_CONFIRMATION,
    HumanApprovalConfirmation,
    VerificationApprovalError,
    VerificationApprovalService,
    VerificationCommandBinding,
    display_native_privilege_warning,
    prompt_verification_approval,
)

__all__ = [
    "FileOwnershipManager",
    "GitBaselineError",
    "GitIntegrationError",
    "GitIntegrationManager",
    "HumanApprovalConfirmation",
    "IntegrationProposalService",
    "InvalidOwnershipPathError",
    "InvalidProposalTransitionError",
    "LockConflictError",
    "LockRecoveryError",
    "MainBranchProtectionError",
    "NATIVE_PRIVILEGE_WARNING",
    "OwnershipConflictError",
    "OwnershipScope",
    "ProposalError",
    "REASON_HUMAN_CONFIRMATION_ALREADY_CONSUMED",
    "REASON_INTERACTIVE_TERMINAL_REQUIRED",
    "REASON_INVALID_HUMAN_CONFIRMATION",
    "StaleProposalError",
    "VerificationApprovalError",
    "VerificationApprovalService",
    "VerificationCommand",
    "VerificationCommandBinding",
    "VerificationRunner",
    "WorkspaceLockError",
    "WorkspaceLockManager",
    "compute_diff_hash",
    "display_native_privilege_warning",
    "normalize_project_path",
    "paths_overlap",
    "prompt_verification_approval",
    "transition_proposal",
]
