"""Run short provider CLI commands with a clean environment and no leaked children."""

from __future__ import annotations

import asyncio
import os
import signal

from app.security.env_policy import EnvProfile, SubprocessEnvSanitizer


async def run_provider_command(
    executable: str,
    *args: str,
    profile: EnvProfile,
    timeout: float = 15.0,
) -> tuple[int, str] | None:
    """Return ``(exit code, combined output)``, or ``None`` if it could not run in time.

    The child gets only its own provider's allowlisted variables. On timeout or cancellation
    its whole process group is killed and reaped.
    """
    try:
        process = await asyncio.create_subprocess_exec(
            executable,
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=SubprocessEnvSanitizer().sanitize(profile),
            start_new_session=True,
        )
    except OSError:
        return None
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except TimeoutError:
        return None
    finally:
        if process.returncode is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
    return process.returncode or 0, output.decode("utf-8", errors="replace")
