import os
import shutil
from pathlib import Path


def find_provider_executable(name: str) -> str | None:
    """Find a coding agent's program.

    ``AGENTOS_PROVIDER_PATH`` replaces the search with your own list of folders.
    """
    override = os.environ.get("AGENTOS_PROVIDER_PATH")
    if override is not None:
        return shutil.which(name, path=override) if override else None
    candidates = (
        f"/opt/homebrew/bin/{name}",
        f"/usr/local/bin/{name}",
        f"$HOME/.local/bin/{name}",
    )
    for candidate in candidates:
        candidate = candidate.replace("$HOME", str(Path.home()))
        if Path(candidate).is_file():
            return candidate
    resolved = shutil.which(name)
    if resolved:
        resolved_path = Path(resolved)
        if "globalStorage/github.copilot-chat" not in str(resolved_path):
            return str(resolved_path)
    return None
