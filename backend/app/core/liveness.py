"""Tell whether the AgentOS process that started some work is still running."""

from __future__ import annotations

import os
import subprocess


def process_token(pid: int | None = None) -> str | None:
    """Return ``"<pid>@<start time>"`` for a live process, or ``None`` if it is gone.

    The start time is included because macOS reuses process IDs.
    """
    target = os.getpid() if pid is None else pid
    if target <= 0:
        return None
    try:
        proc = subprocess.run(
            ["/bin/ps", "-o", "lstart=", "-p", str(target)],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
            env={"LC_ALL": "C", "TZ": "UTC"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    started = " ".join(proc.stdout.split())
    return f"{target}@{started}" if proc.returncode == 0 and started else None


def is_owner_alive(token: object) -> bool:
    """Return True only if the exact process that wrote ``token`` still runs."""
    if not isinstance(token, str) or "@" not in token:
        return False
    pid_text = token.split("@", 1)[0]
    return pid_text.isdigit() and process_token(int(pid_text)) == token
