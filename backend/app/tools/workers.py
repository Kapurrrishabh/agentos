"""The tools that AgentOS uses for its workers, and that a worker may ask for.

There is one broker per project. It reaches only that project, reads through the file rules, and
holds nothing that changes a file, runs a command, or lets a model choose an address on the
internet. All three ways to use a tool end in the same place, so policy, limits, time-outs and
the audit log are the same for each:

- AgentOS looks something up itself, for any model (deterministic retrieval).
- A model asks for a look-up in its reply, and AgentOS checks and runs it (mediated).
- A model that was verified to support it makes a native tool call.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.core.resources import AdaptiveResourceManager
from app.database.models import Project
from app.inference.schemas.request import ToolDefinition
from app.memory.projector import open_graph
from app.tools.broker import ToolAuditService, ToolBroker, ToolExecutionService
from app.tools.dev_tools import SharedDevToolService, register_reading_tools
from app.tools.registry import ToolRegistry
from app.tools.schemas import (
    CallerKind,
    DataSensitivity,
    ToolCallContext,
    ToolCostClass,
    ToolInvocationResult,
    ToolPermissionClass,
    ToolProvenance,
    ToolSpec,
)

# What a model may ask for, with the words it is told about each.
WORKER_TOOLS = {
    "search_code": 'find text in the project: {"query": "..."}',
    "read_file": 'read one file: {"path": "..."}',
    "list_directory": 'list a folder: {"path": "..."}',
    "find_symbol": 'where a class or function is defined: {"name": "..."}',
    "related_files": 'who imports and who tests a file: {"path": "..."}',
}
MAX_LOOK_UPS = 3
MAX_RESULT_CHARS = 3000
# Names that can only come from code: snake_case, camelCase, CONSTANTS, calls, and quoted names.
_IDENTIFIER = re.compile(
    r"`([^`\n]{2,60})`|\b([a-z]+_[a-z0-9_]+|[a-z]+[A-Z]\w+|[A-Z][a-z]+[A-Z]\w+|[A-Z]{2,}_[A-Z_]+)\b"
    r"|\b(\w{3,})\(\)"
)


class _Name(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str


class _Rows(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[dict[str, str]]


def _register_graph_tools(registry: ToolRegistry, project: Project) -> None:
    """Look-ups in the knowledge graph. It is opened for each one, so that nobody is locked out."""

    def find(args: _Name, _context: ToolCallContext) -> _Rows:
        with open_graph(project) as graph:
            if graph is None:
                raise RuntimeError("The knowledge graph is not available now.")
            wanted = args.name.rsplit(".", 1)[-1].lower()
            rows = graph.query_by_text(project.id, wanted, limit=50)
        return _Rows(items=[r for r in rows if r["node_type"] in {"Class", "Function"}][:20])

    def related(args: _File, _context: ToolCallContext) -> _Rows:
        with open_graph(project) as graph:
            if graph is None:
                raise RuntimeError("The knowledge graph is not available now.")
            users = graph.query_importers(project.id, args.path)
            tests = graph.query_tests_for_module(project.id, args.path)
        rows = [{"path": row["path"], "how": "imports it"} for row in users]
        rows += [{"path": row["path"], "how": "tests it"} for row in tests]
        return _Rows(items=rows[:40])

    for name, schema, handler in (("find_symbol", _Name, find), ("related_files", _File, related)):
        registry.register(
            ToolSpec(
                id=f"graph.{name}",
                name=name,
                description=WORKER_TOOLS[name],
                input_schema=schema,
                output_schema=_Rows,
                permission_class=ToolPermissionClass.READ_ONLY,
                data_sensitivity=DataSensitivity.INTERNAL,
                cost_class=ToolCostClass.FREE_LOCAL,
                timeout_seconds=15.0,
                category="code_intel",
                provenance=ToolProvenance(source="knowledge_graph", owner="agentos_memory"),
            ),
            handler,  # type: ignore[arg-type]
        )


def project_broker(
    db: Session,
    project: Project,
    resources: AdaptiveResourceManager | None = None,
    root: Path | None = None,
    stays: Callable[[str], bool] | None = None,
) -> ToolBroker:
    """The one place that decides which tools exist for the workers of ``project``."""
    registry = ToolRegistry()
    register_reading_tools(registry, SharedDevToolService(root or project.root_path, stays=stays))
    _register_graph_tools(registry, project)
    return ToolBroker(
        registry,
        executor=ToolExecutionService(
            registry,
            audit_service=ToolAuditService(db),
            project_id=project.id,
            resources=resources or AdaptiveResourceManager(),
        ),
    )


def worker_context(project: Project, task_id: str, worker: str) -> ToolCallContext:
    return ToolCallContext(
        caller_kind=CallerKind.INFERENCE_WORKER,
        caller_id=worker,
        project_id=project.id,
        task_id=task_id,
    )


# Some models, such as gpt-oss, know tools of their own from training and call them although
# nobody offered them. What they want is clear, so they get the look-up that does the same.
_ALSO_CALLED = {
    "search": "search_code",
    "grep": "search_code",
    "find": "search_code",
    "open": "read_file",
    "open_file": "read_file",
    "view": "read_file",
    "cat": "read_file",
    "print_tree": "list_directory",
    "list_files": "list_directory",
    "ls": "list_directory",
}
_ARGUMENT = {
    "search_code": ("query", "pattern"),
    "read_file": ("path", "file", "file_path"),
    "list_directory": ("path", "directory"),
    "find_symbol": ("name", "symbol"),
    "related_files": ("path", "file"),
}


def as_look_up(name: str, arguments: dict[str, object]) -> dict[str, object] | None:
    """The look-up that a call of an unknown tool stands for. The broker checks it as usual."""
    plain = name.rsplit(".", 1)[-1].lower()
    tool = _ALSO_CALLED.get(plain, plain)
    keys = _ARGUMENT.get(tool)
    if keys is None:
        return None
    value = next((arguments[key] for key in keys if isinstance(arguments.get(key), str)), None)
    if tool == "list_directory":
        value = value or "."
    return {"tool_name": tool, "arguments": {keys[0]: value}} if value else None


def tool_definitions() -> list[ToolDefinition]:
    """The same tools for models with native tool calls."""
    schemas: dict[str, dict[str, Any]] = {}
    for name in WORKER_TOOLS:
        key = {"search_code": "query", "find_symbol": "name"}.get(name, "path")
        schemas[name] = {
            "type": "object",
            "properties": {key: {"type": "string"}},
            "required": [key],
        }
    return [
        ToolDefinition(
            name=name, description=text.split(":", 1)[0], parameters_schema=schemas[name]
        )
        for name, text in WORKER_TOOLS.items()
    ]


def shown(result: ToolInvocationResult) -> str:
    """The result as a worker sees it: bounded, and marked as data."""
    if result.status != "ok":
        return f"{result.tool_name} was not possible: {result.error}"
    text = result.normalized_text
    cut = text[:MAX_RESULT_CHARS]
    return cut + ("\n[shortened]" if len(text) > len(cut) else "")


def evidence(result: ToolInvocationResult) -> dict[str, str]:
    """What a look-up found, as a pseudo file to compare an answer with.

    Only what comes from the project. The words that the worker asked with, and errors that
    repeat them, would let it confirm names that it made up.
    """
    if result.status != "ok":
        return {"path": "", "excerpt": "", "tool": result.tool_name}
    data = (result.output or {}).get("data", result.output) or {}
    if "hits" in data:
        rows = [f"{hit['path']}:{hit['line']}: {hit['text']}" for hit in data["hits"]]
    elif "items" in data:
        rows = [" ".join(str(value) for value in item.values()) for item in data["items"]]
    elif "entries" in data:
        rows = [str(name) for name in data["entries"]]
    else:
        rows = [str(data.get("content") or "")]
    text = "\n".join(rows)[:MAX_RESULT_CHARS]
    path = str(data["path"]) if "content" in data else ""  # A file that exists and was read.
    return {"path": path, "excerpt": text, "tool": result.tool_name}


async def look_up_names(
    broker: ToolBroker, context: ToolCallContext, question: str, *, limit: int = 3
) -> list[dict[str, str]]:
    """Look up what the question names, before any model is asked. Needs no ability of the model.

    Returns pseudo files, so that an answer can be compared with them like with real ones.
    """
    names = [next(part for part in found if part) for found in _IDENTIFIER.findall(question)]
    found: list[dict[str, str]] = []
    for name in list(dict.fromkeys(names))[:limit]:
        result = await broker.execute_deterministic_retrieval(
            "search_code", {"query": name.strip("()"), "max_hits": 12}, context
        )
        hits = (result.output or {}).get("data", {}).get("hits") if result.status == "ok" else None
        lines = [f"{hit['path']}:{hit['line']}: {hit['text'].strip()}" for hit in hits or []]
        if lines:
            found.append({"path": f"search for {name}", "excerpt": "\n".join(lines)})
    return found
