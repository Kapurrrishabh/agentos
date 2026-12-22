"""Atomic persistence service for durable AgentOS ``PolicyConfig``."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from app.paths import AppPaths, resolve_app_paths
from app.security.policy_config import (
    POLICY_SCHEMA_VERSION,
    PolicyConfig,
    PolicyConfigError,
    default_policy,
    is_authority_widening,
)
from app.security.redaction import SecretRedactor

POLICY_FILENAME = "policy.json"


class PolicySaveResult(BaseModel):
    """Structured outcome returned by ``PolicyService.save()``."""

    model_config = ConfigDict(extra="forbid")

    policy_path: str
    backup_path: str | None = None
    backup_sha256: str | None = None
    policy: PolicyConfig
    authority_widened: bool


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class PolicyService:
    """Loads, validates, backs up, and atomically persists ``policy.json`` under ``AppPaths``."""

    def __init__(self, app_paths: AppPaths | None = None) -> None:
        self.app_paths = app_paths or resolve_app_paths()
        self.policy_path = self.app_paths.config_dir / POLICY_FILENAME
        self._redactor = SecretRedactor()

    def _parse_file(self, path: Path) -> PolicyConfig:
        try:
            raw_text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise PolicyConfigError(
                f"Unable to read policy config: {type(exc).__name__}",
                reason_code="POLICY_CONFIG_INVALID",
            ) from exc

        if self._redactor.contains_secret(raw_text):
            raise PolicyConfigError(
                "Policy configuration rejected: contains secret-like material.",
                reason_code="POLICY_CONFIG_INVALID",
            )
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise PolicyConfigError(
                f"Malformed JSON in policy config: {exc.msg}",
                reason_code="POLICY_CONFIG_INVALID",
            ) from None

        if not isinstance(data, dict):
            raise PolicyConfigError(
                "Policy configuration root must be a JSON object.",
                reason_code="POLICY_CONFIG_INVALID",
            )
        if "schema_version" in data and data["schema_version"] != POLICY_SCHEMA_VERSION:
            raise PolicyConfigError(
                f"Unsupported policy schema_version {data['schema_version']!r}; "
                f"expected {POLICY_SCHEMA_VERSION}.",
                reason_code="POLICY_CONFIG_VERSION_UNSUPPORTED",
            )
        try:
            return PolicyConfig.model_validate(data)
        except PolicyConfigError:
            raise
        except ValidationError as exc:
            raise PolicyConfigError(
                f"Invalid policy configuration: {self._redactor.redact_text(str(exc))}",
                reason_code="POLICY_CONFIG_INVALID",
            ) from None

    def load_with_status(self) -> tuple[PolicyConfig, str | None]:
        """Return ``(effective_policy, warning_reason_code_or_none)`` failing closed to defaults."""
        if not self.policy_path.exists():
            return default_policy(), None
        if self.policy_path.is_symlink() or not self.policy_path.is_file():
            return default_policy(), "POLICY_CONFIG_INVALID"
        try:
            return self._parse_file(self.policy_path), None
        except PolicyConfigError as exc:
            return default_policy(), exc.reason_code

    def load(self, *, strict: bool = False) -> PolicyConfig:
        """Load effective policy; returns secure defaults on missing/invalid unless ``strict``."""
        if not self.policy_path.exists():
            return default_policy()
        if strict:
            if self.policy_path.is_symlink() or not self.policy_path.is_file():
                raise PolicyConfigError(
                    "Policy config path must be a regular non-symlink file.",
                    reason_code="POLICY_CONFIG_INVALID",
                )
            return self._parse_file(self.policy_path)
        cfg, _warn = self.load_with_status()
        return cfg

    def save(
        self,
        new_policy: PolicyConfig,
        *,
        confirmed: bool = False,
    ) -> PolicySaveResult:
        """Validate, back up existing config, and atomically write ``policy.json``."""
        validated = PolicyConfig.model_validate(new_policy.model_dump())
        current = self.load(strict=False)
        widened = is_authority_widening(current, validated)
        if widened and not confirmed:
            raise PolicyConfigError(
                "Policy change widens authority and requires explicit human confirmation.",
                reason_code="POLICY_CHANGE_REQUIRES_CONFIRMATION",
            )

        self.app_paths.ensure_directories(mode=0o700)
        if self.policy_path.is_symlink():
            raise PolicyConfigError(
                "Refusing to write policy config through a symlink.",
                reason_code="POLICY_WRITE_FAILED",
            )

        backup_path: Path | None = None
        backup_sha: str | None = None
        if self.policy_path.exists():
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            backup_path = self.app_paths.backups_dir / f"policy.backup.{stamp}.json"
            suffix = 1
            while backup_path.exists():
                backup_path = self.app_paths.backups_dir / f"policy.backup.{stamp}.{suffix}.json"
                suffix += 1
            try:
                shutil.copy2(self.policy_path, backup_path)
                backup_sha = _sha256_file(backup_path)
                try:
                    os.chmod(backup_path, 0o600)
                except OSError:
                    pass
            except Exception as exc:
                if backup_path.exists():
                    try:
                        backup_path.unlink()
                    except OSError:
                        pass
                raise PolicyConfigError(
                    f"Failed to back up existing policy config: {type(exc).__name__}",
                    reason_code="POLICY_WRITE_FAILED",
                ) from exc

        payload = validated.model_dump_json(indent=2) + "\n"
        tmp_path: str | None = None
        try:
            fd, tmp_path = tempfile.mkstemp(dir=self.policy_path.parent, prefix=".policy_tmp_")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            # Re-validate written temp file before atomic swap.
            self._parse_file(Path(tmp_path))
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, self.policy_path)
            tmp_path = None
        except PolicyConfigError:
            raise
        except Exception as exc:
            raise PolicyConfigError(
                f"Failed to atomically write policy config: "
                f"{self._redactor.redact_text(type(exc).__name__)}",
                reason_code="POLICY_WRITE_FAILED",
            ) from exc
        finally:
            if tmp_path is not None and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        return PolicySaveResult(
            policy_path=str(self.policy_path),
            backup_path=str(backup_path) if backup_path is not None else None,
            backup_sha256=backup_sha,
            policy=validated,
            authority_widened=widened,
        )
