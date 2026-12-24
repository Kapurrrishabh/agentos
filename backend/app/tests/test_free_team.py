# ruff: noqa: F811 - fixtures of other test files are used by name
"""One senior leads several free workers: who may change what, and how much a senior thinks."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import IntegrationProposal, Task
from app.routing.senior_pool import SeniorPool
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_orchestration import (  # noqa: F401
    AgentThatDelegates,
    SlowGroq,
    groq,
    keychain,
    plan_step,
)
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401

HELPER = {"path": "src/helper.py", "old_text": "", "new_text": "def twice(a):\n    return a * 2\n"}
JOB = {"title": "Write a helper", "description": "Write twice(a) in src/helper.py.",
       "make_change": True, "task_type": "implementation"}  # fmt: skip
FIX = "Fix the crash in subtraction in calc.py"


def lead(term: Terminal, mode: str = "AUTO_EDIT", scope: str = "src/") -> str:
    term.type(FIX)
    term.type(f"/permission {mode}")
    term.shell._run_on_free_layer = lambda _steps: set()  # This is about the senior's own team.
    return term.type(f"/run copilot --scope {scope}")


def test_the_work_of_a_free_worker_lands_in_the_folder_of_its_senior(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, production_engine,
    keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    groq.edits = [HELPER]
    agent = AgentThatDelegates(production_engine, monkeypatch, **JOB)
    log = install_fake_agent(agents, "copilot", [{"say": "The helper of the worker is right."}])
    out = lead(Terminal(production_db, repo))
    assert "Changed: src/helper.py" in out, out
    answer = agent.replies[0]["structuredContent"]
    assert answer["status"] == "done" and answer["files"] == ["src/helper.py"]
    assert "+def twice(a):" in answer["diff"] and "in your working folder now" in answer["note"]
    assert "+def twice(a):" in production_db.query(IntegrationProposal).one().diff_text
    assert not (repo / "src/helper.py").exists(), "nothing is merged without a yes"
    prompt, [server] = read_log(log, "prompt")[0], agent.servers[0]
    assert server["name"] in prompt and "You lead up to 3 free models" in prompt
    child = production_db.query(Task).filter_by(name="Write a helper").one()
    assert child.parent_task_id == plan_step(production_db, "fix").id


@pytest.mark.parametrize(
    ("scope", "edit", "why"),
    [
        ("tests/", HELPER, "may not be changed"),
        ("src/", {**HELPER, "path": "../../outside.py"}, "may not be changed"),
        ("src/", {**HELPER, "path": ".git/hooks/pre-commit"}, "may not be changed"),
        ("src/", {**HELPER, "path": ".env"}, "may not be changed"),
    ],
)
def test_a_worker_cannot_leave_the_scope_of_its_senior(
    scope: str, edit: dict, why: str, repo: Path, agents: Path, groq: SlowGroq,
    production_db: Session, production_engine, keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    groq.edits = [edit]
    agent = AgentThatDelegates(production_engine, monkeypatch, **JOB)
    install_fake_agent(agents, "copilot", [{"say": "I did nothing myself this time."}])
    out = lead(Terminal(production_db, repo), scope=scope)
    answer = agent.replies[0]["structuredContent"]
    assert answer["status"] == "not_done" and why in answer["reason"], answer
    assert "changed no files" in out and production_db.query(IntegrationProposal).count() == 0


def test_in_ask_mode_a_worker_only_shows_its_change(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, production_engine,
    keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The person wants to be asked about every change, and the server cannot ask."""
    groq.edits = [HELPER]
    agent = AgentThatDelegates(production_engine, monkeypatch, **JOB)
    install_fake_agent(agents, "copilot", [{"say": "I did nothing myself this time."}])
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    out = lead(Terminal(production_db, repo), mode="ASK")
    answer = agent.replies[0]["structuredContent"]
    assert "+def twice(a):" in answer["diff"] and "Nothing is changed yet" in answer["note"]
    assert "changed no files" in out and production_db.query(IntegrationProposal).count() == 0


def test_security_work_is_not_written_by_free_workers(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, production_engine,
    keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    groq.edits = [HELPER]
    agent = AgentThatDelegates(production_engine, monkeypatch, **JOB)
    log = install_fake_agent(agents, "copilot", [{"say": "Nothing to change here at all."}] * 6)
    term = Terminal(production_db, repo)
    term.type("Fix the SQL injection in the login of calc.py")
    term.type("/permission AUTO_EDIT")
    for _ in range(3):
        term.type("/run copilot --scope src/")
    assert all("make_change" not in prompt for prompt in read_log(log, "prompt"))
    notes = [reply["structuredContent"].get("note", "") for reply in agent.replies]
    assert not any("in your working folder now" in note for note in notes)


# -- only the server of the run itself ------------------------------------------------------


def _call(server: str = "agentos_workers_1a2b3c4d", tool: str = "delegate_subtask") -> dict:
    """A request as Antigravity 1.6.3 really sent it on 23 December 2026."""
    raw = {"Arguments": {"title": "t"}, "ServerName": server, "ToolName": tool}
    return {
        "toolCall": {
            "sessionUpdate": "tool_call", "toolCallId": "c", "name": "call_mcp_tool", "args": raw,
            "status": "pending", "kind": "execute", "title": f"MCP Tool {tool}", "rawInput": raw,
        },
        "options": [
            {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
            {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
        ],
    }  # fmt: skip


def test_antigravity_may_call_its_own_workers_and_no_other_tool(repo: Path) -> None:
    from app.providers.antigravity.adapter import _build_acp_permission_resolver
    from app.workforce.permissions import PermissionMode

    resolver = _build_acp_permission_resolver(
        PermissionMode.AUTO_EDIT,
        allowed_write_root=str(repo),
        owned_paths=["src/**"],
        upstream_resolver=None,
        read_root=str(repo),
        own_servers=frozenset({"agentos_workers_1a2b3c4d"}),
    )

    def answer(params: dict) -> str:
        return str(asyncio.run(resolver(params))["optionId"])

    assert answer(_call()) == "allow"
    twice = _call()
    twice["toolCall"]["args"] = {**twice["toolCall"]["rawInput"], "ServerName": "other"}
    more = _call()
    more["toolCall"]["rawInput"]["CommandLine"] = "rm -rf ."
    for params in (_call("agentos"), _call(tool="run_command"), twice, more):
        assert answer(params) == "deny", params


# -- how much a senior thinks ---------------------------------------------------------------


@pytest.mark.parametrize(("proposal", "level"), [(True, "low"), (False, "medium")])
def test_a_senior_thinks_as_much_as_the_step_needs(
    proposal: bool, level: str, repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    if proposal:
        groq.edits = [HELPER]
    log = install_fake_agent(agents, "copilot", [{"write": {"src/calc.py": "x = 1\n"}}])
    term = Terminal(production_db, repo)
    term.type(FIX)
    term.type("/permission AUTO_EDIT")
    term.type("/run")
    term.type("/run copilot --scope src/")
    assert read_log(log, "option") == [{"configId": "thought_level", "value": level}]


def test_security_gets_full_attention(repo: Path, agents: Path, production_db: Session) -> None:
    log = install_fake_agent(agents, "copilot", [{"say": "The cause is in calc.py: add."}] * 6)
    term = Terminal(production_db, repo)
    term.type("Fix the SQL injection in the login of calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot --scope src/")
    assert read_log(log, "prompt"), "it worked"
    assert read_log(log, "option") == [], "high is what the agent starts with"


@pytest.mark.parametrize(("turns", "level"), [(0, "medium"), (1, "medium"), (2, "high")])
def test_more_thought_only_after_two_tries(
    turns: int, level: str, repo: Path, agents: Path, production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """A correction of one line cost 162,000 tokens, because it always got the highest level."""
    from app.services.coding_run_service import CodingRunService

    log = install_fake_agent(agents, "copilot", [{"write": {"src/calc.py": "x = 1\n"}}])
    monkeypatch.setattr(CodingRunService, "_earlier_turns", lambda _self, _task: turns)
    term = Terminal(production_db, repo)
    term.shell._run_on_free_layer = lambda _steps: set()
    term.type(FIX)
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot --scope src/")
    levels = [option["value"] for option in read_log(log, "option")]
    assert (levels or ["high"]) == [level]


# -- an explanation has to show the code it is about ----------------------------------------


@pytest.mark.parametrize(
    ("quote", "accepted"),
    [
        ({"path": "src/calc.py", "code": "return   a + b"}, True),
        ({"path": "src/calc.py", "code": "return a - b"}, False),
        ({"path": "src/calc.py", "code": "return"}, False),
        ({"path": ".env", "code": "KEY=super-secret-value"}, False),
        ({"path": "../calc.py", "code": "return a + b"}, False),
        ("return a + b", False),
        (None, False),
    ],
)
def test_an_explanation_counts_only_with_a_real_quote(
    quote: object, accepted: bool, repo: Path, production_db: Session
) -> None:
    from app.delegation.quality import QualityCheckResult
    from app.delegation.service import DelegationService
    from app.services.project_service import ensure_project

    (repo / ".env").write_text("KEY=super-secret-value\n")
    reply = {"answer": "add adds; use a new name local_total.", "quotes": [quote] if quote else []}
    before = QualityCheckResult(passed=True, normalized_content="x", structured_output=reply)
    service = DelegationService(production_db)
    after = service._check_quotes(ensure_project(production_db, repo), before)
    assert after.passed is accepted and bool(after.issues) is not accepted


def test_a_suggested_name_is_no_invention_if_the_code_is_quoted() -> None:
    from app.delegation.quality import Grounding, grounding_issues

    files = [{"path": "src/calc.py", "excerpt": "def add(a, b):\n    return a + b\n"}]
    answer = "The add function returns the wrong sum. Compute `local_total` before returning it."
    strict = Grounding.from_files(files, ["src/calc.py"])
    quoted = Grounding.from_files(files, ["src/calc.py"], quotes_code=True)
    assert any("local_total" in issue for issue in grounding_issues(answer, "Fix add", strict))
    assert grounding_issues(answer, "Fix add", quoted) == []


def test_a_file_that_begins_with_a_dot_exists() -> None:
    """A good answer about a new project was refused because it named `.agentos.json`."""
    from app.delegation.quality import Grounding, grounding_issues

    files = [{"path": ".agentos.json", "excerpt": '{"verification": {"tests": "pytest"}}'}]
    grounding = Grounding.from_files(files, [".agentos.json", "ci/.flake.toml"], quotes_code=True)
    answer = "Only .agentos.json exists. It names the command that runs the tests, {}."
    assert grounding_issues(answer.format("and ci/.flake.toml"), "List risks", grounding) == []
    assert grounding_issues(answer.format("and other.json"), "List risks", grounding)


# -- the plan of a senior becomes jobs for several workers ----------------------------------

FEATURE = "Add a subtraction and a helper module to calc.py"
ADD = "def add(a, b):\n    return a + b\n"


def plan(*parts: dict) -> dict:
    return {"say": f"Change src/calc.py: add sub next to add.\n\nPARTS:\n{json.dumps(parts)}"}


def job(title: str, *files: str, after: tuple[str, ...] = ()) -> dict:
    text = f"Write {title}. As planned."
    return {"title": title, "files": list(files), "after": list(after), "job": text}


class Team(SlowGroq):
    """Each worker writes the file that its job names."""

    def __init__(self, contents: dict[str, str]) -> None:
        super().__init__("src/calc.py defines add, which returns the sum of both arguments.")
        self.jobs: list[str] = []
        self.contents = contents
        ask = self.chat.completions.with_raw_response.create

        async def create(**kwargs: object) -> object:
            asked = kwargs["messages"][-1]["content"]
            if '\\nWrite only: ' in asked:
                name = asked.split("\\nWrite only: ")[1].split("\\n")[0]
                self.jobs.append(asked)
                old = ADD if name == "src/calc.py" else ""
                text = self.contents.get(name)
                edits = [{"path": name, "old_text": old, "new_text": text}]
                reply = await ask(**kwargs)
                said = json.dumps({"summary": "The change.", "edits": edits})
                reply.parse().choices[0].message.content = said
                return reply
            return await ask(**kwargs)

        self.chat.completions.with_raw_response.create = create


@pytest.fixture
def team(groq: SlowGroq, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Team]:
    from app.inference.providers.groq.adapter import GroqInferenceProvider

    def start(**contents: str) -> Team:
        client = Team({name.replace("__", "/") + ".py": text for name, text in contents.items()})

        def adapters(*_args: object, **_kwargs: object) -> dict:
            return {"groq": GroqInferenceProvider(api_key="made-up", client=client)}

        monkeypatch.setattr("app.inference.discovery.build_default_inference_providers", adapters)
        return client

    return start


def build(term: Terminal) -> str:
    term.type("/permission AUTO_EDIT")
    term.shell.run_objective(FEATURE, agent="copilot", scope="src/,tests/")
    return term.buffer.getvalue()


def test_every_part_of_a_plan_gets_a_worker_of_its_own(
    repo: Path, agents: Path, team, production_db: Session, keychain: dict
) -> None:
    client = team(
        src__calc=FIXED, src__helper="def twice(a):\n    return a * 2\n",
        tests__test_helper="from src.helper import twice\n\n\ndef test_it():\n    twice(2)\n",
    )  # fmt: skip
    parts = (
        job("Subtraction", "src/calc.py"),
        job("Helper", "src/helper.py"),
        job("Tests", "tests/test_helper.py", after=("Helper",)),
    )
    log = install_fake_agent(agents, "copilot", [plan(*parts), {"say": "All of it is right."}])
    out = build(Terminal(production_db, repo))
    changed = "src/calc.py, src/helper.py, tests/test_helper.py"
    assert f"changed {changed}. copilot reviews it" in " ".join(out.split()), out
    assert client.most == 2, "parts that do not wait for each other run at the same time"
    tests = next(asked for asked in client.jobs if "Write Tests." in asked)
    assert "def twice(a):" in tests, "a worker sees the files that it has to work with"
    planning, review = read_log(log, "prompt")[:2]
    assert "divide the work among free models" in planning
    assert "Parts for free models:" in out and '"job"' not in out, "a person sees a list"
    assert "+def twice(a):" in review and '"job"' not in review, "the jobs are done"
    diff = production_db.query(IntegrationProposal).one().diff_text
    assert "+def sub" in diff and "+def twice" in diff and "+def test_it" in diff
    building = plan_step(production_db, "impl")
    children = production_db.query(Task).filter_by(parent_task_id=building.id)
    assert sorted(child.name.rsplit(": ", 1)[-1] for child in children) == [
        "Helper", "Subtraction", "Tests",
    ]  # fmt: skip


def test_a_part_that_no_worker_can_do_is_left_to_the_senior(
    repo: Path, agents: Path, team, production_db: Session, keychain: dict
) -> None:
    team(src__calc=FIXED, src__helper="def twice(a:\n")  # The second one never parses.
    parts = (job("Subtraction", "src/calc.py"), job("Helper", "src/helper.py"))
    log = install_fake_agent(agents, "copilot", [plan(*parts), {"say": "All of it is right."}])
    out = build(Terminal(production_db, repo))
    assert "Not done by a free model: Helper" in out, out
    review = read_log(log, "prompt")[1]
    assert "Helper" in review.partition("[Still missing.")[2].partition(">>>")[0]
    assert "+def sub" in review
    assert "src/helper.py" not in production_db.query(IntegrationProposal).one().changed_files_json


@pytest.mark.parametrize(
    "text",
    [
        "PARTS: none",
        'PARTS:\n[{"title": "A"}]',
        "PARTS:\n[broken",
        # Two workers would undo each other's work.
        f"PARTS:\n{json.dumps([job('One', 'a.py'), job('Two', 'a.py')])}",
        f"PARTS:\n{json.dumps([job('Same', 'a.py'), job('Same', 'b.py')])}",
        f"PARTS:\n{json.dumps([job(str(n), f'{n}.py') for n in range(9)])}",
        "A plan without any parts.",
    ],
)
def test_a_plan_that_cannot_be_divided_is_kept_whole(text: str) -> None:
    from app.orchestration.parts import read_parts, without_parts

    assert read_parts(f"The plan.\n{text}") == []
    assert without_parts(f"The plan.\n{text}") == f"The plan.\n{text}"


def test_parts_wait_only_for_what_they_need() -> None:
    from app.orchestration.parts import in_waves, read_parts, without_parts

    text = "\n".join(
        [
            "Plan. PARTS are explained below.",
            "**PARTS:**",
            "```json",
            json.dumps(
                [
                    job("Tests", "t.py", after=("Code", "Unknown")),
                    job("Code", "c.py"),
                    job("Docs", "d.md"),
                ]
            ),
            "```",
            "SECURITY: none",
        ]
    )
    waves = in_waves(read_parts(text))
    assert [[part.title for part in wave] for wave in waves] == [["Code", "Docs"], ["Tests"]]
    assert without_parts(text) == "Plan. PARTS are explained below."
    circle = [job("A", "a.py", after=("B",)), job("B", "b.py", after=("A",))]
    assert len(in_waves(read_parts(f"PARTS:\n{json.dumps(circle)}"))) == 1


# -- several seniors share the work ---------------------------------------------------------


def test_an_agent_that_cannot_write_plans_and_the_others_keep_their_quota(
    repo: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex only reads. It had a full quota while Antigravity spent its own on planning."""
    term = Terminal(production_db, repo)
    term.type("/plan Add a subtraction function to calc.py")
    seniors = ["antigravity", "codex", "copilot"]
    choose = term.shell.orchestrator.choose_senior
    design, build = plan_step(production_db, "design"), plan_step(production_db, "impl")
    assert choose(design, seniors).selected.provider_type == "codex"
    # Also after it did more than the others today. Changes go to those that can make them.
    busy = {"codex": 3}
    monkeypatch.setattr(SeniorPool, "recent_turns", lambda _self, agent: busy.get(agent, 0))
    assert choose(design, seniors).selected.provider_type == "codex"
    assert choose(build, seniors).selected.provider_type in {"antigravity", "copilot"}


def test_a_part_waits_for_the_next_minute_of_a_free_plan(
    repo: Path, agents: Path, team, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """All providers were at their limit per minute, and a senior wrote 200 lines instead."""
    from app.tests.test_orchestration import Busy

    client = team(src__calc=FIXED, src__helper="def twice(a):\n    return a * 2\n")
    answer, tries = client.chat.completions.with_raw_response.create, []

    async def create(**kwargs: object) -> object:
        if "Write only: src/helper.py" in kwargs["messages"][-1]["content"]:
            tries.append(kwargs["model"])
            if len(tries) <= 2:
                raise Busy("429 rate limit reached, tokens per minute")
        return await answer(**kwargs)

    client.chat.completions.with_raw_response.create = create
    monkeypatch.setattr("app.services.delegated_step_service.NEXT_MINUTE", 0.01)
    monkeypatch.setattr("app.inference.rate_limiter.RateLimiter.cooldown_until", lambda *_a: None)
    parts = (job("Subtraction", "src/calc.py"), job("Helper", "src/helper.py"))
    install_fake_agent(agents, "copilot", [plan(*parts), {"say": "All of it is right."}])
    out = build(Terminal(production_db, repo))
    assert "Not done by a free model" not in out and len(tries) == 3, (tries, out)
    assert "+def twice" in production_db.query(IntegrationProposal).one().diff_text


def test_one_hint_in_two_forms_is_no_security_work() -> None:
    from app.orchestration.intent import security_signals

    assert security_signals("Write cli.py. Validate the input and call validation.py.") == ()
    assert security_signals("Validate the session and sanitize the input.")
    assert security_signals("Store the password safely.")


# -- what everyone knows before writing -----------------------------------------------------


def test_the_checks_are_known_before_the_tests_are_written(
    repo: Path, agents: Path, team, production_db: Session, keychain: dict
) -> None:
    """Tests that needed the installed program failed, and the repair cost 162,000 tokens."""
    checks = {"verification": {"tests": "python3 -m unittest discover -s tests"}}
    (repo / ".agentos.json").write_text(json.dumps(checks))
    git(repo, "add", ".agentos.json")
    git(repo, "commit", "-qm", "checks")
    client = team(src__calc=FIXED, tests__test_sub="import unittest\n")
    parts = (job("Subtraction", "src/calc.py"), job("Tests", "tests/test_sub.py"))
    log = install_fake_agent(agents, "copilot", [plan(*parts), {"say": "All of it is right."}])
    build(Terminal(production_db, repo))
    note = "python3 -m unittest discover -s tests"
    assert all(note in prompt for prompt in read_log(log, "prompt")[:2])
    tests = [asked for asked in client.jobs if "Write Tests." in asked]
    code = [asked for asked in client.jobs if "Write Subtraction." in asked]
    assert note in tests[0] and "nothing is installed" in tests[0]
    assert "nothing is installed" not in code[0], "it costs room there and helps nobody"


# -- corrections go down the tree as well ---------------------------------------------------


def test_a_free_worker_repairs_what_was_not_accepted(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    broken = {"path": "src/calc.py", "old_text": ADD, "new_text": FIXED.replace("a - b", "b - a")}
    groq.edits = [broken]
    log = install_fake_agent(agents, "copilot", [{"say": "It is right."}, {"say": "Now it is."}])
    term = Terminal(production_db, repo)
    term.type(FIX)
    term.type("/permission AUTO_EDIT")
    term.type("/run")
    term.type("/run copilot --scope src/")
    first = production_db.query(IntegrationProposal).one()
    term.type(f"/deny {first.id[:8]} sub has its arguments the wrong way round")
    step = plan_step(production_db, "fix")
    term.type(f"/resume {step.id[:8]}")

    groq.edits = [{"path": "src/calc.py", "old_text": "return b - a", "new_text": "return a - b"}]
    before = len(groq.sent)
    out = term.type(f"/run copilot {step.id[:8]}")
    assert "changed src/calc.py. copilot reviews it" in " ".join(out.split()), out
    asked = "".join(str(sent["messages"]) for sent in groq.sent[before:])
    assert "wrong way round" in asked, "it knows what was said"
    assert "return b - a" in asked, "and sees the file as it is in the worktree"
    review = read_log(log, "prompt")[-1]
    assert "+    return a - b" in review and "wrong way round" in review
    assert read_log(log, "option")[-1]["value"] == "medium"
    newest = (
        production_db.query(IntegrationProposal)
        .order_by(IntegrationProposal.created_at.desc())
        .first()
    )
    assert "+    return a - b" in newest.diff_text and "b - a" not in newest.diff_text


def test_jobs_of_a_run_end_with_it(repo: Path, agents: Path, production_db: Session) -> None:
    from app.services.coding_run_service import CodingRunService

    install_fake_agent(agents, "copilot", [{"say": "Plan."}])
    term = Terminal(production_db, repo)
    term.type(FIX)
    step = plan_step(production_db, "fix")
    job_row = Task(
        project_id=step.project_id, parent_task_id=step.id, name="A job", description="d",
        role_required="code_generation", status="RUNNING",
    )  # fmt: skip
    production_db.add(job_row)
    production_db.commit()
    service = object.__new__(CodingRunService)
    service.db = production_db
    service._end_jobs(step)
    assert job_row.status == "FAILED" and "has ended" in job_row.error_message


def test_an_architect_without_tools_divides_the_work_too(
    repo: Path, agents: Path, team, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Codex cannot reach free models itself, so nobody asked it for parts."""
    monkeypatch.setattr(
        "app.providers.copilot.adapter.CopilotACPProvider.accepts_mcp_servers", False
    )
    client = team(src__calc=FIXED, src__helper="def twice(a):\n    return a * 2\n")
    parts = (job("Subtraction", "src/calc.py"), job("Helper", "src/helper.py"))
    log = install_fake_agent(agents, "copilot", [plan(*parts), {"say": "All of it is right."}])
    build(Terminal(production_db, repo))
    assert "divide the work among free models" in read_log(log, "prompt")[0]
    assert len(client.jobs) == 2
