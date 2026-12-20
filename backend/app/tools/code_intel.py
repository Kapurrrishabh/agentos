"""Shared LadybugDB-backed code intelligence tools with incremental indexing."""

from __future__ import annotations

import subprocess
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.models import Project
from app.memory.graph_store import ProjectGraphStore
from app.memory.indexer import ProjectIndexer
from app.memory.markdown_store import MarkdownMemoryStore
from app.tools.registry import ToolRegistry
from app.tools.schemas import (
    DataSensitivity,
    ToolCostClass,
    ToolPermissionClass,
    ToolProvenance,
    ToolSpec,
)

_IGNORED_PARTS = frozenset(
    {".venv", "venv", ".git", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache", "dist"}
)
_SECRET_FILENAMES = frozenset({".env", ".env.local", "id_rsa", "credentials.json"})


def _is_safe_project_file(path: Path, root: Path) -> bool:
    try:
        rel = path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    if any(part in _IGNORED_PARTS for part in rel.parts):
        return False
    name = path.name.lower()
    if name in _SECRET_FILENAMES or name.endswith((".pem", ".key", ".db", ".lbdb")):
        return False
    return True


class CodeIntelligenceService:
    """Reuses LadybugDB `ProjectGraphStore`, `ProjectIndexer`, and `MarkdownMemoryStore`."""

    def __init__(
        self,
        project_root: str | Path,
        *,
        project_id: str = "default",
        db: Session | None = None,
        graph_store: ProjectGraphStore | None = None,
        memory_store: MarkdownMemoryStore | None = None,
    ) -> None:
        self.project_root = Path(project_root).resolve()
        self.project_id = project_id
        self.db = db
        self.graph = graph_store or ProjectGraphStore(self.project_root)
        self.memory = memory_store or MarkdownMemoryStore(self.project_root)
        self.indexer = ProjectIndexer(db, self.graph) if db is not None else None

    def refresh_incremental(self, *, project: Project | None = None) -> dict[str, object]:
        if self.indexer is None or self.db is None:
            return {"status": "skipped", "reason": "no_db_session"}
        target = project or self.db.get(Project, self.project_id)
        if target is None:
            return {"status": "skipped", "reason": "project_not_found"}
        result = self.indexer.index_project(target)
        return dict(result) if isinstance(result, dict) else {"status": "indexed"}

    def inspect_project_structure(self, *, max_entries: int = 80) -> dict[str, object]:
        files: list[str] = []
        for path in sorted(self.project_root.rglob("*")):
            if not path.is_file() or not _is_safe_project_file(path, self.project_root):
                continue
            files.append(str(path.relative_to(self.project_root)))
            if len(files) >= max_entries:
                break
        return {"files": files, "stats": self.graph.stats()}

    def search_symbols(self, query: str) -> list[dict[str, object]]:
        return list(self.graph.query_by_text(self.project_id, query))

    def lookup_symbol(self, name: str) -> list[dict[str, object]]:
        hits = self.graph.query_by_text(self.project_id, name)
        exact = [h for h in hits if str(h.get("name", "")).lower() == name.lower()]
        return exact or hits

    def module_imports(self, module_or_path: str) -> list[dict[str, object]]:
        return list(self.graph.query_importers(self.project_id, module_or_path))

    def dependency_graph(self, entity_id: str) -> list[dict[str, object]]:
        return list(self.graph.query_dependents(self.project_id, entity_id))

    def call_graph(self, entity_id: str) -> list[dict[str, object]]:
        return list(self.graph.query_neighborhood(self.project_id, entity_id))

    def discover_related_tests(self, module_or_path: str) -> list[dict[str, object]]:
        return list(self.graph.query_tests_for_module(self.project_id, module_or_path))

    def get_api_contracts(self, name: str | None = None) -> list[dict[str, object]]:
        hits = self.graph.query_by_text(self.project_id, name or "API")
        return [
            h
            for h in hits
            if str(h.get("node_type", "")) in {"APIEndpoint", "Class", "Function", "Module"}
        ][:20]

    def get_architecture_context(self) -> dict[str, object]:
        arch_text = ""
        try:
            content, _ = self.memory.read_with_hash("architecture.md")
            arch_text = content[:2000]
        except Exception:
            arch_text = ""
        return {"stats": self.graph.stats(), "architecture_memory": arch_text}

    def analyze_changed_files(self) -> dict[str, object]:
        proc = subprocess.run(
            ["git", "diff", "--name-only"],
            cwd=str(self.project_root),
            capture_output=True,
            text=True,
            check=False,
        )
        changed = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        safe_changed = [
            f for f in changed if _is_safe_project_file(self.project_root / f, self.project_root)
        ]
        related_tasks = (
            list(self.graph.query_tasks_for_files(self.project_id, safe_changed))
            if safe_changed
            else []
        )
        return {"changed_files": safe_changed, "related_tasks": related_tasks}

    def get_historical_decisions(self) -> list[str]:
        try:
            return list(self.memory.list_history())
        except Exception:
            return []


class _EmptyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _QueryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str


class _TargetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str


class _StructureIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_entries: int = Field(default=80, ge=1, le=300)


class _OptionalNameIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None


class _DictOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: dict[str, object]


class _ListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[dict[str, object]]


def register_code_intel_tools(registry: ToolRegistry, service: CodeIntelligenceService) -> None:
    """Register LadybugDB code intelligence tools as READ_ONLY + FREE_LOCAL."""
    prov = ToolProvenance(source="ladybug_graph", owner="agentos_memory")

    def _spec(tid: str, name: str, desc: str, inp: type[BaseModel], out: type[BaseModel]):
        return ToolSpec(
            id=tid,
            name=name,
            description=desc,
            input_schema=inp,
            output_schema=out,
            permission_class=ToolPermissionClass.READ_ONLY,
            data_sensitivity=DataSensitivity.INTERNAL,
            cost_class=ToolCostClass.FREE_LOCAL,
            cache_ttl_seconds=60,
            category="code_intel",
            provenance=prov,
        )

    registry.register(
        _spec(
            "code_intel.structure",
            "inspect_project_structure",
            "Inspect safe project file layout and LadybugDB graph stats.",
            _StructureIn,
            _DictOut,
        ),
        lambda args, _ctx: _DictOut(
            data=service.inspect_project_structure(max_entries=args.max_entries)
        ),
    )
    registry.register(
        _spec(
            "code_intel.search_symbols",
            "search_symbols",
            "Search indexed classes, functions, modules, and symbols via LadybugDB.",
            _QueryIn,
            _ListOut,
        ),
        lambda args, _ctx: _ListOut(items=service.search_symbols(args.query)),
    )
    registry.register(
        _spec(
            "code_intel.lookup_symbol",
            "lookup_symbol",
            "Look up a symbol definition by exact or fuzzy name.",
            _TargetIn,
            _ListOut,
        ),
        lambda args, _ctx: _ListOut(items=service.lookup_symbol(args.target)),
    )
    registry.register(
        _spec(
            "code_intel.module_imports",
            "module_imports",
            "Query importers of a module or file in LadybugDB.",
            _TargetIn,
            _ListOut,
        ),
        lambda args, _ctx: _ListOut(items=service.module_imports(args.target)),
    )
    registry.register(
        _spec(
            "code_intel.dependency_graph",
            "dependency_graph",
            "Query downstream dependents of an entity in LadybugDB.",
            _TargetIn,
            _ListOut,
        ),
        lambda args, _ctx: _ListOut(items=service.dependency_graph(args.target)),
    )
    registry.register(
        _spec(
            "code_intel.call_graph",
            "call_graph",
            "Query 1-hop neighborhood/call relationships in LadybugDB.",
            _TargetIn,
            _ListOut,
        ),
        lambda args, _ctx: _ListOut(items=service.call_graph(args.target)),
    )
    registry.register(
        _spec(
            "code_intel.related_tests",
            "discover_related_tests",
            "Find test files linked to a module in LadybugDB.",
            _TargetIn,
            _ListOut,
        ),
        lambda args, _ctx: _ListOut(items=service.discover_related_tests(args.target)),
    )
    registry.register(
        _spec(
            "code_intel.api_contracts",
            "get_api_contracts",
            "Retrieve indexed API/class/function contracts.",
            _OptionalNameIn,
            _ListOut,
        ),
        lambda args, _ctx: _ListOut(items=service.get_api_contracts(args.name)),
    )
    registry.register(
        _spec(
            "code_intel.architecture",
            "get_architecture_context",
            "Return graph stats and architecture Markdown memory.",
            _EmptyIn,
            _DictOut,
        ),
        lambda _args, _ctx: _DictOut(data=service.get_architecture_context()),
    )
    registry.register(
        _spec(
            "code_intel.changed_files",
            "analyze_changed_files",
            "Analyze Git-modified files and linked graph tasks.",
            _EmptyIn,
            _DictOut,
        ),
        lambda _args, _ctx: _DictOut(data=service.analyze_changed_files()),
    )
    registry.register(
        _spec(
            "code_intel.decisions",
            "get_historical_decisions",
            "List durable project memory decision history.",
            _EmptyIn,
            _DictOut,
        ),
        lambda _args, _ctx: _DictOut(data={"history": service.get_historical_decisions()}),
    )
