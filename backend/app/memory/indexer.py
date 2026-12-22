"""Incremental local Python AST & SQLite-projection indexer for LadybugDB."""

from __future__ import annotations

import ast
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.database.models import (
    Agent,
    Artifact,
    GraphSyncState,
    Project,
    Provider,
    Task,
    TaskDependency,
    Workspace,
)
from app.memory.graph_store import ProjectGraphStore
from app.security.git import run_git

IGNORED_PARTS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        ".agentos",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
    }
)
MAX_INDEX_FILE_BYTES = 512 * 1024


def _is_ignored(rel: Path) -> bool:
    if any(part in IGNORED_PARTS for part in rel.parts):
        return True
    name = rel.name.lower()
    if (
        name.startswith(".env")
        or "secret" in name
        or name.endswith(".pem")
        or name.endswith(".key")
    ):
        return True
    return False


def _project_files(root: Path) -> list[Path]:
    """List the files to index: what Git tracks or would track, else everything not ignored."""
    listed = run_git(
        root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", check=False
    )
    if listed.returncode == 0:
        candidates = [root / name for name in listed.stdout.split("\0") if name]
    else:
        candidates = list(root.rglob("*"))
    files: list[Path] = []
    for path in sorted(set(candidates)):
        if _is_ignored(path.relative_to(root)) or path.is_symlink() or not path.is_file():
            continue
        if path.stat().st_size <= MAX_INDEX_FILE_BYTES:
            files.append(path)
    return files


def source_state(root: Path) -> str:
    """Changes whenever a file that would be indexed changes, appears or goes. Reads no file."""
    known = hashlib.sha256()
    for path in _project_files(root):
        try:
            facts = path.stat()
        except OSError:
            continue
        name = path.relative_to(root).as_posix()
        known.update(f"{name}\0{facts.st_size}\0{facts.st_mtime_ns}\n".encode(errors="replace"))
    return known.hexdigest()


def _module_map(relative_paths: list[str]) -> dict[str, str]:
    """Map dotted module names to files, also by any shorter ending that is unambiguous.

    ``backend/app/utils.py`` is found as ``backend.app.utils`` and ``app.utils``. If two files
    are called ``utils.py``, plain ``utils`` matches neither instead of whichever came last.
    """
    endings: dict[str, set[str]] = {}
    full: dict[str, str] = {}
    for relative in relative_paths:
        parts = relative.removesuffix(".py").split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if not parts:
            continue
        full[".".join(parts)] = relative
        for start in range(1, len(parts)):
            endings.setdefault(".".join(parts[start:]), set()).add(relative)
    unique = {name: next(iter(found)) for name, found in endings.items() if len(found) == 1}
    return {**unique, **full}


def task_node(task: Task) -> dict[str, Any]:
    """The graph node of a task. The objective of a plan is the requirement of its steps."""
    objective = task.role_required == "objective"
    return {
        "node_id": f"task:{task.id}",
        "project_id": task.project_id,
        "node_type": "Requirement" if objective else "Task",
        "name": (task.description if objective else task.name)[:200],
        "metadata": {"status": task.status, "role": task.role_required, "fact_kind": "observed"},
    }


def step_of(task: Task) -> dict[str, str]:
    return {
        "src_id": f"task:{task.id}",
        "dst_id": f"task:{task.parent_task_id}",
        "rel_type": "IMPLEMENTS",
        "evidence": "step of this objective",
        "source": "sqlite",
    }


class ProjectIndexer:
    """Indexes repository files (Python AST) and SQLite task/agent entities into LadybugDB."""

    def __init__(self, db: Session, graph_store: ProjectGraphStore) -> None:
        self.db = db
        self.graph = graph_store
        self._nodes: list[dict[str, str]] = []
        self._edges: list[dict[str, str]] = []

    def _node(
        self,
        node_id: str,
        project_id: str,
        node_type: str,
        name: str,
        path: str = "",
        content_hash: str = "",
        metadata: dict[str, object] | None = None,
    ) -> None:
        self._nodes.append(
            {
                "id": node_id,
                "project_id": project_id,
                "node_type": node_type,
                "name": name,
                "path": path,
                "content_hash": content_hash,
                "metadata_json": json.dumps(metadata or {}, sort_keys=True),
            }
        )

    def _edge(
        self, src: str, dst: str, rel_type: str, evidence: str = "", source: str = "indexer"
    ) -> None:
        self._edges.append(
            {"src": src, "dst": dst, "rel_type": rel_type, "evidence": evidence, "source": source}
        )

    def index_project(self, project: Project, *, full_rebuild: bool = False) -> dict[str, object]:
        root = Path(project.root_path).resolve()
        if full_rebuild:
            self.graph.rebuild_reset()
        self._nodes, self._edges = [], []
        pid = project.id
        project_node = f"project:{pid}"
        self._node(project_node, pid, "Project", project.name)

        contents: dict[str, bytes] = {}
        for path in _project_files(root):
            try:
                contents[path.relative_to(root).as_posix()] = path.read_bytes()
            except OSError:
                continue
        digests = {rel: hashlib.sha256(body).hexdigest() for rel, body in contents.items()}
        folders = {
            parent.as_posix()
            for rel in contents
            for parent in Path(rel).parents
            if parent.as_posix() != "."
        }
        known = self.graph.file_hashes(pid)
        changed = [rel for rel, digest in digests.items() if known.get(rel) != digest]
        gone = (set(known) - set(digests)) | (self.graph.directories(pid) - folders)
        self.graph.remove_paths(pid, gone)
        self.graph.remove_file_contents(pid, [rel for rel in changed if rel in known])

        def container(rel: str) -> str:
            parent = Path(rel).parent.as_posix()
            return project_node if parent == "." else f"dir:{pid}:{parent}"

        for folder in sorted(folders):
            self._node(f"dir:{pid}:{folder}", pid, "Directory", Path(folder).name, folder)
            self._edge(container(folder), f"dir:{pid}:{folder}", "CONTAINS", folder)
        modules = _module_map([rel for rel in contents if rel.endswith(".py")])
        for rel in changed:
            path = Path(rel)
            is_test = (
                path.name.startswith("test_")
                or path.name.endswith("_test.py")
                or "tests" in path.parts
            )
            file_node = f"file:{pid}:{rel}"
            self._node(
                file_node,
                pid,
                "Test" if is_test else "File",
                path.name,
                rel,
                digests[rel],
                {"suffix": path.suffix},
            )
            self._edge(container(rel), file_node, "CONTAINS", rel)
            if path.suffix == ".py":
                self._index_python(pid, rel, contents[rel], file_node, is_test, modules)
        self.graph.write_batch(self._nodes, self._edges)
        indexed_files = len(changed)
        skipped_unchanged = len(contents) - len(changed)
        aggregate_hash = hashlib.sha256(
            "".join(f"{rel}:{digests[rel]}\n" for rel in sorted(digests)).encode()
        )

        self._project_sqlite_entities(project)
        stats = self.graph.stats()
        source_hash = aggregate_hash.hexdigest()

        sync = (
            self.db.query(GraphSyncState)
            .filter(GraphSyncState.project_id == project.id)
            .one_or_none()
        )
        now = datetime.now(UTC)
        if sync is None:
            sync = GraphSyncState(
                project_id=project.id,
                indexed_revision=1,
                source_hash=source_hash,
                node_count=stats["nodes"],
                edge_count=stats["edges"],
                last_successful_index=now,
                pending_sync_state="synced",
                updated_at=now,
            )
            self.db.add(sync)
        else:
            sync.indexed_revision += 1
            sync.source_hash = source_hash
            sync.node_count = stats["nodes"]
            sync.edge_count = stats["edges"]
            sync.last_successful_index = now
            sync.pending_sync_state = "synced"
            sync.last_error = None
            sync.updated_at = now
            self.db.add(sync)
        self.db.commit()

        return {
            "project_id": project.id,
            "indexed_files": indexed_files,
            "skipped_unchanged": skipped_unchanged,
            "nodes": stats["nodes"],
            "edges": stats["edges"],
            "revision": sync.indexed_revision,
            "source_hash": source_hash,
        }

    def _index_python(
        self,
        pid: str,
        rel: str,
        body: bytes,
        file_node: str,
        is_test: bool,
        modules: dict[str, str],
    ) -> None:
        try:
            tree = ast.parse(body)
        except (SyntaxError, ValueError):
            return
        package = Path(rel).parent.as_posix().replace("/", ".").strip(".")

        def link(module: str, line: int, text: str) -> None:
            target = modules.get(module)
            if target and target != rel:
                kind = "TESTS" if is_test else "IMPORTS"
                evidence = f"{text} (L{line})"
                self._edge(file_node, f"file:{pid}:{target}", kind, evidence, "python_ast")

        def visit(node: ast.AST, scope: str) -> None:
            for child in ast.iter_child_nodes(node):
                inner = scope
                if isinstance(child, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                    # Two classes can both have __init__, so the ID uses the qualified name.
                    inner = f"{scope}.{child.name}" if scope else child.name
                    is_class = isinstance(child, ast.ClassDef)
                    node_id = f"{'class' if is_class else 'func'}:{pid}:{rel}:{inner}"
                    self._node(
                        node_id,
                        pid,
                        "Class" if is_class else "Function",
                        child.name,
                        rel,
                        metadata={"line": child.lineno, "qualified_name": inner},
                    )
                    self._edge(file_node, node_id, "DEFINES", f"line {child.lineno}", "python_ast")
                elif isinstance(child, ast.Import):
                    for alias in child.names:
                        link(alias.name, child.lineno, f"import {alias.name}")
                elif isinstance(child, ast.ImportFrom):
                    module = child.module or ""
                    if child.level:
                        base = package.split(".")[: len(package.split(".")) - child.level + 1]
                        module = ".".join([*(p for p in base if p), *([module] if module else [])])
                    link(module, child.lineno, f"from {module} import ...")
                    for alias in child.names:
                        # "from package import module" depends on the module's own file.
                        name = f"{module}.{alias.name}"
                        if name in modules:
                            link(name, child.lineno, f"from {module} import {alias.name}")
                visit(child, inner)

        visit(tree, "")

    def _project_sqlite_entities(self, project: Project) -> None:
        for provider in self.db.query(Provider).all():
            self.graph.upsert_node(
                node_id=f"provider:{provider.id}",
                project_id=project.id,
                node_type="Provider",
                name=provider.provider_type,
                metadata={"health": provider.health_status},
            )
        for agent in self.db.query(Agent).all():
            self.graph.upsert_node(
                node_id=f"agent:{agent.id}",
                project_id=project.id,
                node_type="Agent",
                name=agent.logical_role,
            )
        tasks = (
            self.db.query(Task)
            .filter(Task.project_id == project.id)
            .order_by(Task.parent_task_id.is_not(None), Task.created_at)
            .all()
        )
        for task in tasks:
            tid = f"task:{task.id}"
            self.graph.upsert_node(**task_node(task))
            if task.parent_task_id:
                self.graph.upsert_edge(**step_of(task))
            if task.assigned_agent_id:
                self.graph.upsert_edge(
                    src_id=tid,
                    dst_id=f"agent:{task.assigned_agent_id}",
                    rel_type="ASSIGNED_TO",
                    evidence="assigned_agent_id",
                    source="sqlite",
                )
            if task.workspace_id:
                ws = self.db.get(Workspace, task.workspace_id)
                if ws is not None:
                    ws_id = f"workspace:{ws.id}"
                    self.graph.upsert_node(
                        node_id=ws_id,
                        project_id=project.id,
                        node_type="Workspace",
                        name=ws.branch_name,
                        path=ws.worktree_path,
                    )
                    self.graph.upsert_edge(
                        src_id=tid,
                        dst_id=ws_id,
                        rel_type="EXECUTED_IN",
                        evidence=ws.branch_name,
                        source="sqlite",
                    )
                    for wp in (ws.file_ownership_json or {}).get("write_paths", []):
                        norm = str(wp).rstrip("/")
                        # A scope such as "src/**" is not a file.
                        if (Path(project.root_path) / norm).is_file():
                            fid = f"file:{project.id}:{norm}"
                            self.graph.upsert_node(
                                node_id=fid,
                                project_id=project.id,
                                node_type="File",
                                name=Path(norm).name,
                                path=norm,
                            )
                            self.graph.upsert_edge(
                                src_id=tid,
                                dst_id=fid,
                                rel_type="WRITES",
                                evidence="file_ownership",
                                source="sqlite",
                            )
        for dep in (
            self.db.query(TaskDependency)
            .join(Task, TaskDependency.task_id == Task.id)
            .filter(Task.project_id == project.id)
            .all()
        ):
            self.graph.upsert_edge(
                src_id=f"task:{dep.task_id}",
                dst_id=f"task:{dep.depends_on_task_id}",
                rel_type="DEPENDS_ON",
                evidence=dep.dependency_type,
                source="sqlite",
            )
        for art in self.db.query(Artifact).filter(Artifact.project_id == project.id).all():
            aid = f"artifact:{art.id}"
            self.graph.upsert_node(
                node_id=aid,
                project_id=project.id,
                node_type="Artifact",
                name=art.artifact_type,
                path=art.file_path or "",
            )
            if art.task_id:
                self.graph.upsert_edge(
                    src_id=f"task:{art.task_id}",
                    dst_id=aid,
                    rel_type="PRODUCES",
                    evidence=art.artifact_type,
                    source="sqlite",
                )
