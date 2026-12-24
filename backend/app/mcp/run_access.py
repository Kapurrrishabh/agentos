"""Give a coding agent short-lived access to AgentOS tools, such as delegation, for one run."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

from app.credentials.security import SecureBackendError
from app.database.models import Project, Task
from app.mcp.auth import (
    SCOPE_DELEGATION_WRITE,
    SCOPE_MEMORY_READ,
    SCOPE_MODEL_READ,
    SCOPE_PROJECT_READ,
    SCOPE_PROJECT_SEARCH,
    SCOPE_TASK_READ,
    SCOPE_WORKTREE_PATCH,
    MCPAuthError,
    MCPAuthManager,
)
from app.observability.logger import log_event
from app.paths import resolve_app_paths

RUN_SERVER = "agentos_workers"
# Enough to look things up and hand work to free models. Nothing that approves or merges.
RUN_SCOPES = frozenset(
    {
        SCOPE_DELEGATION_WRITE,
        SCOPE_MEMORY_READ,
        SCOPE_MODEL_READ,
        SCOPE_PROJECT_READ,
        SCOPE_PROJECT_SEARCH,
        SCOPE_TASK_READ,
    }
)


_RUN_CLIENT = re.compile(r"run-.+?-([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})")


def task_of_run(client_id: str) -> str | None:
    """The task a run's token was issued for, or ``None`` for a client that a person set up."""
    found = _RUN_CLIENT.fullmatch(client_id)
    return found.group(1) if found else None


def package_parent() -> str:
    """The folder that contains this ``app`` package.

    The server starts inside the user's repository, which may have its own ``app`` package.
    ``python -P`` keeps the current folder out of the import path, and this puts AgentOS on it.
    """
    return str(Path(__file__).resolve().parents[2])


class RunMCPAccess:
    """A project-scoped token in the Keychain that is revoked when the run ends."""

    def __init__(self, manager: MCPAuthManager, reference: str, database: str) -> None:
        self._manager = manager
        self._reference = reference
        # Antigravity may know another server called "agentos" from the settings of the person,
        # and would call that one, which refuses it.
        self.server_name = f"{RUN_SERVER}_{uuid4().hex[:8]}"
        environment = {
            "AGENTOS_MCP_CREDENTIAL_REF": reference,
            "AGENTOS_DATABASE_URL": database,
            "AGENTOS_HOME": str(resolve_app_paths().root_dir),
            "PYTHONPATH": package_parent(),
        }
        self.servers: list[dict[str, Any]] = [
            {
                "name": self.server_name,
                "command": sys.executable,
                "args": ["-P", "-m", "app", "mcp", "serve"],
                "env": [{"name": key, "value": value} for key, value in environment.items()],
            }
        ]

    @classmethod
    def open(
        cls,
        db: Session,
        project: Project,
        task: Task,
        worker_id: str,
        seconds: float,
        *,
        may_change_files: bool = False,
    ) -> RunMCPAccess | None:
        """Return access for this run, or ``None`` when no secure Keychain is available.

        A run works without it; the agent then does everything itself.
        """
        database = getattr(db.get_bind(), "url", None)
        if database is None or not database.database or not os.path.isabs(database.database):
            return None
        manager = MCPAuthManager(db)
        try:
            context = manager.issue_capability(
                client_id=f"run-{worker_id}-{task.id}",
                project_id=project.id,
                scopes=RUN_SCOPES | ({SCOPE_WORKTREE_PATCH} if may_change_files else set()),
                ttl_seconds=int(seconds) + 60,
            )
        except (MCPAuthError, SecureBackendError) as exc:
            db.rollback()
            log_event(
                "run_mcp_unavailable",
                level="WARNING",
                component="mcp",
                fields={"reason": getattr(exc, "reason_code", type(exc).__name__)},
            )
            return None
        return cls(manager, context.credential_ref, f"sqlite:///{database.database}")

    def close(self) -> None:
        try:
            self._manager.revoke_capability(self._reference)
        except MCPAuthError as exc:
            log_event(
                "run_mcp_revoke_failed",
                level="ERROR",
                component="mcp",
                fields={"reason": exc.reason_code},
            )
