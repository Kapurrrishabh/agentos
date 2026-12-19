"""Verification gate runner capturing real command evidence in SQLite."""

from __future__ import annotations

import json
import shlex
import subprocess
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database.models import IntegrationCheck, IntegrationProposal

CheckType = Literal[
    "format",
    "lint",
    "typecheck",
    "unit_tests",
    "integration_tests",
    "build",
    "security",
    "custom",
]

MAX_OUTPUT_BYTES = 65536


def _truncate(text: str, limit: int = MAX_OUTPUT_BYTES) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated {len(text) - limit} chars]"


class VerificationCommand(BaseModel):
    check_type: CheckType
    command: str
    timeout_seconds: int = Field(default=120, ge=1, le=600)


class VerificationRunner:
    def __init__(self, db: Session, *, default_timeout_seconds: int = 120) -> None:
        self.db = db
        self.default_timeout_seconds = max(1, default_timeout_seconds)

    def discover_commands(self, project_root: str | Path) -> list[VerificationCommand]:
        """Discover validation commands from project config, never fabricating results."""
        root = Path(project_root).resolve()

        # 1. Explicit `.agentos.json` configuration
        agentos_json = root / ".agentos.json"
        if agentos_json.is_file():
            try:
                data = json.loads(agentos_json.read_text(encoding="utf-8"))
                raw_checks = data.get("verification", {})
                if isinstance(raw_checks, dict):
                    return [
                        VerificationCommand(check_type=key, command=str(val))
                        for key, val in raw_checks.items()
                        if val
                    ]
            except (OSError, ValueError, TypeError):
                pass

        # 2. `pyproject.toml` -> `[tool.agentos.verification]`
        pyproject = root / "pyproject.toml"
        if pyproject.is_file():
            try:
                data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
                raw_checks = data.get("tool", {}).get("agentos", {}).get("verification", {})
                if isinstance(raw_checks, dict) and raw_checks:
                    return [
                        VerificationCommand(check_type=key, command=str(val))
                        for key, val in raw_checks.items()
                        if val
                    ]
            except (OSError, ValueError, TypeError):
                pass

        # 3. Safe minimal defaults only when test files clearly exist
        commands: list[VerificationCommand] = []
        if (root / "tests").is_dir() or list(root.glob("test_*.py")):
            commands.append(
                VerificationCommand(
                    check_type="unit_tests",
                    command="pytest -q",
                    timeout_seconds=self.default_timeout_seconds,
                )
            )
        return commands

    def _run_command(
        self,
        proposal_id: str,
        spec: VerificationCommand,
        working_dir: Path,
    ) -> IntegrationCheck:
        executed_at = datetime.now(UTC)
        started = time.monotonic()
        argv = shlex.split(spec.command)
        try:
            proc = subprocess.run(
                argv,
                cwd=working_dir,
                check=False,
                capture_output=True,
                text=True,
                timeout=spec.timeout_seconds,
            )
            duration = round(time.monotonic() - started, 4)
            status = "passed" if proc.returncode == 0 else "failed"
            check = IntegrationCheck(
                proposal_id=proposal_id,
                check_type=spec.check_type,
                command=spec.command,
                working_dir=str(working_dir),
                exit_code=proc.returncode,
                status=status,
                duration_seconds=duration,
                stdout=_truncate(proc.stdout or ""),
                stderr=_truncate(proc.stderr or ""),
                executed_at=executed_at,
            )
        except subprocess.TimeoutExpired as exc:
            duration = round(time.monotonic() - started, 4)
            stdout = (
                exc.stdout.decode("utf-8", "replace")
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or "")
            )
            stderr = (
                exc.stderr.decode("utf-8", "replace")
                if isinstance(exc.stderr, bytes)
                else (exc.stderr or "")
            )
            check = IntegrationCheck(
                proposal_id=proposal_id,
                check_type=spec.check_type,
                command=spec.command,
                working_dir=str(working_dir),
                exit_code=None,
                status="error",
                duration_seconds=duration,
                stdout=_truncate(stdout),
                stderr=_truncate(stderr or f"Timed out after {spec.timeout_seconds}s"),
                executed_at=executed_at,
            )
        except OSError as exc:
            duration = round(time.monotonic() - started, 4)
            check = IntegrationCheck(
                proposal_id=proposal_id,
                check_type=spec.check_type,
                command=spec.command,
                working_dir=str(working_dir),
                exit_code=None,
                status="error",
                duration_seconds=duration,
                stdout="",
                stderr=_truncate(str(exc)),
                executed_at=executed_at,
            )
        self.db.add(check)
        self.db.flush()
        return check

    def run_for_proposal(
        self,
        proposal: IntegrationProposal,
        *,
        working_dir: str | Path,
        commands: list[VerificationCommand] | None = None,
        skip_execution: bool = False,
    ) -> dict[str, object]:
        """Run verification commands (or record not_run) and persist IntegrationCheck rows."""
        cwd = Path(working_dir).resolve()
        if skip_execution:
            summary: dict[str, object] = {
                "lint": "not_run",
                "typecheck": "not_run",
                "tests": "not_run",
                "security": "not_run",
                "all_passed": True,
                "failed_checks": [],
                "checks": [],
            }
            return summary

        specs = commands if commands is not None else self.discover_commands(cwd)
        executed: list[IntegrationCheck] = []
        for spec in specs:
            executed.append(self._run_command(proposal.id, spec, cwd))

        status_by_type: dict[str, str] = {
            "lint": "not_run",
            "typecheck": "not_run",
            "tests": "not_run",
            "security": "not_run",
        }
        failed_checks: list[str] = []
        for row in executed:
            if row.check_type in ("unit_tests", "integration_tests"):
                prev = status_by_type["tests"]
                if prev in ("not_run", "passed"):
                    status_by_type["tests"] = row.status
            else:
                status_by_type[row.check_type] = row.status
            if row.status in ("failed", "error"):
                failed_checks.append(row.check_type)

        self.db.commit()
        return {
            **status_by_type,
            "all_passed": not failed_checks,
            "failed_checks": failed_checks,
            "checks": [
                {
                    "id": row.id,
                    "check_type": row.check_type,
                    "command": row.command,
                    "exit_code": row.exit_code,
                    "status": row.status,
                    "duration_seconds": row.duration_seconds,
                }
                for row in executed
            ],
        }
