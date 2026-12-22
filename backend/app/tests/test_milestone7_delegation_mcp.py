"""Unit and integration tests for Milestone 7 hierarchical delegation and MCP server."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.provider_registry import db_get_or_create_provider
from app.database.models import Agent, Artifact, Base, Message, Project, Task, Workspace
from app.database.models import Session as SessionRow
from app.delegation.service import (
    DelegationIdentityError,
    DelegationLimitError,
    DelegationRequest,
    DelegationService,
)
from app.inference.mock_provider import MockInferenceProvider
from app.inference.registry import InferenceModelRegistry
from app.inference.worker_pool import InferenceWorkerPool
from app.mcp.provider_configs import generate_mcp_config
from app.mcp.server import TOOL_SCHEMAS, AgentOSMCPServer
from app.workspaces.ownership import FileOwnershipManager, OwnershipScope


def make_db(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)()


def _seed_project(tmp_path: Path, db):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "src" / "auth.py").write_text("def verify(token):\n    return bool(token)\n")
    project = Project(name="M7Proj", root_path=str(repo), default_branch="main")
    db.add(project)
    db.commit()
    provider = db_get_or_create_provider(db, provider_type="mock-a", display_name="Mock A")
    agent = Agent(logical_role="implementer", display_name="Senior")
    db.add(agent)
    db.commit()
    parent = Task(
        project_id=project.id,
        name="Build auth module",
        description="Implement login and tests",
        role_required="implementer",
        status="RUNNING",
    )
    db.add(parent)
    db.commit()
    session = SessionRow(
        agent_id=agent.id,
        provider_id=provider.id,
        project_id=project.id,
        task_id=parent.id,
        status="running",
    )
    db.add(session)
    db.commit()
    return project, repo, parent, session


@pytest.mark.asyncio
async def test_delegation_lifecycle_guards_and_message_linkage(tmp_path: Path):
    eng, db = make_db(tmp_path / "m7.db")
    project, _repo, parent, session = _seed_project(tmp_path, db)

    mock_inf = MockInferenceProvider("ollama", response_text="def test_verify(): assert True")
    registry = InferenceModelRegistry(db)
    for m in await mock_inf.discover_models():
        registry.upsert_model(m)
    pool = InferenceWorkerPool(db, adapters={"ollama": mock_inf}, registry=registry)
    svc = DelegationService(db, worker_pool=pool, max_depth=2, max_children_per_task=2)

    # Create incomplete child first and verify parent cannot complete
    child_pending = svc.create_delegated_task(
        DelegationRequest(
            parent_task_id=parent.id,
            title="Write docs",
            description="Document auth module",
            task_type="documentation",
            caller_session_id=session.id,
        )
    )
    allowed, open_ids = svc.can_complete_parent(parent.id)
    assert allowed is False
    assert child_pending.id in open_ids

    # Duplicate subtask rejected
    with pytest.raises(DelegationLimitError, match="Duplicate"):
        svc.create_delegated_task(
            DelegationRequest(
                parent_task_id=parent.id,
                title="Write docs",
                description="Duplicate",
                task_type="documentation",
                caller_session_id=session.id,
            )
        )

    # Cross-project/wrong-task caller identity rejected
    other_task = Task(
        project_id=project.id,
        name="Other",
        description="O",
        role_required="implementer",
    )
    db.add(other_task)
    db.commit()
    with pytest.raises(DelegationIdentityError):
        svc.create_delegated_task(
            DelegationRequest(
                parent_task_id=other_task.id,
                title="Spoof",
                description="Spoofed caller",
                caller_session_id=session.id,
            )
        )

    # Delegate and execute real worker run through pool
    result = await svc.delegate_and_execute(
        DelegationRequest(
            parent_task_id=parent.id,
            title="Generate auth tests",
            description="Create unit tests for verify()",
            task_type="test_generation",
            relevant_files=["src/auth.py"],
            caller_session_id=session.id,
        )
    )
    assert result["status"] == "COMPLETED"
    assert result["artifact_id"] is not None
    assert "test_verify" in result["result"]["content"]
    assert db.query(Artifact).filter(Artifact.artifact_type == "delegation_result").count() == 1
    assert db.query(Message).filter(Message.message_type == "artifact_ready").count() == 1

    # Max children limit enforced
    with pytest.raises(DelegationLimitError, match="active children"):
        svc.create_delegated_task(
            DelegationRequest(
                parent_task_id=parent.id,
                title="Third child",
                description="Too many",
                task_type="documentation",
            )
        )

    # Cancel open child -> now parent can complete!
    svc.cancel(child_pending.id, caller_session_id=session.id)
    allowed_after, open_after = svc.can_complete_parent(parent.id)
    assert allowed_after is True
    assert open_after == []

    # Accept result record
    decision = svc.accept_or_reject(
        str(result["task_id"]), accepted=True, reason="Looks solid", caller_session_id=session.id
    )
    assert decision["accepted"] is True

    # Max depth guard
    depth2 = svc.create_delegated_task(
        DelegationRequest(
            parent_task_id=str(result["task_id"]),
            title="Sub-sub task",
            description="Depth 2",
            task_type="documentation",
        )
    )
    with pytest.raises(DelegationLimitError, match="max_depth"):
        svc.create_delegated_task(
            DelegationRequest(
                parent_task_id=depth2.id,
                title="Too deep",
                description="Depth 3",
                task_type="documentation",
            )
        )

    db.close()
    eng.dispose()


@pytest.mark.asyncio
async def test_mcp_server_stdio_handshake_tools_and_ownership_guards(tmp_path: Path):
    eng, db = make_db(tmp_path / "mcp.db")
    project, repo, parent, session = _seed_project(tmp_path, db)
    ws = Workspace(
        project_id=project.id,
        task_id=parent.id,
        branch_name="agentos/parent",
        worktree_path=str(repo),
        status="active",
    )
    db.add(ws)
    db.commit()
    FileOwnershipManager(db).claim(
        project_id=project.id,
        scope=OwnershipScope(task_id=parent.id, workspace_id=ws.id, write_paths=["tests/"]),
    )

    mock_inf = MockInferenceProvider("ollama", response_text="generated test artifact")
    registry = InferenceModelRegistry(db)
    for m in await mock_inf.discover_models():
        registry.upsert_model(m)
    pool = InferenceWorkerPool(db, adapters={"ollama": mock_inf}, registry=registry)
    from datetime import UTC, datetime, timedelta

    from app.database.models import ProviderCredential
    from app.mcp.auth import ALL_MCP_SCOPES, MCPClientContext

    _exp = datetime.now(UTC) + timedelta(hours=1)
    _ref = "keychain://mcp_client/m7-test-client"
    db.add(
        ProviderCredential(
            provider_type="mcp_client",
            category="mcp",
            credential_name=f"m7-test-client:{project.id}",
            credential_ref=_ref,
            auth_method="capability_token",
            connection_status="CONNECTED",
            expires_at=_exp,
            metadata_json={
                "client_id": "m7-test-client",
                "project_id": project.id,
                "scopes": sorted(ALL_MCP_SCOPES),
                "token_sha256": "a" * 64,
                "expires_at": _exp.isoformat(),
                "revoked": False,
            },
        )
    )
    db.commit()
    server = AgentOSMCPServer(
        db,
        worker_pool=pool,
        auth_context=MCPClientContext(
            client_id="m7-test-client",
            project_id=project.id,
            scopes=ALL_MCP_SCOPES,
            credential_ref=_ref,
            expires_at=_exp,
        ),
    )

    # Full stdio JSON-RPC round-trip
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {}},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "agentos.search_project_files",
                "arguments": {"project_id": project.id, "query": "def verify"},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "agentos.submit_patch",
                "arguments": {
                    "task_id": parent.id,
                    "workspace_id": ws.id,
                    "path": "src/auth.py",
                    "patch": "forbidden",
                },
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "agentos.submit_patch",
                "arguments": {
                    "task_id": parent.id,
                    "workspace_id": ws.id,
                    "path": "tests/test_auth.py",
                    "patch": "allowed",
                },
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "agentos.submit_test_result",
                "arguments": {
                    "task_id": parent.id,
                    "command": "pytest",
                    "exit_code": 0,
                    "summary": "agent claims pass",
                },
            },
        },
    ]
    stdin_buf = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
    stdout_buf = io.StringIO()
    await server.serve_stdio_async(stdin=stdin_buf, stdout=stdout_buf)

    responses = [json.loads(line) for line in stdout_buf.getvalue().splitlines() if line.strip()]
    assert len(responses) == 6  # notification produces no response
    assert responses[0]["result"]["serverInfo"]["name"] == "agentos-mcp"
    tool_names = {t["name"] for t in responses[1]["result"]["tools"]}
    assert tool_names == set(TOOL_SCHEMAS.keys())
    assert len(tool_names) == 21
    assert responses[2]["result"]["structuredContent"]["matches"] == ["src/auth.py"]
    assert responses[3]["result"]["isError"] is True  # ownership violation!
    assert responses[4]["result"]["isError"] is False
    assert responses[5]["result"]["structuredContent"]["verified_by_agentos"] is False

    # Direct MCP delegation tool call
    del_resp = await server.call_tool(
        "agentos.delegate_subtask",
        {
            "parent_task_id": parent.id,
            "title": "MCP delegated test",
            "description": "Write test via MCP",
            "task_type": "test_generation",
            "caller_session_id": session.id,
        },
    )
    assert del_resp["isError"] is False
    assert del_resp["structuredContent"]["status"] == "COMPLETED"

    # Provider MCP config generators
    for p in ("antigravity", "codex", "copilot"):
        cfg = generate_mcp_config(p, backend_cwd=str(tmp_path))
        assert cfg["transport"] == "stdio"

    db.close()
    eng.dispose()
