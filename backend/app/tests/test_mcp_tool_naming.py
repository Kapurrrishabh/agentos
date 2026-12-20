"""Tests for Antigravity-compatible bare MCP tool names and legacy `agentos.*` aliases."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.provider_registry import db_get_or_create_provider
from app.database.models import Agent, Base, Project, Task, Workspace
from app.database.models import Session as SessionRow
from app.inference.mock_provider import MockInferenceProvider
from app.inference.registry import InferenceModelRegistry
from app.inference.worker_pool import InferenceWorkerPool
from app.mcp.server import (
    ANTIGRAVITY_TOOL_NAME_RE,
    MCP_SERVER_NAME,
    TOOL_REGISTRY,
    TOOL_SCHEMAS,
    AgentOSMCPServer,
    normalize_tool_name,
)
from app.workspaces.ownership import FileOwnershipManager, OwnershipScope


def _make_db(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


async def _seed_env(tmp_path: Path, db):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "src" / "auth.py").write_text("def verify(x):\n    return bool(x)\n", encoding="utf-8")
    (repo / "tests" / "test_auth.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )

    project = Project(name="NamingProj", root_path=str(repo), default_branch="main")
    other_project = Project(
        name="OtherProj", root_path=str(tmp_path / "other"), default_branch="main"
    )
    db.add_all([project, other_project])
    db.flush()

    provider = db_get_or_create_provider(db, provider_type="mock-a", display_name="Mock A")
    agent = Agent(logical_role="implementer", display_name="Senior")
    db.add(agent)
    db.flush()

    parent = Task(
        project_id=project.id,
        name="Parent task",
        description="Coordinate work",
        role_required="implementer",
        status="RUNNING",
    )
    other_task = Task(
        project_id=other_project.id,
        name="Other project task",
        description="Isolated",
        role_required="implementer",
        status="RUNNING",
    )
    db.add_all([parent, other_task])
    db.flush()

    session = SessionRow(
        agent_id=agent.id,
        provider_id=provider.id,
        project_id=project.id,
        task_id=parent.id,
        status="running",
    )
    ws = Workspace(
        project_id=project.id,
        task_id=parent.id,
        branch_name="agentos/task-parent",
        worktree_path=str(repo),
        status="active",
    )
    db.add_all([session, ws])
    db.flush()
    FileOwnershipManager(db).claim(
        project_id=project.id,
        scope=OwnershipScope(task_id=parent.id, workspace_id=ws.id, write_paths=["tests/"]),
    )

    mock_inf = MockInferenceProvider("ollama", response_text="def test_verify(): assert True")
    registry = InferenceModelRegistry(db)
    for model in await mock_inf.discover_models():
        registry.upsert_model(model)
    pool = InferenceWorkerPool(db, adapters={"ollama": mock_inf}, registry=registry)
    db.commit()
    return project, repo, parent, other_task, session, ws, pool


@pytest.mark.asyncio
async def test_advertised_tool_names_are_bare_unique_valid_and_complete(tmp_path: Path) -> None:
    eng, db = _make_db(tmp_path / "names.db")
    try:
        server = AgentOSMCPServer(db)
        tools = server.list_tools()
        names = [str(t["name"]) for t in tools]

        # 1. All 21 tools advertised with dot-free names
        assert len(tools) == 21
        assert all("." not in n for n in names)
        assert not any(n.startswith("agentos.") for n in names)

        # 2 & 3. Bare names and Antigravity-prefixed names match regex and <= 64 chars
        for name in names:
            assert ANTIGRAVITY_TOOL_NAME_RE.match(name), f"Invalid bare tool name: {name}"
            prefixed = f"mcp_{MCP_SERVER_NAME}_{name}"
            assert len(prefixed) <= 64, f"Prefixed tool name exceeds 64 chars: {prefixed}"
            assert ANTIGRAVITY_TOOL_NAME_RE.match(prefixed), f"Invalid prefixed name: {prefixed}"

        # 4. No duplicates; single source of truth matches TOOL_SCHEMAS
        assert len(names) == len(set(names))
        assert set(names) == set(TOOL_REGISTRY.keys()) == set(TOOL_SCHEMAS.keys())

        # 5 & 6. Every tool has a callable handler and valid object JSON schema
        for tool in tools:
            spec = TOOL_REGISTRY[str(tool["name"])]
            assert callable(getattr(server, spec.handler_name, None))
            schema = tool["inputSchema"]
            assert isinstance(schema, dict)
            assert schema.get("type") == "object"
            assert isinstance(schema.get("properties"), dict)

        # Unknown names are not altered
        assert normalize_tool_name("does_not_exist") == "does_not_exist"
        assert normalize_tool_name("agentos.does_not_exist") == "agentos.does_not_exist"
    finally:
        db.close()
        eng.dispose()


@pytest.mark.asyncio
async def test_bare_and_legacy_dispatch_and_security_enforcement(tmp_path: Path) -> None:
    eng, db = _make_db(tmp_path / "dispatch.db")
    try:
        project, _repo, parent, other_task, session, ws, pool = await _seed_env(tmp_path, db)
        server = AgentOSMCPServer(db, worker_pool=pool)
        model_id = InferenceModelRegistry(db).list_models(enabled_only=True)[0].model_id

        # 7. New bare-name dispatch works
        caps_bare = await server.call_tool("get_model_capabilities", {"model_id": model_id})
        assert caps_bare["isError"] is False
        assert caps_bare["structuredContent"]["model_id"] == model_id

        search_bare = await server.call_tool(
            "search_project_files", {"project_id": project.id, "query": "def verify"}
        )
        assert search_bare["isError"] is False
        assert search_bare["structuredContent"]["matches"] == ["src/auth.py"]

        del_bare = await server.call_tool(
            "delegate_subtask",
            {
                "parent_task_id": parent.id,
                "title": "Bare delegation",
                "description": "Write test via bare name",
                "task_type": "test_generation",
                "caller_session_id": session.id,
            },
        )
        assert del_bare["isError"] is False
        child_id = del_bare["structuredContent"]["task_id"]
        assert del_bare["structuredContent"]["status"] == "COMPLETED"

        status_bare = await server.call_tool("get_delegation_status", {"task_id": child_id})
        assert status_bare["isError"] is False
        assert status_bare["structuredContent"]["status"] == "COMPLETED"

        result_bare = await server.call_tool("get_delegation_result", {"task_id": child_id})
        assert result_bare["isError"] is False
        assert result_bare["structuredContent"]["artifact_id"]

        # 8. Legacy `agentos.*` dispatch still works identically
        caps_legacy = await server.call_tool(
            "agentos.get_model_capabilities", {"model_id": model_id}
        )
        assert caps_legacy["isError"] is False
        assert caps_legacy["structuredContent"]["model_id"] == model_id

        search_legacy = await server.call_tool(
            "agentos.search_project_files", {"project_id": project.id, "query": "def verify"}
        )
        assert search_legacy["isError"] is False
        assert search_legacy["structuredContent"]["matches"] == ["src/auth.py"]

        del_legacy = await server.call_tool(
            "agentos.delegate_subtask",
            {
                "parent_task_id": parent.id,
                "title": "Legacy delegation",
                "description": "Write test via legacy dotted name",
                "task_type": "test_generation",
                "caller_session_id": session.id,
            },
        )
        assert del_legacy["isError"] is False
        assert del_legacy["structuredContent"]["status"] == "COMPLETED"

        # 9. FileOwnership and cross-project checks enforced for BOTH bare and legacy names
        for tool_name in ("submit_patch", "agentos.submit_patch"):
            denied_ownership = await server.call_tool(
                tool_name,
                {
                    "task_id": parent.id,
                    "workspace_id": ws.id,
                    "path": "src/auth.py",
                    "patch": "blocked",
                },
            )
            assert denied_ownership["isError"] is True
            assert "ownership" in denied_ownership["content"][0]["text"].lower()

            denied_cross_project = await server.call_tool(
                tool_name,
                {
                    "task_id": other_task.id,
                    "workspace_id": ws.id,
                    "path": "tests/test_auth.py",
                    "patch": "blocked",
                },
            )
            assert denied_cross_project["isError"] is True
            assert "different project" in denied_cross_project["content"][0]["text"].lower()

            allowed = await server.call_tool(
                tool_name,
                {
                    "task_id": parent.id,
                    "workspace_id": ws.id,
                    "path": "tests/test_auth.py",
                    "patch": "allowed",
                },
            )
            assert allowed["isError"] is False
            assert allowed["structuredContent"]["status"] == "proposal_recorded"

        unknown = await server.call_tool("agentos.nonexistent_tool", {})
        assert unknown["isError"] is True
        assert "Unknown MCP tool" in unknown["content"][0]["text"]
    finally:
        db.close()
        eng.dispose()


def test_stdio_initialize_tools_list_and_harmless_invocation(tmp_path: Path) -> None:
    db_path = tmp_path / "stdio.db"
    eng, db = _make_db(db_path)
    project = Project(name="StdioProj", root_path=str(tmp_path), default_branch="main")
    db.add(project)
    db.flush()
    task = Task(
        project_id=project.id,
        name="Harmless context check",
        description="Read-only MCP check",
        role_required="implementer",
    )
    db.add(task)
    db.commit()
    task_id = task.id
    db.close()
    eng.dispose()

    env = os.environ.copy()
    env["AGENTOS_DATABASE_URL"] = f"sqlite:///{db_path}"
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "naming-test", "version": "1.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "get_task_context", "arguments": {"task_id": task_id}},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "agentos.get_task_context", "arguments": {"task_id": task_id}},
        },
    ]
    proc = subprocess.run(
        [sys.executable, "-m", "app", "mcp", "serve"],
        cwd=str(tmp_path),
        env=env,
        input="\n".join(json.dumps(r) for r in requests) + "\n",
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert len(responses) == 4  # notification silent
    assert responses[0]["result"]["protocolVersion"] == "2025-11-25"
    tools = responses[1]["result"]["tools"]
    assert len(tools) == 21
    for t in tools:
        assert "." not in t["name"]
        prefixed = f"mcp_{MCP_SERVER_NAME}_{t['name']}"
        assert ANTIGRAVITY_TOOL_NAME_RE.match(prefixed)
    assert responses[2]["result"]["isError"] is False
    assert responses[2]["result"]["structuredContent"]["task_id"] == task_id
    assert responses[3]["result"]["isError"] is False
    assert responses[3]["result"]["structuredContent"]["task_id"] == task_id
