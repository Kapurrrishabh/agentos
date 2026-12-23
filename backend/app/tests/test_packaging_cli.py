"""Regression tests for reproducible CLI packaging, dependencies, and Antigravity MCP config."""

from __future__ import annotations

import ast
import subprocess
import sys
import tomllib
from pathlib import Path

from app.mcp.provider_configs import generate_mcp_config

BACKEND_DIR = Path(__file__).resolve().parents[2]
OPTIONAL_SDK_IMPORTS = frozenset({"google", "groq", "openai_codex", "prompt_toolkit"})


# Packages that are imported under another name.
DISTRIBUTIONS = {"markdown_it": "markdown-it-py"}


def _normalize_dist_name(name: str) -> str:
    name = DISTRIBUTIONS.get(name, name)
    return name.lower().replace("-", "_").replace(".", "_")


def test_pyproject_declares_entrypoint_and_runtime_dependencies() -> None:
    pyproject = tomllib.loads((BACKEND_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["scripts"]["agentos"] == "agentos_console:main"
    assert pyproject["tool"]["setuptools"]["py-modules"] == ["agentos_console"]
    assert "app.tests*" in pyproject["tool"]["setuptools"]["packages"]["find"]["exclude"]

    declared_raw = pyproject["project"]["dependencies"]
    declared = {
        _normalize_dist_name(
            dep.split(">=")[0].split("<")[0].split("==")[0].split("[")[0].strip()
        )
        for dep in declared_raw
    }

    stdlib = set(sys.stdlib_module_names)
    imported_roots: set[str] = set()
    for py_file in (BACKEND_DIR / "app").rglob("*.py"):
        if "tests" in py_file.parts:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root not in stdlib and root != "app":
                        imported_roots.add(root)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                root = node.module.split(".")[0]
                if root not in stdlib and root != "app":
                    imported_roots.add(root)

    missing = sorted(
        root
        for root in imported_roots
        if root not in OPTIONAL_SDK_IMPORTS and _normalize_dist_name(root) not in declared
    )
    assert missing == [], f"Runtime imports missing from [project].dependencies: {missing}"


def test_agentos_console_and_module_help_from_unrelated_cwd(tmp_path: Path) -> None:
    agentos_bin = Path(sys.executable).parent / "agentos"
    res_mod = subprocess.run(
        [sys.executable, "-m", "app", "--help"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res_mod.returncode == 0, res_mod.stderr
    assert "AgentOS CLI" in res_mod.stdout

    if agentos_bin.exists():
        res_bin = subprocess.run(
            [str(agentos_bin), "--help"],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert res_bin.returncode == 0, res_bin.stderr
        assert "AgentOS CLI" in res_bin.stdout


def test_antigravity_mcp_config_uses_supported_schema(tmp_path: Path) -> None:
    snippet = generate_mcp_config("antigravity", backend_cwd=str(tmp_path))
    assert snippet["transport"] == "stdio"
    assert snippet["config_path"] == "~/.gemini/config/mcp_config.json"
    server = snippet["config"]["mcpServers"]["agentos"]  # type: ignore[index]
    assert set(server.keys()) == {"command", "args", "env"}
    assert "cwd" not in server
    from app.paths import resolve_app_paths

    expected_url = f"sqlite:///{resolve_app_paths().database_path}"
    assert server["env"]["AGENTOS_DATABASE_URL"] == expected_url
    assert str(tmp_path.resolve() / "agentos.db") not in server["env"]["AGENTOS_DATABASE_URL"]
