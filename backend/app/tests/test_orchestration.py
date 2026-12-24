# ruff: noqa: F811 - fixtures of other test files are used by name
"""The corrected architecture: contracts, planes, admission, routing records, parallel steps."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.core.resources import AdaptiveResourceManager, ExecutionCategory, ResourceLimits
from app.database.models import Project, RoutingDecision, Task
from app.inference.context_manager import USUAL_TOKENS_PER_BYTE
from app.inference.providers.ollama.adapter import OllamaInferenceProvider
from app.inference.registry import InferenceModelRegistry
from app.orchestration.contract import Plane, contract_of
from app.routing.metrics import ASKING
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_free_models import FakeGroq, allow, hosted
from app.tests.test_ordinary_projects import EDIT
from app.tests.test_workflow_end_to_end import Terminal, agents, git, repo  # noqa: F401

FEATURE = "Add a subtraction function to calc.py"


def steps(db: Session) -> dict[str, Task]:
    rows = db.query(Task).filter(Task.role_required != "objective", Task.name.like("[%"))
    return {row.name.split(":", 1)[1].split("]", 1)[0]: row for row in rows}


# -- contract and allocation -------------------------------------------------------------------


def test_every_step_gets_a_contract_and_a_plane(repo: Path, production_db: Session) -> None:
    Terminal(production_db, repo).type(FEATURE)
    found = {name: contract_of(step) for name, step in steps(production_db).items()}
    assert found["design"].plane is Plane.SENIOR and not found["design"].writes_files
    assert found["impl"].writes_files and found["impl"].senior_oversight
    assert found["impl"].draft_allowed and not found["impl"].can_run_beside_others
    assert found["review"].plane is Plane.SENIOR and found["review"].evidence
    for name, step in steps(production_db).items():
        stored = step.contract_json
        assert stored["plane"] == found[name].plane.value and stored["allocated_because"]
        assert "copilot" not in json.dumps(stored).lower(), "a contract names no provider"


def test_security_is_never_decided_by_a_small_model(repo: Path, production_db: Session) -> None:
    term = Terminal(production_db, repo)
    term.type("Fix the SQL injection in calc.py")
    term.type("/plan --new --workflow security_review Check calc.py for injection")
    for name, step in steps(production_db).items():
        contract = contract_of(step)
        # Only what a senior judges in the next step may be prepared by a model.
        expected = Plane.INFERENCE if name == "scan" else Plane.SENIOR
        assert (contract.plane, contract.risk) == (expected, "high"), name
        assert not contract.draft_allowed
    # Words added later count as well.
    term.type("/plan --new Explain what calc.py does")
    answer = steps(production_db)["answer"]
    assert contract_of(answer).plane is Plane.INFERENCE
    answer.description += " and how it checks passwords"
    assert contract_of(answer).plane is Plane.SENIOR


# -- admission ---------------------------------------------------------------------------------


def test_leases_limit_what_runs_at_once() -> None:
    limits = ResourceLimits(max_hosted_inference_workers=2, max_per_provider=6, max_per_project=9)
    manager = AdaptiveResourceManager(limits, memory_probe=lambda: 4000.0)
    running = most = 0

    async def one() -> None:
        nonlocal running, most
        _decision, lease = await manager.lease_when_free(
            ExecutionCategory.HOSTED_INFERENCE, provider_type="groq", poll_seconds=0.01
        )
        assert lease is not None
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.03)
        running -= 1
        lease.release()

    async def all_of_them() -> None:
        await asyncio.gather(*(one() for _ in range(6)))

    asyncio.run(all_of_them())
    assert most == 2 and manager.snapshot().active_by_category["hosted_inference"] == 0


def test_too_little_memory_is_said_at_once() -> None:
    manager = AdaptiveResourceManager(memory_probe=lambda: 100.0)
    started = time.monotonic()
    decision, lease = asyncio.run(
        manager.lease_when_free(ExecutionCategory.LOCAL_OLLAMA, provider_type="ollama")
    )
    assert lease is None and "memory" in decision.reason and time.monotonic() - started < 1


# -- several models for one objective ----------------------------------------------------------


class SlowGroq(FakeGroq):
    """Answers with a delay, and remembers how many requests were open at once."""

    def __init__(self, answer: str) -> None:
        super().__init__(answer)
        self.open = self.most = 0
        self.models_asked: list[str] = []
        inner = self.chat.completions.with_raw_response.create

        async def create(**kwargs: object) -> object:
            self.models_asked.append(str(kwargs["model"]))
            self.open += 1
            self.most = max(self.most, self.open)
            await asyncio.sleep(0.15)
            try:
                return await inner(**kwargs)
            finally:
                self.open -= 1

        self.chat.completions.with_raw_response.create = create


@pytest.fixture
def groq(production_db: Session, monkeypatch: pytest.MonkeyPatch) -> SlowGroq:
    from app.inference.providers.groq.adapter import GroqInferenceProvider

    client = SlowGroq("src/calc.py defines add, which returns the sum of both arguments.")

    def adapters(*_args: object, **_kwargs: object) -> dict:
        provider = GroqInferenceProvider(api_key="made-up", client=client)
        return {"ollama": OllamaInferenceProvider(), "groq": provider}

    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:9")
    monkeypatch.setattr("app.inference.discovery.build_default_inference_providers", adapters)
    for name in ("a-8b", "b-8b"):
        InferenceModelRegistry(production_db).upsert_model(hosted(model=name))
    allow(production_db, "groq", "a-8b", "b-8b")
    return client


def test_independent_steps_run_side_by_side(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [])
    term = Terminal(production_db, repo)
    term.type("/plan --workflow architecture_research_design Compare ways to add numbers in calc")
    out = term.type("/run")
    done = {name for name, step in steps(production_db).items() if step.status == "COMPLETED"}
    assert done == {"research", "audit"}, out
    assert groq.most == 2, "both steps had a request open at the same time"
    assert not log.exists() or "prompt" not in log.read_text()
    decisions = production_db.query(RoutingDecision).filter_by(selected_provider="groq").all()
    outcomes = [row.outcome_json for row in decisions]
    assert outcomes and all(item["policy"]["budget"] == "free_only" for item in outcomes)
    assert {"accepted"} <= {item["status"] for item in outcomes}


def test_a_weak_answer_goes_to_another_model(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    good = groq.chat.completions.with_raw_response.create
    first: list[str] = []

    async def create(**kwargs: object) -> object:
        model = str(kwargs["model"])
        if '"responds_to_question"' not in kwargs["messages"][-1]["content"]:
            first.append(model)
            if len(first) == 1:
                kwargs = {**kwargs, "messages": [{"role": "user", "content": "x"}]}
                reply = (await good(**kwargs)).parse()
                reply.choices[0].message.content = "I do not know."
                from types import SimpleNamespace

                return SimpleNamespace(headers={}, parse=lambda: reply)
        return await good(**kwargs)

    groq.chat.completions.with_raw_response.create = create
    install_fake_agent(agents, "copilot", [])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    assert "returns the sum" in term.type("/run")
    assert len(first) == 2 and first[0] != first[1]
    statuses = [
        (row.outcome_json or {}).get("status")
        for row in production_db.query(RoutingDecision).order_by(RoutingDecision.created_at)
    ]
    assert statuses[:2] == ["rejected", "accepted"]


def test_senior_choices_are_recorded_with_reasons_and_outcome(
    repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "agy", [{"say": "You've hit your usage limit. Resets in 2h"}])
    install_fake_agent(agents, "copilot", [{"say": "It adds both numbers."}])
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    term.type("/run")
    rows = (
        production_db.query(RoutingDecision)
        .filter_by(routing_mode="coding_agent")
        .order_by(RoutingDecision.created_at)
        .all()
    )
    assert [row.selected_provider for row in rows] == ["antigravity", "copilot"]
    assert rows[0].outcome_json["error"] == "AGENT_UNAVAILABLE"
    assert rows[1].outcome_json["status"] == "answered" and rows[1].outcome_json["tokens"] == 1000
    assert rows[1].excluded_json == [{"provider": "antigravity", "reason": "already_tried"}]


def test_a_folded_step_does_not_need_another_command(
    repo: Path, agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    out = term.type("/run copilot --scope src/")
    assert "That saves a turn" in out and "Changed: src/calc.py" in out, out
    assert len(read_log(log, "prompt")) == 1


def test_steps_of_another_project_are_not_run(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, tmp_path: Path
) -> None:
    other = Project(name="other", root_path=str(tmp_path / "other"))
    production_db.add(other)
    production_db.flush()
    foreign = Task(
        project_id=other.id, name="[x:a] A", description="Explain calc",
        role_required="code_analysis_worker", status="READY",
    )  # fmt: skip
    production_db.add(foreign)
    production_db.commit()
    install_fake_agent(agents, "copilot", [])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    term.type("/run")
    production_db.refresh(foreign)
    assert foreign.status == "READY"


def test_a_senior_can_hand_out_several_subtasks_at_once(
    repo: Path, groq: SlowGroq, production_db: Session, production_engine
) -> None:
    import io

    from app.database.session import create_session_factory
    from app.inference.discovery import build_default_inference_providers
    from app.inference.worker_pool import InferenceWorkerPool
    from app.mcp.auth import ALL_MCP_SCOPES, MCPClientContext
    from app.mcp.server import AgentOSMCPServer
    from app.services.project_service import ensure_project

    project = ensure_project(production_db, repo)
    parent = Task(
        project_id=project.id, name="P", description="Work on calc", status="RUNNING",
        role_required="backend_developer",
    )  # fmt: skip
    production_db.add(parent)
    production_db.commit()

    def call(number: int, part: str) -> str:
        arguments = {
            "parent_task_id": parent.id,
            "title": f"Explain {part}",
            "description": f"Explain how the calc module adds numbers, for {part}",
            "task_type": "code_explanation",
            "relevant_files": ["src/calc.py"],
            "must_use_files": True,
        }
        params = {"name": "delegate_subtask", "arguments": arguments}
        request = {"jsonrpc": "2.0", "id": number, "method": "tools/call", "params": params}
        return json.dumps(request) + "\n"

    class Server(AgentOSMCPServer):
        def _require_auth(self, required_scope: str) -> MCPClientContext:
            return MCPClientContext.model_construct(
                client_id="c", project_id=project.id, scopes=list(ALL_MCP_SCOPES)
            )

    server = Server(
        production_db,
        worker_pool=InferenceWorkerPool(production_db, build_default_inference_providers()),
        open_session=create_session_factory(production_engine),
    )
    out = io.StringIO()
    asyncio.run(
        server.serve_stdio_async(io.StringIO(call(1, "users") + call(2, "reviewers")), out)
    )
    replies = {reply["id"]: reply for reply in map(json.loads, out.getvalue().splitlines())}
    assert set(replies) == {1, 2} and groq.most == 2, replies
    production_db.expire_all()
    children = production_db.query(Task).filter_by(parent_task_id=parent.id).all()
    assert [child.status for child in children] == ["COMPLETED", "COMPLETED"], replies


@pytest.fixture
def keychain(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], str]:
    from types import SimpleNamespace

    from app.credentials.manager import CredentialManager

    secrets: dict[tuple[str, str], str] = {}
    store = SimpleNamespace(
        set_password=lambda s, a, p: secrets.__setitem__((s, a), p),
        get_password=lambda s, a: secrets.get((s, a)),
        delete_password=lambda s, a: secrets.pop((s, a), None),
    )
    monkeypatch.setattr(CredentialManager, "require_secure_backend", lambda self: store)
    return secrets


class AgentThatDelegates:
    """Before each answer, the stand-in agent uses the server and prompt that its run got."""

    def __init__(self, engine: object, monkeypatch: pytest.MonkeyPatch, **more: object) -> None:
        from app.providers.copilot.adapter import CopilotACPProvider

        self.engine, self.more = engine, more
        self.tools: list[dict] = []
        self.replies: list[dict] = []
        self.servers: list[list] = []
        create, send = CopilotACPProvider.create_session, CopilotACPProvider.send_message

        async def create_session(adapter: object, config: dict) -> object:
            self.servers.append(config["mcp_servers"])
            return await create(adapter, config)

        async def send_message(adapter: object, session_id: str, prompt: str) -> object:
            if self.servers[-1] and "delegate_subtask" in prompt:
                await self.delegate()
            return await send(adapter, session_id, prompt)

        monkeypatch.setattr(CopilotACPProvider, "create_session", create_session)
        monkeypatch.setattr(CopilotACPProvider, "send_message", send_message)

    async def delegate(self) -> None:
        from app.database.session import create_session_factory
        from app.inference.discovery import build_default_inference_providers
        from app.inference.worker_pool import InferenceWorkerPool
        from app.mcp.auth import MCPAuthManager
        from app.mcp.server import AgentOSMCPServer

        given = {item["name"]: item["value"] for item in self.servers[-1][0]["env"]}
        reference = given["AGENTOS_MCP_CREDENTIAL_REF"]
        with create_session_factory(self.engine)() as db:
            server = AgentOSMCPServer(
                db,
                worker_pool=InferenceWorkerPool(db, build_default_inference_providers()),
                auth_context=MCPAuthManager(db).authenticate_launch(reference),
            )
            try:
                self.tools = server.list_tools()
                job = {"title": "Explain add", "description": "How does calc add numbers?"}
                self.replies.append(
                    await server.call_tool("delegate_subtask", {**job, **self.more})
                )
            finally:
                server.close()


def plan_step(db: Session, name: str) -> Task:
    """A step of the plan itself. Its subtasks have the same name."""
    db.expire_all()
    rows = db.query(Task).filter(Task.name.contains(f":{name}]")).all()
    [step] = [row for row in rows if db.get(Task, row.parent_task_id).role_required == "objective"]
    return step


def run_bug_fix(term: Terminal) -> str:
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run")  # The reading steps, on free models.
    return term.type("/run copilot --scope src/")


def test_a_senior_delegates_with_only_what_its_run_gives_it(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, production_engine,
    keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    agent = AgentThatDelegates(production_engine, monkeypatch)
    log = install_fake_agent(agents, "copilot", [EDIT])
    out = run_bug_fix(Terminal(production_db, repo))
    assert "Changed: src/calc.py" in out, out
    assert len(agent.replies) == 1 and not agent.replies[0]["isError"], agent.replies
    answer = agent.replies[0]["structuredContent"]
    assert answer["status"] == "done" and "defines add" in answer["answer"]
    assert set(answer) == {"status", "answer", "written_by", "note"}, "short, because it is paid"
    fix = plan_step(production_db, "fix")
    child = production_db.query(Task).filter_by(parent_task_id=fix.id, name="Explain add").one()
    assert child.status == "COMPLETED"
    # The agent learns of one tool, and of its fields only what it has to fill in.
    assert [tool["name"] for tool in agent.tools] == ["delegate_subtask"]
    schema = agent.tools[0]["inputSchema"]
    assert sorted(schema["required"]) == ["description", "title"]
    assert "routing_mode" not in schema["properties"] and "privacy" not in schema["properties"]
    assert "delegate_subtask" in read_log(log, "prompt")[0]
    assert keychain == {}, "the access ends with the run"


def test_a_run_delegates_only_for_its_own_task_and_only_free(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, production_engine,
    keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from app.services.project_service import ensure_project

    other = Task(
        project_id=ensure_project(production_db, repo).id, name="Other", description="Other",
        role_required="backend_developer", status="RUNNING",
    )  # fmt: skip
    production_db.add(other)
    production_db.commit()
    agent = AgentThatDelegates(production_engine, monkeypatch, parent_task_id=other.id)
    install_fake_agent(agents, "copilot", [EDIT, EDIT])
    term = Terminal(production_db, repo)
    run_bug_fix(term)
    assert agent.replies[0]["isError"] and "own task" in agent.replies[0]["content"][0]["text"]
    assert production_db.query(Task).filter_by(parent_task_id=other.id).count() == 0


def test_a_run_cannot_choose_to_pay(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, production_engine,
    keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    InferenceModelRegistry(production_db).upsert_model(
        hosted(model="priced-70b", cost_classification="paid")
    )
    wishes = {"budget_policy": "allow_paid", "routing_mode": "quality", "privacy": "hosted_allowed"}
    agent = AgentThatDelegates(production_engine, monkeypatch, **wishes)
    install_fake_agent(agents, "copilot", [EDIT])
    run_bug_fix(Terminal(production_db, repo))
    assert agent.replies[0]["structuredContent"]["status"] == "done", agent.replies
    assert "priced-70b" not in groq.models_asked
    fix = plan_step(production_db, "fix")
    child = production_db.query(Task).filter_by(parent_task_id=fix.id, name="Explain add").one()
    decisions = production_db.query(RoutingDecision).filter_by(task_id=child.id).all()
    assert decisions
    assert {row.outcome_json["policy"]["budget"] for row in decisions} == {"free_only"}


@pytest.mark.parametrize("why", ["baseline", "no free model"])
def test_delegating_is_not_offered_where_it_cannot_or_must_not_happen(
    why: str, repo: Path, agents: Path, groq: SlowGroq, production_db: Session,
    production_engine, keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from app.inference.free_models import withdraw_approvals

    agent = AgentThatDelegates(production_engine, monkeypatch)
    log = install_fake_agent(agents, "copilot", [EDIT])
    if why == "no free model":
        withdraw_approvals(production_db, "groq", "a-8b")
        withdraw_approvals(production_db, "groq", "b-8b")
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    goal = "Fix the crash in subtraction in calc.py"
    term.shell.run_objective(goal, agent="copilot", scope="src/", senior_only=why == "baseline")
    assert agent.servers == [[]] and agent.replies == [] and keychain == {}
    assert "delegate_subtask" not in read_log(log, "prompt")[0]


# -- answers that are about something else -----------------------------------------------------


def judge_topic(groq: SlowGroq, *, off_topic: set[str]) -> tuple[list[str], list[str]]:
    """Let answers of the models in ``off_topic`` be judged as off-topic. Returns who did what."""
    inner = groq.chat.completions.with_raw_response.create
    wrote: list[str] = []
    judged: list[str] = []

    async def create(**kwargs: object) -> object:
        asked = kwargs["messages"][-1]["content"]
        reply = await inner(**kwargs)
        if '"responds_to_question"' not in asked:
            wrote.append(str(kwargs["model"]))
            return reply
        judged.append(str(kwargs["model"]))
        assert '"responds_to_question": true' not in asked, "the example must not give the answer"
        reply.parse().choices[0].message.content = json.dumps(
            {"responds_to_question": wrote[-1] not in off_topic}
        )
        return reply

    groq.chat.completions.with_raw_response.create = create
    return wrote, judged


def test_an_off_topic_answer_goes_to_another_model_and_is_not_counted_as_accepted(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    first = {"a-8b", "b-8b"}
    wrote, judged = judge_topic(groq, off_topic=set())
    install_fake_agent(agents, "copilot", [])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    term.type("/run")
    assert len(wrote) == 1 and set(judged) == first - set(wrote), "nobody judges their own answer"

    wrote, judged = judge_topic(groq, off_topic={wrote[0]})
    term.type("What does the calc module return for two numbers?")
    out = term.type("/run")
    assert len(wrote) == 2 and set(wrote) == first, "the other model gets a try before a senior"
    assert "No senior credit used" in out, out
    production_db.expire_all()
    results = [
        row.outcome_json
        for row in production_db.query(RoutingDecision).order_by(RoutingDecision.created_at)
        if row.outcome_json and row.outcome_json.get("gate") != "topic_check"
    ]
    assert [item["status"] for item in results] == ["accepted", "rejected", "accepted"]


def test_usage_tells_the_truth_about_rejected_answers(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    from app.observability.performance import measure
    from app.services.project_service import ensure_project

    wrote, _judged = judge_topic(groq, off_topic={"a-8b", "b-8b"})
    log = install_fake_agent(agents, "copilot", [{"say": "It adds them."}])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    out = term.type("/run copilot")
    assert "about something else" in out and "No senior credit used" not in out, out
    assert len(read_log(log, "prompt")) == 1 and set(wrote) == {"a-8b", "b-8b"}
    found = measure(production_db, ensure_project(production_db, repo))
    assert [(rate.judged, rate.accepted) for rate in found.rates] == [(1, 0), (1, 0)]
    # Every request counts, also the ones that compare the answer with the question.
    assert found.inference.turns == len(groq.sent) == 4
    assert found.inference.tokens == 4 * 440


def test_without_a_check_an_answer_does_not_count(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    inner = groq.chat.completions.with_raw_response.create

    async def create(**kwargs: object) -> object:
        reply = await inner(**kwargs)
        if '"responds_to_question"' in kwargs["messages"][-1]["content"]:
            reply.parse().choices[0].message.content = "I cannot say."
        return reply

    groq.chat.completions.with_raw_response.create = create
    log = install_fake_agent(agents, "copilot", [{"say": "It adds them."}])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    out = term.type("/run copilot")
    assert "could check whether the answer fits" in " ".join(out.split()), out
    assert len(read_log(log, "prompt")) == 1


# -- what a person and a worker are told ------------------------------------------------------


def test_the_reason_for_a_choice_can_be_read(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, monkeypatch
) -> None:
    from typer.testing import CliRunner

    import app.cli as cli

    InferenceModelRegistry(production_db).upsert_model(
        hosted(model="priced-70b", cost_classification="paid")
    )
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    step = plan_step(production_db, "answer")
    assert "Nobody was chosen" in term.type(f"/routing {step.id[:8]}")
    term.type("/run")
    monkeypatch.setattr(cli, "db", lambda: production_db)
    monkeypatch.chdir(repo)
    told = CliRunner().invoke(cli.app, ["routing", "explain", step.id[:8]]).output
    for text in (term.type(f"/routing {step.id[:8]}"), told):
        text = " ".join(text.split())
        assert "Chosen: groq:a-8b" in text or "Chosen: groq:b-8b" in text, text
        assert "Not possible:" in text and "priced-70b" in text and "Result: accepted" in text


def test_a_step_is_told_only_what_fits_it(
    repo: Path, agents: Path, production_db: Session
) -> None:
    from app.core.roles import REVIEWER_ROLES
    from app.workforce.workflows import DONE_WHEN, builtin_workflows

    log = install_fake_agent(agents, "copilot", [{"say": "Change src/calc.py. Add sub there."}])
    term = Terminal(production_db, repo)
    term.type(FEATURE)
    term.type("/run copilot")
    prompt = read_log(log, "prompt")[0]
    assert "The plan names the files to change" in prompt
    for code in ("tests_passed", "review_complete", "proposal_ready", "graph memory"):
        assert code not in prompt, prompt
    roles = {step.role.value for flow in builtin_workflows() for step in flow.steps}
    assert roles <= set(DONE_WHEN) and roles >= REVIEWER_ROLES


def test_reading_for_a_security_review_can_be_prepared_but_not_decided_by_a_free_model(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [{"say": "No finding. FINDING: none"}])
    term = Terminal(production_db, repo)
    term.type("/plan --workflow security_review Check calc.py for injection")
    scan, audit = (contract_of(plan_step(production_db, name)) for name in ("scan", "audit"))
    assert scan.plane is Plane.INFERENCE and scan.risk == "high"
    assert "senior agent judges it" in scan.allocated_because
    assert audit.plane is Plane.SENIOR
    out = term.type("/run copilot")
    assert plan_step(production_db, "scan").status == "COMPLETED", out
    term.type("/run copilot")
    [prompt] = read_log(log, "prompt")
    assert "Written by a small free model" in prompt and "defines add" in prompt


def test_without_a_free_model_a_security_review_is_one_senior_turn(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:9")
    log = install_fake_agent(agents, "copilot", [{"say": "calc.py is safe: it only adds."}])
    term = Terminal(production_db, repo)
    term.type("/plan --workflow security_review Check calc.py for injection")
    term.type("/run copilot")
    [prompt] = read_log(log, "prompt")
    assert "Check paths, secrets" in prompt and "Assess threat model" in prompt
    assert plan_step(production_db, "audit").status == "COMPLETED"


def test_a_question_about_security_goes_to_a_senior(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [{"say": "calc.py does not check passwords."}])
    term = Terminal(production_db, repo)
    term.type("How does calc.py check passwords?")
    term.type("/run copilot")
    assert groq.models_asked == [] and len(read_log(log, "prompt")) == 1


def test_the_contract_is_what_really_applies(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    from app.orchestration.contract import READING_TOOLS, store_contract
    from app.tools.workers import WORKER_TOOLS

    assert set(READING_TOOLS) == set(WORKER_TOOLS)
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    step = plan_step(production_db, "answer")
    code = repo / "src" / "calc.py"
    more = "".join(f"\n\ndef add_{n}():\n    pass\n" for n in range(900))
    code.write_text(code.read_text() + more)
    sizes = []
    for limits in ({"tools": ["read_file"]}, {"context_budget_tokens": 2000}):
        contract = contract_of(step).model_copy(update=limits)
        store_contract(production_db, step, contract)
        step.status = "READY"
        production_db.commit()
        before = len(groq.sent)
        term.type(f"/run {step.id[:8]}")
        asked = groq.sent[before]["messages"][-1]["content"]
        assert "read a file" in asked or "read one file" in asked or len(sizes) == 1
        assert "find text in the project" not in asked
        sizes.append(len(asked.encode()))
    assert sizes[1] <= 2000 / USUAL_TOKENS_PER_BYTE and sizes[0] > 1.5 * sizes[1], sizes
    git(repo, "checkout", "-q", "src/calc.py")
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run")
    term.type("/run copilot --scope src/")
    assert contract_of(plan_step(production_db, "fix")).write_paths == ["src/**"]


def test_your_own_commits_reach_the_workers(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:9")
    said = {"say": "src/calc.py: the function returns the sum of a and b."}
    log = install_fake_agent(agents, "copilot", [said, said, said])
    Terminal(production_db, repo).type("How does the calc module add numbers?")
    term = Terminal(production_db, repo)
    term.type("/run copilot")
    assert "src/calc.py defines add (line 1)" in read_log(log, "prompt")[-1]
    # The person renames the function, uses it elsewhere and commits, without AgentOS.
    (repo / "src" / "calc.py").write_text("X = 1\n\n\ndef total(a, b):\n    return a + b\n")
    (repo / "src" / "shop.py").write_text("from calc import total\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "mine")
    term = Terminal(production_db, repo)
    term.type("How does the calc module total numbers?")
    term.type("/run copilot")
    facts = read_log(log, "prompt")[-1]
    assert "src/calc.py defines total (line 4)" in facts and "defines add" not in facts
    assert "src/calc.py is used by src/shop.py" in facts
    # Edits that are not committed count too, also while the terminal stays open.
    (repo / "src" / "calc.py").write_text("def summed(a, b):\n    return a + b\n")
    term.type("How does the calc module sum up numbers?")
    term.type("/run copilot")
    facts = read_log(log, "prompt")[-1]
    assert "defines summed (line 1)" in facts and "defines total" not in facts


def test_old_facts_are_never_shown_as_current(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database.models import ContextRecord
    from app.memory.indexer import ProjectIndexer

    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:9")
    said = {"say": "src/calc.py: the function returns the sum of a and b."}
    log = install_fake_agent(agents, "copilot", [said])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    (repo / "src" / "calc.py").write_text("def total(a, b):\n    return a + b\n")

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the graph cannot be written")

    monkeypatch.setattr(ProjectIndexer, "index_project", broken)
    term.type("/run copilot")
    assert "defines add" not in read_log(log, "prompt")[-1]
    record = production_db.query(ContextRecord).order_by(ContextRecord.created_at.desc()).first()
    assert record.state == "limited" and "changed since" in str(record.omitted_json)


def test_the_handoff_names_what_free_models_did(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    from app.memory.context_files import ContextFiles
    from app.services.project_service import ensure_project

    install_fake_agent(agents, "copilot", [])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    term.type("/run")
    files = ContextFiles(production_db, ensure_project(production_db, repo))
    files.refresh()
    text = files.read("SESSION_HANDOFF.md")[0]
    assert "by the free model" in text and "No agent has worked" not in text


def test_cancelling_frees_the_files_and_closes_the_change(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database.models import IntegrationProposal

    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:9")
    install_fake_agent(agents, "copilot", [EDIT, EDIT])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/run copilot --scope src/")
    assert "CANCELLED" in term.type(f"/cancel {plan_step(production_db, 'fix').id[:8]}")
    change = production_db.query(IntegrationProposal).one()
    assert change.status == "CANCELLED"
    refused = term.type(f"/approve {change.id[:8]} --accept-unverified --yes")
    assert "Approved" not in refused, refused
    assert git(repo, "rev-parse", "--verify", change.source_branch), "the work itself is kept"
    term.type("Repair the wrong total in calc.py")
    assert "Changed: src/calc.py" in term.type("/run copilot --scope src/")


# -- what counts for a model, and who is told about delegation (second review) ----------------


def replies_of_judges(groq: SlowGroq, answers: dict[str, object]) -> list[str]:
    """Let each model answer the topic check in its own way. Returns the judges in order."""
    inner = groq.chat.completions.with_raw_response.create
    judges: list[str] = []

    async def create(**kwargs: object) -> object:
        if '"responds_to_question"' not in kwargs["messages"][-1]["content"]:
            return await inner(**kwargs)
        judges.append(str(kwargs["model"]))
        said = answers[judges[-1]]
        if isinstance(said, Exception):
            raise said
        reply = await inner(**kwargs)
        reply.parse().choices[0].message.content = said
        return reply

    groq.chat.completions.with_raw_response.create = create
    return judges


class Busy(Exception):
    status_code = 429
    response = None


@pytest.mark.parametrize("judge", ["I think it fits.", Busy("rate limit reached")])
def test_a_model_is_not_blamed_when_its_answer_cannot_be_checked(
    judge: object, repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    from app.observability.performance import measure
    from app.routing.metrics import ModelMetricsCollector
    from app.services.project_service import ensure_project

    replies_of_judges(groq, {"a-8b": judge, "b-8b": judge})
    install_fake_agent(agents, "copilot", [{"say": "src/calc.py: it adds a and b."}] * 6)
    term = Terminal(production_db, repo)
    for number in range(6):
        term.type(f"/plan --new How does the calc module add numbers, case {number}?")
        out = term.type("/run")
        said = " ".join(out.split())
        reasons = ["could check whether"]
        if number and isinstance(judge, Busy):
            reasons.append("none is available now (busy until")  # It is left alone for a while.
        assert any(reason in said for reason in reasons), out
        assert "eligible" not in said and "mode=" not in said, out
        assert "Done in" in out and "it adds a and b" in out, "a senior takes over"
    production_db.expire_all()
    steps_of_plans = [
        row for row in production_db.query(Task).filter(Task.parent_task_id.is_not(None))
        if production_db.get(Task, row.parent_task_id).role_required == "objective"
    ]  # fmt: skip
    assert [row.status for row in steps_of_plans] == ["COMPLETED"] * 6
    for name in ("a-8b", "b-8b"):
        stats = ModelMetricsCollector(production_db).stats_for("groq", name, "code_explanation")
        assert stats.task_samples == 0, "a failed check says nothing about the author"
    assert measure(production_db, ensure_project(production_db, repo)).rates == []


def test_another_judge_is_asked_before_a_senior(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    InferenceModelRegistry(production_db).upsert_model(hosted(model="c-8b"))
    allow(production_db, "groq", "a-8b", "b-8b", "c-8b")
    yes = json.dumps({"responds_to_question": True})
    install_fake_agent(agents, "copilot", [])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    # Whoever judges first gives no clear answer. The next one does.
    judges: list[str] = []
    inner = groq.chat.completions.with_raw_response.create

    async def create(**kwargs: object) -> object:
        reply = await inner(**kwargs)
        if '"responds_to_question"' in kwargs["messages"][-1]["content"]:
            judges.append(str(kwargs["model"]))
            text = "Hard to say." if len(judges) == 1 else yes
            reply.parse().choices[0].message.content = text
        return reply

    groq.chat.completions.with_raw_response.create = create
    out = term.type("/run")
    author = groq.models_asked[0]
    assert "No senior credit used" in out, out
    assert len(judges) == 2 and len({author, *judges}) == 3, "and never the author"


@pytest.mark.parametrize(("days", "shut_out"), [(0, True), (6, True), (8, False)])
def test_bad_results_are_forgotten_after_a_week(
    days: int, shut_out: bool, repo: Path, groq: SlowGroq, production_db: Session
) -> None:
    from datetime import UTC, datetime, timedelta

    from app.database.models import Artifact
    from app.inference.router import InferenceRouter
    from app.inference.schemas.request import RoutingRequirement
    from app.services.project_service import ensure_project

    project = ensure_project(production_db, repo)
    task = Task(project_id=project.id, name="t", description="d", role_required="objective")
    production_db.add(task)
    production_db.flush()
    for _ in range(4):
        answer = {"provider_type": "groq", "model_id": "a-8b", "passed": False}
        production_db.add(
            Artifact(
                project_id=project.id, task_id=task.id, artifact_type="delegation_result",
                created_at=datetime.now(UTC) - timedelta(days=days),
                metadata_json={
                    "asking": ASKING, "task_type": "code_explanation", "answers": [answer]
                },
            )
        )  # fmt: skip
    production_db.commit()
    need = RoutingRequirement(task_type="code_explanation", max_output_tokens=256)
    plan = InferenceRouter(production_db).route(need, persist=False)
    assert ("a-8b" not in [item.model_id for item in plan.ranked_candidates]) is shut_out


def test_a_second_try_is_not_a_second_failure(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    from app.inference.free_models import withdraw_approvals
    from app.routing.metrics import ModelMetricsCollector

    withdraw_approvals(production_db, "groq", "b-8b")
    replies_of_judges(groq, {"a-8b": json.dumps({"responds_to_question": False})})
    install_fake_agent(agents, "copilot", [{"say": "src/calc.py: it adds a and b."}])
    term = Terminal(production_db, repo)
    term.type("How does the calc module add numbers?")
    term.type("/run")
    wrote = [
        call for call in groq.sent
        if '"responds_to_question"' not in call["messages"][-1]["content"]
    ]  # fmt: skip
    stats = ModelMetricsCollector(production_db).stats_for("groq", "a-8b", "code_explanation")
    assert len(wrote) == 2 and (stats.task_samples, stats.task_pass_rate) == (1, 0.0)


def test_a_delegated_draft_is_no_success_yet(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, production_engine,
    keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from app.routing.metrics import ModelMetricsCollector

    job = {"task_type": "code_generation", "relevant_files": ["src/calc.py"]}
    agent = AgentThatDelegates(production_engine, monkeypatch, **job)
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    term.shell._run_on_free_layer = lambda _steps: set()  # This is about the senior's own jobs.
    run_bug_fix(term)
    assert agent.replies[0]["structuredContent"]["status"] == "done", agent.replies
    production_db.expire_all()
    samples = [
        ModelMetricsCollector(production_db).stats_for("groq", name, "code_generation").task_samples
        for name in ("a-8b", "b-8b")
    ]
    assert sum(samples) == 0, "nobody has judged it yet"


def test_every_agent_that_can_reach_its_workers_is_offered_them(
    repo: Path, groq: SlowGroq, production_db: Session
) -> None:
    """Antigravity asks for each call. AgentOS answers for the server of the run itself."""
    from types import SimpleNamespace

    from app.providers.antigravity.adapter import AntigravityACPProvider
    from app.providers.copilot.adapter import CopilotACPProvider
    from app.services.coding_run_service import CodingRunService

    Terminal(production_db, repo).type(FEATURE)
    step = plan_step(production_db, "impl")

    service = object.__new__(CodingRunService)
    service.db = production_db
    for adapter in (CopilotACPProvider("x"), AntigravityACPProvider("x")):
        assert CodingRunService._has_workers(service, step, adapter)
    assert not CodingRunService._has_workers(service, step, SimpleNamespace())


def test_models_that_are_shut_out_are_not_offered(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, production_engine,
    keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from app.database.models import Artifact
    from app.services.coding_run_service import DELEGATED_KINDS
    from app.services.project_service import ensure_project

    project = ensure_project(production_db, repo)
    task = Task(project_id=project.id, name="t", description="d", role_required="objective")
    production_db.add(task)
    production_db.flush()
    for name in ("a-8b", "b-8b"):
        for kind in (*DELEGATED_KINDS, "code_generation"):
            for _ in range(4):
                answer = {"provider_type": "groq", "model_id": name, "passed": False}
                production_db.add(
                    Artifact(
                        project_id=project.id, task_id=task.id, artifact_type="delegation_result",
                        metadata_json={"asking": ASKING, "task_type": kind, "answers": [answer]},
                    )
                )  # fmt: skip
    production_db.commit()
    agent = AgentThatDelegates(production_engine, monkeypatch)
    log = install_fake_agent(agents, "copilot", [EDIT])
    run_bug_fix(Terminal(production_db, repo))
    assert "delegate_subtask" not in read_log(log, "prompt")[0] and agent.servers == [[]]


def test_the_next_session_knows_what_is_left(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database.models import IntegrationProposal
    from app.memory.context_files import ContextFiles
    from app.services.project_service import ensure_project

    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:9")
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/run copilot --scope src/")
    change = production_db.query(IntegrationProposal).one()
    term.type(f"/approve {change.id[:8]} --accept-unverified --yes")
    out = term.type(f"/apply {change.id[:8]} --allow-protected --yes")
    assert plan_step(production_db, "fix").status == "COMPLETED", out
    left = plan_step(production_db, "verify")
    assert left.status in {"PLANNED", "READY"}
    later = Terminal(production_db, repo)
    later.shell.render_banner()
    assert left.id[:8] in later.buffer.getvalue(), later.buffer.getvalue()
    files = ContextFiles(production_db, ensure_project(production_db, repo))
    files.refresh()
    assert "Next: Regression Test" in files.read("SESSION_HANDOFF.md")[0]


@pytest.mark.parametrize(
    "problem", ["busy judge", "defect", "defect while saving", "defect in a draft", "discovery"]
)
def test_trouble_with_free_models_never_stops_an_objective(
    problem: str, repo: Path, agents: Path, groq: SlowGroq, production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from app.delegation.service import DelegationService
    from app.paths import resolve_app_paths
    from app.services.delegated_step_service import DelegatedStepService

    def broken(*_args: object, **_kwargs: object) -> None:
        raise AttributeError("something nobody thought of")

    if problem == "busy judge":
        busy = Busy("rate limit reached")
        replies_of_judges(groq, {"a-8b": busy, "b-8b": busy})
    elif problem == "defect":
        monkeypatch.setattr(DelegationService, "_judge_topic", broken)
    elif problem == "defect in a draft":
        usual = DelegatedStepService._save

        def save(self: object, project: object, task: Task, text: str, kind: str, meta: dict):  # noqa: ANN202
            if kind == "worker_patch":
                broken()
            usual(self, project, task, text, kind, meta)

        monkeypatch.setattr(DelegatedStepService, "_save", save)
    elif problem == "discovery":
        monkeypatch.setattr("app.inference.discovery.discover_inference_ecosystem", broken)
    else:
        monkeypatch.setattr(DelegatedStepService, "_save", broken)
    new = {"path": "src/helper.py", "old_text": "", "new_text": "def twice(a):\n    return 2 * a\n"}
    groq.edits = [new] if problem == "defect in a draft" else []
    log = install_fake_agent(agents, "copilot", [{"say": "Change src/calc.py: add sub."}, EDIT])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.shell.run_objective(FEATURE, agent="copilot", scope="src/")
    out = term.buffer.getvalue()
    assert "Changed: src/calc.py" in out, out
    assert len(read_log(log, "prompt")) == 2, "a plan and a change, as without free models"
    production_db.expire_all()
    states = {row.name: row.status for row in production_db.query(Task)}
    assert not {"RUNNING", "INTERRUPTED"} & set(states.values()), states
    assert plan_step(production_db, "map").status == "COMPLETED"
    assert "nobody thought of" not in out, "the details are in the log"
    # A busy provider is nothing unexpected. A defect is told, and the log says where it was.
    told = "unexpected problem" in " ".join(out.split())
    assert told is problem.startswith("defect"), out
    entries = (resolve_app_paths().logs_dir / "agentos.jsonl").read_text()
    assert ("in broken" in entries) is (problem != "busy judge")


def test_a_scope_pattern_is_not_a_file(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.memory.context_files import ContextFiles
    from app.memory.projector import Projector
    from app.services.project_service import ensure_project

    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:9")
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/run copilot --scope src/,README.md")
    project = ensure_project(production_db, repo)
    Projector(production_db, project).run(index_code=True)
    known = ContextFiles(production_db, project).read("ARCHITECTURE_MAP.md")[0]
    assert "src/calc.py" in known and "**" not in known, known
