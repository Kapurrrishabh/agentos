"""Shared foundational security primitives for AgentOS (Stage 0.1R)."""

from app.security.env_policy import (
    BASE_ALLOWED_KEYS,
    PROTECTED_EXECUTION_KEYS,
    DisallowedEnvVariableError,
    EnvProfile,
    InvalidEnvValueError,
    ProtectedEnvVariableError,
    SubprocessEnvSanitizer,
    UnknownEnvProfileError,
)
from app.security.file_policy import (
    DEFAULT_ARTIFACT_PATTERNS,
    DEFAULT_SENSITIVE_PATTERNS,
    FileAccessDecision,
    FileOperation,
    FilePolicyConfig,
    InvalidGlobPatternError,
    SafeFilePolicy,
    detect_filesystem_case_sensitivity,
    match_segment_glob,
    validate_glob_pattern,
)
from app.security.redaction import (
    REDACTED_MARKER,
    RedactionKeyCollisionError,
    SecretRedactor,
)

__all__ = [
    "BASE_ALLOWED_KEYS",
    "DEFAULT_ARTIFACT_PATTERNS",
    "DEFAULT_SENSITIVE_PATTERNS",
    "DisallowedEnvVariableError",
    "EnvProfile",
    "FileAccessDecision",
    "FileOperation",
    "FilePolicyConfig",
    "InvalidEnvValueError",
    "InvalidGlobPatternError",
    "PROTECTED_EXECUTION_KEYS",
    "ProtectedEnvVariableError",
    "REDACTED_MARKER",
    "RedactionKeyCollisionError",
    "SafeFilePolicy",
    "SecretRedactor",
    "SubprocessEnvSanitizer",
    "UnknownEnvProfileError",
    "detect_filesystem_case_sensitivity",
    "match_segment_glob",
    "validate_glob_pattern",
]
