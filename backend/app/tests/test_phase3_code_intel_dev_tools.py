"""Sub-Milestone 3C tests: LadybugDB code intelligence, shared dev tools, and MCP bridge."""

from __future__ import annotations

import asyncio
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Base, Project
from app.mcp.server import TOOL_REGISTRY
from app.tools import CallerKind, ToolCallContext, ToolExecutionService, ToolRegistry
from app.tools.code_intel import CodeIntelligenceService, register_code_intel_tools
from app.tools.dev_tools import SharedDevToolService, register_dev_tools
from app.tools.mcp_bridge import get_canonical_mcp_catalog


def test_code_intel_dev_tools_security_and_mcp_bridge(tmp_path: Path) -> None:
    # Build tiny disposable project including a .env secret that must NEVER be exposed.
    (tmp_path / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8"
    )
    (tmp_path / "test_calc.py").write_text(
        "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("SECRET_TOKEN=NEVER_READ\n", encoding="utf-8")

    eng = create_engine(f"sqlite:///{tmp_path / 'ci.db'}")
    Base.metadata.create_all(eng)
    session = sessionmaker(bind=eng)()
    project = Project(id="p-3c", name="CI Test", root_path=str(tmp_path))
    session.add(project)
    session.commit()

    intel = CodeIntelligenceService(tmp_path, project_id="p-3c", db=session)
    intel.refresh_incremental(project=project)
    dev = SharedDevToolService(tmp_path)

    reg = ToolRegistry()
    register_code_intel_tools(reg, intel)
    register_dev_tools(reg, dev)
    exec_svc = ToolExecutionService(reg)

    async def _run() -> None:
        ctx = ToolCallContext(caller_kind=CallerKind.ORCHESTRATOR, project_id="p-3c")

        struct = await exec_svc.execute("inspect_project_structure", {}, ctx)
        assert struct.status == "ok"
        files = struct.output["data"]["files"]
        assert "calc.py" in files
        assert ".env" not in files

        syms = await exec_svc.execute("search_symbols", {"query": "add"}, ctx)
        assert syms.status == "ok"
        assert syms.output["items"]

        # Safe file read works; .env and ../ traversal are blocked.
        ok_read = await exec_svc.execute("read_file", {"path": "calc.py"}, ctx)
        assert ok_read.status == "ok"
        assert "def add" in ok_read.output["data"]["content"]

        env_read = await exec_svc.execute("read_file", {"path": ".env"}, ctx)
        assert env_read.status == "error"

        trav_read = await exec_svc.execute("read_file", {"path": "../outside.txt"}, ctx)
        assert trav_read.status == "error"

        # Code search excludes .env secrets.
        search = await exec_svc.execute("search_code", {"query": "NEVER_READ"}, ctx)
        assert search.status == "ok"
        assert search.output["data"]["hits"] == []

        # Inference worker is blocked from run_tests even if caller sets approved_actions.
        worker_ctx = ToolCallContext(
            caller_kind=CallerKind.INFERENCE_WORKER,
            approved_actions={"run_tests", "command_exec"},
        )
        denied = await exec_svc.execute("run_tests", {}, worker_ctx)
        assert denied.status == "denied"

        # Patch proposal works cleanly for inference worker without mutating files.
        proposal = await exec_svc.execute(
            "submit_patch_proposal",
            {"path": "calc.py", "patch": "# proposed"},
            worker_ctx,
        )
        assert proposal.status == "ok"

    asyncio.run(_run())
    intel.graph.close()
    session.close()
    eng.dispose()

    # Verify all 21 Antigravity MCP tools remain untouched and valid.
    catalog = get_canonical_mcp_catalog(reg)
    assert catalog["antigravity_mcp_count"] == len(TOOL_REGISTRY) == 21
    assert all(t["antigravity_valid"] for t in catalog["antigravity_mcp_tools"])
    assert catalog["fabric_tool_count"] >= 20
