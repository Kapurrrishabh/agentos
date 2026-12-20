"""Secure credential management and universal provider onboarding for AgentOS."""

from app.credentials.manager import CredentialManager, CredentialMetadata
from app.credentials.onboarding import (
    ProviderOnboardingService,
    ProviderStatusReport,
    SetupDiscoveryReport,
)
from app.credentials.registry import (
    ConnectionState,
    CredentialFieldSpec,
    ProviderCategory,
    ProviderConnectionRegistry,
    ProviderDescriptor,
    ResearchCredentialVerifier,
    ResearchVerificationResult,
)
from app.credentials.security import (
    CredentialValidationError,
    KeychainBackendStatus,
    SecretRedactor,
    SecureBackendError,
    assert_no_secret_in_payload,
    verify_secure_keyring_backend,
)

__all__ = [
    "ConnectionState",
    "CredentialFieldSpec",
    "CredentialManager",
    "CredentialMetadata",
    "CredentialValidationError",
    "KeychainBackendStatus",
    "ProviderCategory",
    "ProviderConnectionRegistry",
    "ProviderDescriptor",
    "ProviderOnboardingService",
    "ProviderStatusReport",
    "ResearchCredentialVerifier",
    "ResearchVerificationResult",
    "SecretRedactor",
    "SecureBackendError",
    "SetupDiscoveryReport",
    "assert_no_secret_in_payload",
    "verify_secure_keyring_backend",
]
