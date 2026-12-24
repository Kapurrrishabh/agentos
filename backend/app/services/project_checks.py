"""What agents and free models have to know about the checks before they write anything."""

from __future__ import annotations

import json
import shlex
from pathlib import Path

from sqlalchemy.orm import Session

from app.security.redaction import SecretRedactor
from app.workspaces.verification import VerificationRunner


def _shown(command: str) -> str:
    """One command as data: on one line, without secrets, and not longer than it has to be."""
    line = " ".join(SecretRedactor().redact_text(command).split())
    return json.dumps(line if len(line) <= 200 else f"{line[:200]}...", ensure_ascii=False)


def about_checks(db: Session, root: str | Path) -> str:
    """The checks of a project and how they run, or nothing if it has none.

    Without this, tests are written that only work where the project is installed. They fail, and
    the correction costs a senior more than the program itself.
    """
    try:
        found = VerificationRunner(db).discover_commands(root)
        commands = [_shown(item.command or shlex.join(item.argv or [])) for item in found]
    except (OSError, ValueError, RuntimeError):
        return ""
    if not commands:
        return ""
    return (
        f"The checks of this project: {'; '.join(commands)}. AgentOS runs them in a copy of the "
        "repository where nothing is installed, also not this project. So tests that start the "
        "program as a process have to give it the path to the source code themselves."
    )
