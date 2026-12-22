"""Checks behind ``agentos doctor``. Reading only: nothing is created, changed or repaired."""

from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import stat
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.core.resources import async_free_memory_mb
from app.credentials.security import verify_secure_keyring_backend
from app.database.schema import SCHEMA_REVISION, current_revision
from app.inference.config import InferenceConfig
from app.inference.providers.ollama.adapter import OllamaInferenceProvider
from app.paths import DatabaseConfigError, resolve_app_paths, resolve_database_url
from app.providers.discovery import discover_providers
from app.security.policy_service import PolicyService
from app.services.coding_run_service import WRITE_CAPABLE_AGENTS

Status = Literal["ok", "warning", "problem"]
MINIMUM_PYTHON = (3, 12)
MAX_PATHS_CHECKED = 2000


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    status: Status
    detail: str
    fix: str | None = None


def is_synced_to_icloud(path: Path, home: Path | None = None) -> bool:
    """macOS can move files under Desktop and Documents to iCloud, which breaks a venv."""
    base = (home or Path.home()).resolve()
    resolved = path.resolve()
    cloud = base / "Library" / "Mobile Documents"
    if resolved.is_relative_to(cloud):
        return True
    return any(
        resolved.is_relative_to(base / folder)
        and (cloud / "com~apple~CloudDocs" / folder).exists()
        for folder in ("Desktop", "Documents")
    )


def _python() -> Iterator[Check]:
    version = ".".join(map(str, sys.version_info[:3]))
    if sys.version_info >= MINIMUM_PYTHON:
        yield Check(name="Python", status="ok", detail=version)
    else:
        yield Check(
            name="Python",
            status="problem",
            detail=f"{version} is too old",
            fix="Install Python 3.13 and reinstall AgentOS with it.",
        )
    prefix = Path(sys.prefix)
    if is_synced_to_icloud(prefix):
        yield Check(
            name="Installation",
            status="warning",
            detail=f"{prefix} is synced by iCloud, which can remove or rename its files",
            fix="Install AgentOS outside Desktop and Documents, for example in ~/.agentos-venv.",
        )
    else:
        yield Check(name="Installation", status="ok", detail=str(prefix))


def _app_data() -> Iterator[Check]:
    root = resolve_app_paths().root_dir
    if not root.is_dir():
        yield Check(
            name="App data",
            status="problem",
            detail=f"{root} does not exist yet",
            fix="Run: agentos setup",
        )
        return
    exposed: list[Path] = []
    checked = 0
    for folder, names, files in os.walk(root):
        if "worktrees" in names:
            names.remove("worktrees")  # Copies of the user's own files, inside a private folder.
        for path in [Path(folder), *(Path(folder) / name for name in files)]:
            checked += 1
            try:
                if not path.is_symlink() and stat.S_IMODE(path.stat().st_mode) & 0o077:
                    exposed.append(path)
            except OSError:
                continue
        if checked > MAX_PATHS_CHECKED:
            break
    if exposed:
        yield Check(
            name="App data",
            status="problem" if stat.S_IMODE(root.stat().st_mode) & 0o077 else "warning",
            detail=f"{len(exposed)} item(s) can be read by other users, for example {exposed[0]}",
            fix=f"Run: chmod -R go-rwx '{root}'",
        )
    else:
        yield Check(name="App data", status="ok", detail=f"{root} (private)")


def _database(cli_database: str | None) -> Iterator[Check]:
    try:
        _url, path = resolve_database_url(cli_database=cli_database)
    except DatabaseConfigError as exc:
        yield Check(name="Database", status="problem", detail=str(exc))
        return
    if path is None:
        yield Check(name="Database", status="warning", detail="in memory; nothing is kept")
        return
    if not path.is_file() or path.stat().st_size == 0:
        yield Check(
            name="Database",
            status="problem",
            detail=f"{path} is not set up yet",
            fix="Run: agentos setup",
        )
        return
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            result = connection.execute("PRAGMA integrity_check").fetchone()
        finally:
            connection.close()
        integrity = str(result[0]) if result else "no answer"
        revision = current_revision(path)
    except sqlite3.DatabaseError as exc:
        integrity, revision = f"unreadable ({type(exc).__name__})", None
    if integrity != "ok":
        yield Check(
            name="Database",
            status="problem",
            detail=f"{path} is damaged: {integrity[:200]}",
            fix="Restore a backup: agentos db restore <file> --confirm",
        )
    elif revision != SCHEMA_REVISION:
        yield Check(
            name="Database",
            status="problem",
            detail=f"{path} has schema {revision or 'none'}; this version needs {SCHEMA_REVISION}",
            fix="Run: agentos db upgrade (it makes a backup first)",
        )
    else:
        yield Check(name="Database", status="ok", detail=f"{path} (schema {revision}, intact)")


def _keychain_policy_git() -> Iterator[Check]:
    backend = verify_secure_keyring_backend()
    yield Check(
        name="Keychain",
        status="ok" if backend.is_secure and backend.available else "warning",
        detail=backend.reason,
        fix=None if backend.is_secure else "Without it, API keys cannot be saved.",
    )
    policy, warning = PolicyService().load_with_status()
    yield Check(
        name="Policy",
        status="problem" if warning else "ok",
        detail=f"permission {policy.permission_mode}, routing {policy.routing_mode}, paid APIs off"
        + (f" ({warning}; safe defaults in use)" if warning else ""),
        fix="Check it with: agentos policy show" if warning else None,
    )
    git = shutil.which("git")
    yield Check(
        name="Git",
        status="ok" if git else "problem",
        detail=git or "not installed",
        fix=None if git else "Run: xcode-select --install",
    )


async def _memory(needed: int) -> Check:
    available = await async_free_memory_mb()
    if available is None:
        return Check(name="Memory", status="warning", detail="could not be measured")
    if available < needed:
        return Check(
            name="Memory",
            status="warning",
            detail=f"{available:.0f} MB available; loading a local model needs {needed} MB",
            fix="Close other apps before using local models.",
        )
    return Check(name="Memory", status="ok", detail=f"{available:.0f} MB available")


async def _coding_agents() -> list[Check]:
    checks: list[Check] = []
    found = await discover_providers()
    for item in found:
        if item.executable_path is None:
            checks.append(
                Check(name=item.display_name, status="warning", detail="not installed (optional)")
            )
            continue
        signed_in = {
            "AUTHENTICATED": "signed in",
            "UNAUTHENTICATED": "signed out",
            "UNKNOWN": "sign-in not checked",
        }.get(item.authentication, item.authentication)
        checks.append(
            Check(
                name=item.display_name,
                status="warning" if item.authentication == "UNAUTHENTICATED" else "ok",
                detail=f"{item.version or 'version unknown'}, {signed_in}",
            )
        )
    if not any(
        item.executable_path and item.provider_type in WRITE_CAPABLE_AGENTS for item in found
    ):
        checks.append(
            Check(
                name="Coding agents",
                status="problem",
                detail="none installed that can change files",
                fix="Install Google Antigravity (agy) or GitHub Copilot CLI and sign in. Or let a "
                "free API model do it: agentos models allow gemini --senior",
            )
        )
    return checks


async def _ollama(config: InferenceConfig) -> Check:
    provider = OllamaInferenceProvider(config=config.ollama)
    try:
        health = await provider.health_check()
        if health.status != "HEALTHY":
            return Check(
                name="Ollama",
                status="warning",
                detail=f"not reachable at {provider.base_url}",
                fix="Start the Ollama app to use local models.",
            )
        models = await provider.discover_models()
    except Exception as exc:
        return Check(name="Ollama", status="warning", detail=f"{type(exc).__name__}: {exc}")
    finally:
        await provider.close()
    small = [m.model_id for m in models if (m.size_bytes or 0) <= config.ollama.max_model_bytes]
    if not small:
        return Check(
            name="Ollama",
            status="warning",
            detail=f"{len(models)} model(s), none small enough for this Mac",
            fix="Run: ollama pull gemma3:1b",
        )
    return Check(name="Ollama", status="ok", detail=f"usable models: {', '.join(small)}")


async def run_checks(*, cli_database: str | None = None) -> list[Check]:
    config = InferenceConfig()
    checks = [*_python(), *_app_data(), *_database(cli_database), *_keychain_policy_git()]
    memory, agents, ollama = await asyncio.gather(
        _memory(config.ollama.min_available_memory_mb), _coding_agents(), _ollama(config)
    )
    return [*checks, memory, *agents, ollama]
