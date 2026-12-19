"""Embedded LadybugDB project knowledge graph store with targeted 1–2 hop Cypher queries."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import ladybug as lb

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
    }
)


class ProjectGraphStore:
    """Local on-disk LadybugDB graph store kept under `<project_root>/.agentos/graph/`."""

    def __init__(self, project_root: str | Path, *, db_filename: str = "project.lbdb") -> None:
        self.project_root = Path(project_root).resolve()
        self.graph_dir = self.project_root / ".agentos" / "graph"
        self.graph_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.graph_dir / db_filename
        self.metadata_path = self.graph_dir / "metadata.json"
        self._db: lb.Database | None = None
        self._conn: lb.Connection | None = None
        self._open()

    def _open(self) -> None:
        self._db = lb.Database(str(self.db_path))
        self._conn = lb.Connection(self._db)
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
    def conn(self) -> lb.Connection:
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

    def query_importers(self, file_path: str) -> list[dict[str, str]]:
        rows = self._rows(
            "MATCH (src:Entity)-[r:Relation]->(dst:Entity) "
            "WHERE r.rel_type = 'IMPORTS' AND dst.path = $p "
            "RETURN src.id, src.name, src.path, r.evidence",
            {"p": file_path},
        )
        return [
            {"id": str(r[0]), "name": str(r[1]), "path": str(r[2]), "evidence": str(r[3])}
            for r in rows
        ]

    def query_dependents(self, symbol_name: str) -> list[dict[str, str]]:
        rows = self._rows(
            "MATCH (src:Entity)-[r:Relation]->(dst:Entity) "
            "WHERE dst.name = $nm AND r.rel_type IN ['CALLS', 'IMPORTS', 'DEPENDS_ON', 'TESTS'] "
            "RETURN src.id, src.node_type, src.name, src.path, r.rel_type, r.evidence",
            {"nm": symbol_name},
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

    def query_tests_for_module(self, target_path_or_name: str) -> list[dict[str, str]]:
        rows = self._rows(
            "MATCH (t:Entity)-[r:Relation]->(m:Entity) "
            "WHERE r.rel_type = 'TESTS' AND (m.path = $q OR m.name = $q) "
            "RETURN t.id, t.name, t.path, r.evidence",
            {"q": target_path_or_name},
        )
        return [
            {"id": str(r[0]), "name": str(r[1]), "path": str(r[2]), "evidence": str(r[3])}
            for r in rows
        ]

    def query_tasks_for_files(self, paths: list[str]) -> list[dict[str, str]]:
        results: list[dict[str, str]] = []
        for p in paths:
            rows = self._rows(
                "MATCH (t:Entity)-[r:Relation]->(f:Entity) "
                "WHERE t.node_type = 'Task' AND f.path = $p "
                "RETURN t.id, t.name, f.path, r.rel_type",
                {"p": p},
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
        self, node_id: str, *, hops: int = 2, limit: int = 30
    ) -> list[dict[str, str]]:
        depth = max(1, min(3, hops))
        query = (
            f"MATCH (a:Entity {{id: $id}})-[r:Relation*1..{depth}]-(b:Entity) "
            "WHERE a.id <> b.id "
            "RETURN DISTINCT b.id, b.node_type, b.name, b.path "
            f"LIMIT {int(limit)}"
        )
        rows = self._rows(query, {"id": node_id})
        return [
            {"id": str(r[0]), "node_type": str(r[1]), "name": str(r[2]), "path": str(r[3])}
            for r in rows
        ]

    def query_blocked_tasks(self, project_id: str) -> list[dict[str, str]]:
        rows = self._rows(
            "MATCH (t:Entity)-[r:Relation]->(dep:Entity) "
            "WHERE t.project_id = $pid AND t.node_type = 'Task' AND r.rel_type = 'DEPENDS_ON' "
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
