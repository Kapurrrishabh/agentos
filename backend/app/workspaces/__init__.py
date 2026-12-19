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

__all__ = [
    "FileOwnershipManager",
    "GitBaselineError",
    "GitIntegrationError",
    "GitIntegrationManager",
    "IntegrationProposalService",
    "InvalidOwnershipPathError",
    "InvalidProposalTransitionError",
    "LockConflictError",
    "LockRecoveryError",
    "MainBranchProtectionError",
    "OwnershipConflictError",
    "OwnershipScope",
    "ProposalError",
    "StaleProposalError",
    "VerificationCommand",
    "VerificationRunner",
    "WorkspaceLockError",
    "WorkspaceLockManager",
    "compute_diff_hash",
    "normalize_project_path",
    "paths_overlap",
    "transition_proposal",
]
