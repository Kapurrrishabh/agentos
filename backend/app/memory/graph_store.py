"""Embedded LadybugDB project knowledge graph store with targeted 1–2 hop Cypher queries."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.paths import (
    AppPaths,
    ProjectStatePathError,
    deterministic_project_state_id,
    resolve_project_state_dir,
)

NODE_TYPES: frozenset[str] = frozenset(
    {
        "Project",
        "Directory",
        "File",
        "Module",
        "Symbol",
        "Class",
        "Function",
        "APIEndpoint",
        "DatabaseTable",
        "Test",
        "Task",
        "Agent",
        "Provider",
        "Model",
        "Session",
        "Workspace",
        "Artifact",
        "Decision",
        "Commit",
        "Requirement",
        "Issue",
        "VerificationRun",
        "Review",
    }
)

REL_TYPES: frozenset[str] = frozenset(
    {
        "CONTAINS",
        "IMPORTS",
        "DEFINES",
        "CALLS",
        "DEPENDS_ON",
        "IMPLEMENTS",
        "TESTS",
        "ASSIGNED_TO",
        "DELEGATED_TO",
        "READS",
        "WRITES",
        "PRODUCES",
        "VERIFIED_BY",
        "AFFECTS",
        "DECIDED_BY",
        "SUPERSEDES",
        "EXECUTED_IN",
        "DERIVED_FROM",
        "FOUND_IN",
        "FIXES",
        "CONSTRAINED_BY",
    }
)


# The engine's defaults take most of the memory and every core. This graph is a small index that
# shares an 8 GB Mac with coding agents and a local model.
BUFFER_POOL_BYTES = 128 * 1024 * 1024
MAX_DATABASE_BYTES = 4 * 1024 * 1024 * 1024
MAX_THREADS = 2
QUERY_TIMEOUT_MS = 20_000
MAX_HOPS = 3


def _chunks(items: list, size: int = 500) -> Iterator[list]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


lb: Any = None


class ProjectGraphStore:
    """Local on-disk LadybugDB graph store kept under external AgentOS project state."""

    def __init__(
        self,
        project_root: str | Path,
        *,
        project_id: str | None = None,
        state_dir: str | Path | None = None,
        app_paths: AppPaths | None = None,
        db_filename: str = "project.lbdb",
    ) -> None:
        self.project_root = Path(project_root).resolve()
        self.project_id = project_id or deterministic_project_state_id(self.project_root)
        if state_dir is not None:
            raw_state = Path(state_dir).expanduser()
            if raw_state.is_symlink():
                raise ProjectStatePathError(
                    "Project state directory must not be a symlink.",
                    reason_code="PROJECT_STATE_PATH_INVALID",
                )
            state_root = raw_state.resolve(strict=False)
        else:
            state_root = resolve_project_state_dir(
                self.project_id,
                app_paths=app_paths,
                create=True,
            )
        self.graph_dir = state_root / "graph"
        self.graph_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.graph_dir, 0o700)
        except OSError:
            pass
        self.db_path = self.graph_dir / db_filename
        self.metadata_path = self.graph_dir / "metadata.json"
        self._db: Any = None
        self._conn: Any = None
        self._open()

    def _open(self) -> None:
        # Imported here, so that everything but the graph works if the engine is broken.
        global lb
        import ladybug as lb

        # The engine creates its own files, with whatever the process allows.
        old_umask = os.umask(0o077)
        try:
            self._open_engine()
        finally:
            os.umask(old_umask)
        for path in self.graph_dir.iterdir():
            if path.is_file() and not path.is_symlink():
                path.chmod(0o600)

    def _open_engine(self) -> None:
        self._db = lb.Database(
            str(self.db_path),
            buffer_pool_size=BUFFER_POOL_BYTES,
            max_num_threads=MAX_THREADS,
            max_db_size=MAX_DATABASE_BYTES,
        )
        self._conn = lb.Connection(self._db, num_threads=MAX_THREADS)
        self._conn.set_query_timeout(QUERY_TIMEOUT_MS)
        self._conn.execute(
            "CREATE NODE TABLE IF NOT EXISTS Entity("
            "id STRING PRIMARY KEY, "
            "project_id STRING, "
            "node_type STRING, "
            "name STRING, "
            "path STRING, "
            "content_hash STRING, "
            "metadata_json STRING)"
        )
        self._conn.execute(
            "CREATE REL TABLE IF NOT EXISTS Relation("
            "FROM Entity TO Entity, "
            "rel_type STRING, "
            "evidence STRING, "
            "source STRING)"
        )
        self._write_metadata()

    def _write_metadata(self) -> None:
        payload = {
            "engine": "ladybugdb",
            "version": getattr(lb, "__version__", "0.23.1"),
            "db_path": str(self.db_path),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        self.metadata_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    @property
    def conn(self) -> Any:
        if self._conn is None:
            self._open()
        assert self._conn is not None
        return self._conn

    def _rows(self, query: str, params: dict[str, object] | None = None) -> list[list[object]]:
        res = self.conn.execute(query, params or {})
        out: list[list[object]] = []
        while res.has_next():
            out.append(list(res.get_next()))
        return out

    def upsert_node(
        self,
        *,
        node_id: str,
        project_id: str,
        node_type: str,
        name: str,
        path: str = "",
        content_hash: str = "",
        metadata: dict[str, object] | None = None,
    ) -> None:
        if node_type not in NODE_TYPES:
            raise ValueError(f"Unsupported graph node type: {node_type}")
        self.conn.execute(
            "MERGE (n:Entity {id: $id}) "
            "SET n.project_id = $pid, n.node_type = $nt, n.name = $nm, "
            "n.path = $p, n.content_hash = $h, n.metadata_json = $meta",
            {
                "id": node_id,
                "pid": project_id,
                "nt": node_type,
                "nm": name,
                "p": path,
                "h": content_hash,
                "meta": json.dumps(metadata or {}, sort_keys=True),
            },
        )

    def upsert_edge(
        self,
        *,
        src_id: str,
        dst_id: str,
        rel_type: str,
        evidence: str = "",
        source: str = "indexer",
    ) -> None:
        if rel_type not in REL_TYPES:
            raise ValueError(f"Unsupported graph relation type: {rel_type}")
        existing = self._rows(
            "MATCH (a:Entity {id: $src})-[r:Relation]->(b:Entity {id: $dst}) "
            "WHERE r.rel_type = $rt RETURN r.rel_type",
            {"src": src_id, "dst": dst_id, "rt": rel_type},
        )
        if existing:
            return
        self.conn.execute(
            "MATCH (a:Entity {id: $src}), (b:Entity {id: $dst}) "
            "CREATE (a)-[:Relation {rel_type: $rt, evidence: $ev, source: $s}]->(b)",
            {"src": src_id, "dst": dst_id, "rt": rel_type, "ev": evidence, "s": source},
        )

    def write_batch(
        self, nodes: Iterable[dict[str, str]], edges: Iterable[dict[str, str]]
    ) -> None:
        """Write many nodes and edges in one transaction. Existing ones are updated in place."""
        unique_nodes = {node["id"]: node for node in nodes}
        unique_edges = {(e["src"], e["dst"], e["rel_type"]): e for e in edges}
        for kind in {node["node_type"] for node in unique_nodes.values()} - NODE_TYPES:
            raise ValueError(f"Unsupported graph node type: {kind}")
        for kind in {edge["rel_type"] for edge in unique_edges.values()} - REL_TYPES:
            raise ValueError(f"Unsupported graph relation type: {kind}")
        self.conn.execute("BEGIN TRANSACTION")
        try:
            for chunk in _chunks(list(unique_nodes.values())):
                self.conn.execute(
                    "UNWIND $rows AS row MERGE (n:Entity {id: row.id}) "
                    "SET n.project_id = row.project_id, n.node_type = row.node_type, "
                    "n.name = row.name, n.path = row.path, n.content_hash = row.content_hash, "
                    "n.metadata_json = row.metadata_json",
                    {"rows": chunk},
                )
            for chunk in _chunks(list(unique_edges.values())):
                self.conn.execute(
                    "UNWIND $rows AS row MATCH (a:Entity {id: row.src}), (b:Entity {id: row.dst}) "
                    "MERGE (a)-[r:Relation {rel_type: row.rel_type}]->(b) "
                    "SET r.evidence = row.evidence, r.source = row.source",
                    {"rows": chunk},
                )
            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise

    def file_hashes(self, project_id: str) -> dict[str, str]:
        """Return the stored hash of every indexed file, by path."""
        rows = self._rows(
            "MATCH (n:Entity) WHERE n.project_id = $pid AND n.node_type IN ['File', 'Test'] "
            "RETURN n.path, n.content_hash",
            {"pid": project_id},
        )
        return {str(path): str(digest or "") for path, digest in rows}

    def remove_file_contents(self, project_id: str, paths: Iterable[str]) -> None:
        """Drop what changed files used to define and import, before indexing them again."""
        for chunk in _chunks(list(paths)):
            values = {"pid": project_id, "paths": chunk}
            self.conn.execute(
                "MATCH (n:Entity) WHERE n.project_id = $pid AND n.path IN $paths "
                "AND n.node_type IN ['Class', 'Function'] DETACH DELETE n",
                values,
            )
            self.conn.execute(
                "MATCH (n:Entity)-[r:Relation]->() WHERE n.project_id = $pid "
                "AND n.path IN $paths AND r.rel_type IN ['IMPORTS', 'TESTS'] DELETE r",
                values,
            )

    def remove_paths(self, project_id: str, paths: Iterable[str]) -> None:
        """Delete files and folders that no longer exist, with everything they defined."""
        for chunk in _chunks(list(paths)):
            self.conn.execute(
                "MATCH (n:Entity) WHERE n.project_id = $pid AND n.path IN $paths AND "
                "n.node_type IN ['File', 'Test', 'Class', 'Function', 'Directory'] "
                "DETACH DELETE n",
                {"pid": project_id, "paths": chunk},
            )

    def directories(self, project_id: str) -> set[str]:
        rows = self._rows(
            "MATCH (n:Entity) WHERE n.project_id = $pid AND n.node_type = 'Directory' "
            "RETURN n.path",
            {"pid": project_id},
        )
        return {str(row[0]) for row in rows}

    def get_file_hash(self, node_id: str) -> str | None:
        rows = self._rows(
            "MATCH (n:Entity {id: $id}) RETURN n.content_hash",
            {"id": node_id},
        )
        if not rows or not rows[0][0]:
            return None
        return str(rows[0][0])

    def delete_file_subtree(self, file_node_id: str) -> None:
        """Remove outgoing DEFINES/IMPORTS/TESTS edges for a changed file before re-indexing."""
        self.conn.execute(
            "MATCH (a:Entity {id: $id})-[r:Relation]->() "
            "WHERE r.rel_type IN ['DEFINES', 'IMPORTS', 'TESTS'] DELETE r",
            {"id": file_node_id},
        )

    def query_importers(self, project_id: str, file_path: str) -> list[dict[str, str]]:
        rows = self._rows(
            "MATCH (src:Entity)-[r:Relation]->(dst:Entity) "
            "WHERE r.rel_type = 'IMPORTS' AND dst.path = $p AND src.project_id = $pid "
            "AND dst.project_id = $pid RETURN src.id, src.name, src.path, r.evidence",
            {"p": file_path, "pid": project_id},
        )
        return [
            {"id": str(r[0]), "name": str(r[1]), "path": str(r[2]), "evidence": str(r[3])}
            for r in rows
        ]

    def query_dependents(self, project_id: str, symbol_name: str) -> list[dict[str, str]]:
        rows = self._rows(
            "MATCH (src:Entity)-[r:Relation]->(dst:Entity) "
            "WHERE dst.name = $nm AND r.rel_type IN ['CALLS', 'IMPORTS', 'DEPENDS_ON', 'TESTS'] "
            "AND src.project_id = $pid AND dst.project_id = $pid "
            "RETURN src.id, src.node_type, src.name, src.path, r.rel_type, r.evidence",
            {"nm": symbol_name, "pid": project_id},
        )
        return [
            {
                "id": str(r[0]),
                "node_type": str(r[1]),
                "name": str(r[2]),
                "path": str(r[3]),
                "rel_type": str(r[4]),
                "evidence": str(r[5]),
            }
            for r in rows
        ]

    def query_tests_for_module(
        self, project_id: str, target_path_or_name: str
    ) -> list[dict[str, str]]:
        rows = self._rows(
            "MATCH (t:Entity)-[r:Relation]->(m:Entity) "
            "WHERE r.rel_type = 'TESTS' AND (m.path = $q OR m.name = $q) "
            "AND t.project_id = $pid AND m.project_id = $pid "
            "RETURN t.id, t.name, t.path, r.evidence",
            {"q": target_path_or_name, "pid": project_id},
        )
        return [
            {"id": str(r[0]), "name": str(r[1]), "path": str(r[2]), "evidence": str(r[3])}
            for r in rows
        ]

    def query_tasks_for_files(self, project_id: str, paths: list[str]) -> list[dict[str, str]]:
        results: list[dict[str, str]] = []
        for p in paths:
            rows = self._rows(
                "MATCH (t:Entity)-[r:Relation]->(f:Entity) "
                "WHERE t.node_type = 'Task' AND f.path = $p AND t.project_id = $pid "
                "RETURN t.id, t.name, f.path, r.rel_type",
                {"p": p, "pid": project_id},
            )
            for r in rows:
                results.append(
                    {
                        "task_id": str(r[0]),
                        "task_name": str(r[1]),
                        "path": str(r[2]),
                        "rel_type": str(r[3]),
                    }
                )
        return results

    def query_neighborhood(
        self,
        project_id: str,
        node_id: str,
        *,
        hops: int = 2,
        limit: int = 30,
        rel_types: Iterable[str] | None = None,
    ) -> list[dict[str, str]]:
        """What lies within ``hops`` steps of a node, nearest first, only over ``rel_types``."""
        allowed = sorted(set(rel_types) & REL_TYPES) if rel_types is not None else sorted(REL_TYPES)
        seen = {node_id}
        edge = [node_id]
        found: list[dict[str, str]] = []
        for distance in range(1, max(1, min(MAX_HOPS, hops)) + 1):
            rows = self._rows(
                "MATCH (a:Entity)-[r:Relation]-(b:Entity) WHERE a.id IN $ids "
                "AND b.project_id = $pid AND r.rel_type IN $kinds "
                "RETURN DISTINCT b.id, b.node_type, b.name, b.path, r.rel_type "
                "ORDER BY b.id LIMIT 500",
                {"ids": edge, "pid": project_id, "kinds": allowed},
            )
            edge = []
            for node, kind, name, path, relation in rows:
                if str(node) in seen:
                    continue
                seen.add(str(node))
                edge.append(str(node))
                found.append(
                    {
                        "id": str(node),
                        "node_type": str(kind),
                        "name": str(name),
                        "path": str(path or ""),
                        "relation": str(relation),
                        "distance": str(distance),
                    }
                )
                if len(found) >= limit:
                    return found
            if not edge:
                break
        return found

    def definitions(self, project_id: str, paths: list[str]) -> list[dict[str, str]]:
        """Classes and functions that the files define, with their line."""
        rows = self._rows(
            "MATCH (n:Entity) WHERE n.project_id = $pid AND n.path IN $paths "
            "AND n.node_type IN ['Class', 'Function'] "
            "RETURN n.path, n.name, n.node_type, n.metadata_json ORDER BY n.path, n.id LIMIT 200",
            {"pid": project_id, "paths": paths},
        )
        found = []
        for path, name, kind, meta in rows:
            facts = json.loads(str(meta or "{}"))
            found.append(
                {
                    "path": str(path),
                    "name": str(facts.get("qualified_name") or name),
                    "kind": str(kind),
                    "line": str(facts.get("line") or ""),
                }
            )
        return found

    def modules_by_use(self, project_id: str, limit: int = 40) -> list[dict[str, str]]:
        """Files with how many others import them, the most used first."""
        rows = self._rows(
            "MATCH (f:Entity) WHERE f.project_id = $pid AND f.node_type = 'File' "
            "OPTIONAL MATCH (s:Entity)-[r:Relation]->(f) WHERE r.rel_type = 'IMPORTS' "
            "RETURN f.path, count(s) AS uses ORDER BY uses DESC, f.path LIMIT $n",
            {"pid": project_id, "n": limit},
        )
        return [{"path": str(path), "uses": str(uses)} for path, uses in rows]

    def query_blocked_tasks(self, project_id: str) -> list[dict[str, str]]:
        rows = self._rows(
            "MATCH (t:Entity)-[r:Relation]->(dep:Entity) "
            "WHERE t.project_id = $pid AND dep.project_id = $pid AND t.node_type = 'Task' "
            "AND r.rel_type = 'DEPENDS_ON' "
            "RETURN t.id, t.name, dep.id, dep.name",
            {"pid": project_id},
        )
        return [
            {
                "task_id": str(r[0]),
                "task_name": str(r[1]),
                "depends_on_id": str(r[2]),
                "depends_on_name": str(r[3]),
            }
            for r in rows
        ]

    def query_by_text(self, project_id: str, term: str, *, limit: int = 25) -> list[dict[str, str]]:
        lowered = term.strip().lower()
        rows = self._rows(
            "MATCH (n:Entity) WHERE n.project_id = $pid RETURN n.id, n.node_type, n.name, n.path",
            {"pid": project_id},
        )
        matches: list[dict[str, str]] = []
        for r in rows:
            nid, ntype, name, path = str(r[0]), str(r[1]), str(r[2]), str(r[3])
            if (
                not lowered
                or lowered in name.lower()
                or lowered in path.lower()
                or lowered in ntype.lower()
            ):
                matches.append({"id": nid, "node_type": ntype, "name": name, "path": path})
                if len(matches) >= limit:
                    break
        return matches

    def stats(self) -> dict[str, int]:
        nodes = int(self._rows("MATCH (n:Entity) RETURN count(n)")[0][0])
        edges = int(self._rows("MATCH ()-[r:Relation]->() RETURN count(r)")[0][0])
        return {"nodes": nodes, "edges": edges}

    def rebuild_reset(self) -> None:
        self.close()
        if self.db_path.exists():
            if self.db_path.is_dir():
                shutil.rmtree(self.db_path)
            else:
                self.db_path.unlink()
        wal = Path(str(self.db_path) + ".wal")
        if wal.exists():
            wal.unlink()
        self._open()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
        if self._db is not None:
            self._db.close()
            self._db = None
