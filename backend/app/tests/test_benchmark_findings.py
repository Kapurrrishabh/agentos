# ruff: noqa: F811 - fixtures of other test files are used by name
"""What the first benchmark runs with real models brought to light."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.database.models import Artifact, IntegrationProposal, ProviderTurn, Task
from app.inference.providers.gemini.adapter import GeminiInferenceProvider
from app.orchestration.intent import is_small_talk
from app.providers.api_senior.adapter import MAX_TOGETHER, read_reply
from app.routing.metrics import ASKING, ModelMetricsCollector
from app.routing.senior_pool import SeniorPool
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_api_seniors import (  # noqa: F401
    DONE,
    EDIT_CALC,
    FIX,
    NAME,
    READ,
    no_free_steps,
    said,
    senior,
)
from app.tests.test_live_findings import QUOTA
from app.tests.test_ordinary_projects import EDIT
from app.tests.test_workflow_end_to_end import Terminal, agents, git, repo  # noqa: F401
from app.tools.workers import as_look_up


def outside(path: Path) -> dict:
    """Copilot mistyped a long path, so it asked for a file outside of its folder."""
    place = [{"path": str(path)}]
    return {"toolCall": {"title": f"Viewing {path}", "kind": "read", "locations": place}}


def lines(*actions: dict) -> str:
    return "\n".join(json.dumps(action) for action in actions)


# -- a refusal does not end the work --------------------------------------------------------


@pytest.mark.parametrize(
    ("agent", "stop"),
    [("copilot", "cancelled"), ("copilot", "end_turn"), ("antigravity", ""), ("antigravity", "x")],
)
def test_an_agent_goes_on_after_a_refused_request(
    agent: str, stop: str, repo: Path, agents: Path, tmp_path: Path, production_db: Session
) -> None:
    ask = {"ask": [outside(tmp_path / "elsewhere.py")], "gives_up": stop or "end_turn"}
    ask["silent"] = agent == "antigravity"  # It ends without a word.
    program = "agy" if agent == "antigravity" else agent
    log = install_fake_agent(agents, program, [ask, EDIT])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    out = said(term, f"/run {agent} --scope src/")
    change = production_db.query(IntegrationProposal).one()
    assert change.status == "READY_FOR_REVIEW", out
    first, second = read_log(log, "prompt")
    assert "refused" in second and "elsewhere.py" in second and first not in second
    assert [entry["optionId"] for entry in read_log(log, "answer")] == ["no"]
    usage = production_db.query(ProviderTurn).one().usage_json["tokens"]
    assert usage["total_tokens"] == 2000, "both parts of the turn are counted"


def test_copilot_is_not_asked_for_ever(
    repo: Path, agents: Path, tmp_path: Path, production_db: Session
) -> None:
    ask = {"ask": [outside(tmp_path / "elsewhere.py")], "gives_up": "cancelled"}
    log = install_fake_agent(agents, "copilot", [ask] * 9)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    said(term, "/run copilot --scope src/")
    assert len(read_log(log, "prompt")) == 4
    assert production_db.query(IntegrationProposal).count() == 0


def _antigravity(name: str, kind: str, root: Path, **raw: object) -> dict:
    """A request as Antigravity 1.6.1 really sent it on 23 December 2026."""
    path = str(root / "src" / "calc.py")
    raw = {key: path if value == "PATH" else value for key, value in raw.items()}
    tool = {
        "sessionUpdate": "tool_call", "toolCallId": "call_1", "name": name, "args": raw,
        "status": "pending", "kind": kind, "title": "File calc.py", "rawInput": raw,
    }  # fmt: skip
    if kind == "edit":
        tool["locations"] = [{"path": path}]
        tool["content"] = [
            {"type": "diff", "path": path, "newText": edit.get("Replacement", edit.get("Content"))}
            | ({"oldText": edit["Target"]} if "Target" in edit else {})
            for edit in raw.get("Edits", [raw])
        ]
    options = [
        {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
        {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
    ]
    return {"sessionId": "s", "toolCall": tool, "options": options}


def _decide(params: dict, root: Path, asked: list[dict] | None = None) -> str:
    from app.providers.antigravity.adapter import _build_acp_permission_resolver
    from app.workforce.permissions import PermissionMode

    async def person(request: dict) -> dict:
        assert asked is not None, "nobody is there to ask"
        asked.append(request)
        return {"outcome": "selected", "optionId": "deny"}

    resolver = _build_acp_permission_resolver(
        PermissionMode.AUTO_EDIT,
        allowed_write_root=str(root),
        owned_paths=["src/**"],
        upstream_resolver=person if asked is not None else None,
        read_root=str(root),
    )
    return str(asyncio.run(resolver(params))["optionId"])


def test_antigravity_may_change_the_files_of_its_task(repo: Path) -> None:
    edit = _antigravity("edit_file", "edit", repo, Path="PATH", Target="a - b", Replacement="a + b")
    write = _antigravity("write_file", "edit", repo, Path="PATH", Content="x = 1\n")
    assert _decide(edit, repo) == "allow" and _decide(write, repo) == "allow"
    places = [{"Target": "a", "Replacement": "b"}, {"Target": "c", "Replacement": "d"}]
    several = _antigravity("edit_file", "edit", repo, Path="PATH", Edits=places)
    assert _decide(several, repo) == "allow"
    # The list that it shows has to be the list that it will do.
    several["toolCall"]["content"].pop()
    assert _decide(several, repo) == "deny"
    more = [*places, {"Target": "e", "Replacement": "f", "Path": "/etc/hosts"}]
    assert _decide(_antigravity("edit_file", "edit", repo, Path="PATH", Edits=more), repo) == "deny"


def test_a_request_that_differs_is_still_refused(repo: Path, tmp_path: Path) -> None:
    def edit(**raw: object) -> dict:
        words = {"Path": "PATH", "Target": "a - b", "Replacement": "a + b", **raw}
        return _antigravity("edit_file", "edit", repo, **words)

    outside = edit(Path=str(tmp_path / "other.py"))
    outside["toolCall"]["content"][0]["path"] = str(tmp_path / "other.py")
    more = edit(Destination=str(tmp_path / "other.py"))
    twice = edit()
    twice["toolCall"]["args"] = {**twice["toolCall"]["rawInput"], "Path": "/etc/hosts"}
    shown = edit()
    shown["toolCall"]["content"][0]["newText"] = "something harmless"
    renamed = edit()
    renamed["toolCall"]["name"] = "move_file"
    unlike = [outside, more, twice, shown, renamed, edit(Target=["a"])]
    assert [_decide(params, repo) for params in unlike] == ["deny"] * len(unlike)


def test_a_command_of_antigravity_is_shown_whole_to_a_person(repo: Path) -> None:
    from app.services.coding_run_service import describe_request

    command = "python3 -c 'print(1)' && rm -rf build"
    params = _antigravity(
        "run_command", "execute", repo, CommandLine=command, WaitMsBeforeAsync=5000,
        toolSummary="Check Python version",
    )  # fmt: skip
    asked: list[dict] = []
    assert _decide(params, repo, asked) == "deny" and _decide(params, repo) == "deny"
    question = describe_request(asked[0]["toolCall"], asked[0])
    assert command in question and "Check Python version" in question


def _edit_request(
    folder: Path, edits: list[tuple[str, str]], file: str = "src/calc.py", **more: object
) -> dict:
    path = f"{folder}/{file}"
    raw = {"path": path, "edits": [{"old_text": a, "new_text": b} for a, b in edits]}
    shown = [{"type": "diff", "path": path, "oldText": a, "newText": b} for a, b in edits]
    tool = {"kind": "edit", "title": "File calc.py", "rawInput": raw, "content": shown}
    return {**tool, "locations": [{"path": path}], **more}


def test_an_edit_is_shown_as_removed_and_added_lines(repo: Path) -> None:
    """In ASK mode, every edit was shown as two rows of raw data with escaped line ends."""
    from app.services.coding_run_service import describe_request

    edits = [("a = 1\nb = 2\n-- x", "a = 1\nb = 3"), ("c = 3", "c = 4")]
    rows = describe_request(_edit_request(repo, edits), folder=str(repo)).splitlines()
    assert "  file: src/calc.py" in rows
    start = rows.index("  change:") + 1
    assert rows[start : start + 8] == [
        "    |  a = 1", "    | -b = 2", "    | --- x", "    | +b = 3",
        "    | ...", "    | -c = 3", "    | +c = 4", "  type of action: edit",
    ]  # fmt: skip
    assert not any("old_text" in row or "\\n" in row for row in rows)
    deep = [("", f"{' ' * 12}x = 1{' ' * 90}import os\n{' ' * 60}y = 2")]
    named = _edit_request(repo, deep, "src/new.py", name="edit_file")
    question = describe_request(named, folder=str(repo))
    assert f"| +{' ' * 12}x = 1[90 spaces]import os" in question and "edit_file" not in question
    assert f"| +{' ' * 40}[20 spaces]y = 2" in question


@pytest.mark.parametrize(
    "more",
    [
        {"rawInput": {"path": "src/calc.py", "edits": [{"new_text": "something else"}]}},
        {"locations": [{"path": "/etc/hosts"}]},
        {"content": [{"type": "diff", "path": "a", "newText": "x", "_meta": "more"}]},
        {"_meta": {"also": "deletes the folder"}},
        # The same new text, but for a second file, or as the whole of the file.
        {"rawInput": {"path": "{file}", "changes": {"src/other.py": "a = 2"}}},
        {"rawInput": {"path": "{file}", "old_text": "all of the file", "new_text": "a = 2"}},
        {"rawInput": {"path": "{file}", "content": "a = 2"}},
        {"rawInput": {"path": "{file}", "old_text": "a = 1", "new_text": "a = 2", "all": True}},
    ],
)
def test_nothing_is_left_out_of_an_edit(repo: Path, more: dict) -> None:
    from app.services.coding_run_service import describe_request

    file = f"{repo}/src/calc.py"
    more = json.loads(json.dumps(more).replace("{file}", file))
    question = describe_request(_edit_request(repo, [("a = 1", "a = 2")], **more), folder=str(repo))
    (value,) = more.values()
    words = json.dumps(value)
    told = ("something else", "/etc/hosts", "more", "deletes the folder", "src/other.py")
    for word in (*told, "all of the file", '"all"', "content"):
        assert word not in words or word.strip('"') in question, question


def test_new_text_for_a_file_that_exists_is_not_called_an_addition(repo: Path) -> None:
    """The agent says that there was nothing before. The person has to hear that there was."""
    from app.services.coding_run_service import describe_request

    question = describe_request(_edit_request(repo, [("", "a = 2")]), folder=str(repo))
    assert "  change:" not in question.splitlines() and "old_text" in question


def _quota(agents: Path, share: float, renewed: str) -> None:
    bucket = {"id": "weekly", "remaining_fraction": share, "reset_time": renewed}
    told = {"command": {"data": {"groups": [{"name": "Models", "buckets": [bucket]}]}}}
    plan = agents / "agy-plan.json"
    plan.write_text(json.dumps({**json.loads(plan.read_text()), "usage": told}))


def test_a_fresh_quota_is_noticed_without_a_turn(
    repo: Path, agents: Path, production_db: Session
) -> None:
    """The person signed in with another account, but AgentOS waited for the old one."""
    pool = SeniorPool(production_db)
    log = install_fake_agent(agents, "agy", [{"say": QUOTA}, {"say": "It adds both numbers."}])
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    term.type("/run")
    assert pool.unavailable_until("antigravity") is not None
    renewed = datetime.now(UTC) + timedelta(days=5)
    _quota(agents, 0.0, renewed.isoformat())
    assert "ALL_AGENTS_UNAVAILABLE" in said(Terminal(production_db, repo), "/run")
    until = pool.unavailable_until("antigravity")
    assert until and abs(until - renewed) < timedelta(minutes=1), "the time it names is better"
    assert len(read_log(log, "prompt")) == 1

    _quota(agents, 1.0, renewed.isoformat())
    out = said(Terminal(production_db, repo), "/run")
    assert "100% of its quota left" in out and "It adds both numbers." in out, out


@pytest.mark.parametrize("told", ["?", {"command": {}}, {"command": {"data": {"groups": []}}}])
def test_an_unreadable_quota_changes_nothing(
    told: object, repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "agy", [{"say": QUOTA}])
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    term.type("/run")
    pool = SeniorPool(production_db)
    until = pool.mark_unavailable("antigravity", "quota", wait=timedelta(days=3))
    plan = agents / "agy-plan.json"
    plan.write_text(json.dumps({**json.loads(plan.read_text()), "usage": told}))
    assert "ALL_AGENTS_UNAVAILABLE" in said(Terminal(production_db, repo), "/run")
    assert pool.unavailable_until("antigravity") == until


def test_the_fuller_window_of_codex_counts() -> None:
    from app.providers.codex.adapter import _RateLimits

    def left(primary: dict | None, secondary: dict | None = None) -> object:
        limits = {"primary": primary, "secondary": secondary, "planType": "free"}
        return _RateLimits.model_validate({"rateLimits": limits, "accountId": "x"}).left()

    assert left({"usedPercent": 0, "windowDurationMins": 43200, "resetsAt": 1800627797}) == (
        1.0,
        datetime.fromtimestamp(1800627797, UTC),
    )
    assert left({"usedPercent": 10}, {"usedPercent": 100}) == (0.0, None)
    assert left({"usedPercent": 140}) == (0.0, None) and left(None) is None


# -- one request can hold several actions ---------------------------------------------------


def test_an_api_senior_reads_and_changes_with_few_requests(
    repo: Path, senior, production_db: Session
) -> None:
    client = senior(
        lines(READ, {"action": "list", "path": "."}, {"action": "search", "query": "add"}),
        lines(EDIT_CALC, DONE),
    )
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    out = said(term, f"/run {NAME} --scope src/")
    assert "+def sub" in production_db.query(IntegrationProposal).one().diff_text, out
    assert len(client.sent) == 2
    results = client.sent[1]["messages"][-1]["content"]
    assert "def add" in results and "src" in results


def test_nothing_is_finished_after_a_change_that_failed(
    repo: Path, senior, production_db: Session
) -> None:
    wrong = {**EDIT_CALC, "old_text": "this text is not in the file"}
    client = senior(READ, lines(EDIT_CALC, wrong, DONE), DONE)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    said(term, f"/run {NAME} --scope src/")
    told = client.sent[2]["messages"][-1]["content"]
    assert "Changed" in told and "Not possible" in told and "not carried out" in told
    assert "+def sub" in production_db.query(IntegrationProposal).one().diff_text


def test_quoted_actions_are_not_carried_out() -> None:
    edit = {"action": "edit", "path": "a.py", "old_text": "a", "new_text": "b"}
    assert read_reply(f"I would send this:\n{lines(edit, edit)}")[0] == []
    assert read_reply(lines({"note": "an example follows"}, edit))[0] == []
    many, remark = read_reply(lines(*[{"action": "list", "path": "."}] * (MAX_TOGETHER + 2)))
    assert len(many) == MAX_TOGETHER and str(MAX_TOGETHER) in remark
    finish = {"action": "finish", "answer": "Done."}
    assert [item.action for item in read_reply(lines(finish, edit))[0]] == ["finish"]


# -- tools that a model only knows from its training ----------------------------------------


@pytest.mark.parametrize(
    ("name", "arguments", "meant"),
    [
        ("repo_browser.search", {"path": "", "query": "add", "max_results": 20},
         {"tool_name": "search_code", "arguments": {"query": "add"}}),
        ("repo_browser.open_file", {"path": "src/calc.py", "line_start": 1},
         {"tool_name": "read_file", "arguments": {"path": "src/calc.py"}}),
        ("repo_browser.print_tree", {"path": "", "depth": 2},
         {"tool_name": "list_directory", "arguments": {"path": "."}}),
        ("container.exec", {"cmd": ["rm", "-rf", "/"]}, None),
        ("apply_patch", {"patch": "x"}, None),
        ("read_file", {"path": 3}, None),
    ],
)  # fmt: skip
def test_only_reading_is_understood(name: str, arguments: dict, meant: dict | None) -> None:
    assert as_look_up(name, arguments) == meant


def test_groq_names_the_tool_in_its_error() -> None:
    from app.inference.providers.groq.adapter import _unasked_tool_call

    def error(code: str, text: str) -> Exception:
        exc = Exception("400")
        exc.body = {"error": {"code": code, "failed_generation": text}}  # type: ignore[attr-defined]
        return exc

    wanted = '{"name": "repo_browser.search", "arguments": {"query": "daily_totals"}}'
    call = _unasked_tool_call(error("tool_use_failed", wanted))
    assert call is not None and call.arguments == {"query": "daily_totals"}
    for other in (
        error("json_validate_failed", wanted),
        error("tool_use_failed", "["),
        Exception(),
    ):
        assert _unasked_tool_call(other) is None
    assert _unasked_tool_call(error("tool_use_failed", '["a"]')) is None


# -- fair verdicts, closed connections, greetings -------------------------------------------


def test_verdicts_from_before_a_repair_do_not_count(production_db: Session, repo: Path) -> None:
    from app.services.project_service import ensure_project

    project = ensure_project(production_db, repo)
    for asking in (None, ASKING - 1, ASKING):
        for _ in range(4):
            answer = {"provider_type": "groq", "model_id": "m", "passed": asking == ASKING}
            meta = {"task_type": "code_explanation", "answers": [answer], "asking": asking}
            production_db.add(
                Artifact(
                    project_id=project.id, artifact_type="delegation_result", metadata_json=meta
                )
            )
    production_db.commit()
    stats = ModelMetricsCollector(production_db).stats_for("groq", "m", "code_explanation")
    assert (stats.task_samples, stats.task_pass_rate) == (4, 1.0)


def test_the_gemini_connection_is_closed_in_its_own_loop() -> None:
    closed: list[str] = []

    async def aclose() -> None:
        closed.append("async")

    client = SimpleNamespace(
        aio=SimpleNamespace(aclose=aclose), close=lambda: closed.append("sync")
    )
    asyncio.run(GeminiInferenceProvider(api_key="made-up", client=client).close())
    assert closed == ["async", "sync"]
    asyncio.run(GeminiInferenceProvider(api_key="made-up", client=object()).close())


@pytest.mark.parametrize(
    "text", ["hows the day?", "Hi there!", "thanks a lot", "Hello, how are you?"]
)
def test_a_greeting_costs_nothing(
    text: str, repo: Path, agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [{"say": "Fine."}])
    term = Terminal(production_db, repo)
    assert "I work on whatever is in this folder" in said(term, text)
    assert term.shell.run_objective(text) == 0 if hasattr(term, "shell") else True
    assert production_db.query(Task).count() == 0 and not log.exists()


@pytest.mark.parametrize(
    "text",
    ["Hi, fix calc.py", "How is the day computed?", "What's up with add()?", "hey", ""],
)
def test_real_requests_are_no_small_talk(text: str) -> None:
    assert is_small_talk(text) is (text == "hey")


# -- changes that free models propose -------------------------------------------------------

CODE = "def total(items):\n    # a well-known sum\n    result = 0\n    for item in items:\n        result += item\n    return result\n"  # noqa: E501


def _patched(root: Path, *edits: tuple[str, str, str], scope: tuple[str, ...] = ("src/**",)) -> str:
    from app.delegation.patch import apply_patch, read_patch

    rows = [{"path": p, "old_text": old, "new_text": new} for p, old, new in edits]
    proposal = read_patch({"summary": "s", "edits": rows})
    assert proposal is not None
    apply_patch(root, proposal, scope)
    return (root / edits[0][0]).read_text()


def test_a_change_is_found_in_spite_of_lookalikes(repo: Path) -> None:
    (repo / "src" / "sum.py").write_text(CODE)
    other_signs = "# a well\u2011known sum\nresult\u00a0= 0  "
    text = _patched(repo, ("src/sum.py", other_signs, "# the sum\nresult = 1"))
    assert text == CODE.replace("# a well-known sum", "# the sum").replace(
        "result = 0", "result = 1"
    )


@pytest.mark.parametrize(
    ("path", "old", "new", "why"),
    [
        ("src/sum.py", "result = 7", "result = 8", "occurs 0 times"),
        ("src/sum.py", "item", "thing", "occurs"),
        ("src/sum.py", "", "x = 1", "exists"),
        ("src/sum.py", "    return result", "    return (result", "broken"),
        ("tests/new.py", "", "x = 1", "may not be changed"),
        ("../outside.py", "", "x = 1", "may not be changed"),
        (".git/hooks/pre-commit", "", "echo", "may not be changed"),
        (".env", "", "KEY=1", "may not be changed"),
        # The same words, but nested differently, are other code.
        ("src/sum.py", "for item in items:\nresult += item", "pass", "occurs 0 times"),
    ],
)
def test_a_change_that_does_not_fit_changes_nothing(
    path: str, old: str, new: str, why: str, repo: Path
) -> None:
    from app.delegation.patch import PatchError

    (repo / "src" / "sum.py").write_text(CODE)
    before = git(repo, "status", "--porcelain")
    with pytest.raises(PatchError, match=why):
        _patched(repo, ("src/new.py", "", "y = 2"), (path, old, new))
    assert (repo / "src" / "sum.py").read_text() == CODE
    assert not (repo / "src" / "new.py").exists(), "all or nothing"
    assert git(repo, "status", "--porcelain") == before


def test_several_changes_and_new_files_are_applied_together(repo: Path) -> None:
    (repo / "src" / "sum.py").write_text(CODE)
    text = _patched(
        repo,
        ("src/sum.py", "    result = 0", "    result = 1"),
        ("src/sum.py", "    return result", "    return result + 1"),
        ("src/deep/new.py", "", "y = 2"),
    )
    assert "result = 1" in text and "return result + 1" in text
    assert (repo / "src/deep/new.py").read_text() == "y = 2\n"


def test_a_change_without_effect_is_no_change(repo: Path) -> None:
    from app.delegation.patch import patch_issues

    (repo / "src" / "sum.py").write_text(CODE)
    same = {"path": "src/sum.py", "old_text": "    result = 0", "new_text": "    result = 0"}
    assert patch_issues(repo, {"edits": [same]}) == ["The patch changes nothing."]
    assert "edits" in patch_issues(repo, {"summary": "I ran the tests."})[0]


def test_a_ready_change_is_not_called_failed(
    repo: Path, agents: Path, production_db: Session
) -> None:
    """The checks had not even run, but the terminal said CHECKS_FAILED and the command failed."""
    checks = {"verification": {"tests": "python3 -m unittest discover -s tests"}}
    (repo / ".agentos.json").write_text(json.dumps(checks))
    git(repo, "add", ".agentos.json")
    git(repo, "commit", "-qm", "checks")
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    code = term.shell.run_objective(FIX, agent="copilot", scope="src/")
    out = " ".join(term.buffer.getvalue().split())
    assert "is made. Its checks wait for your permission" in out, out
    assert code == 1, "a script must see that the checks have not passed"
    assert "FAILED" not in out and "After fixing it" not in out


def test_a_small_file_can_be_written_anew_if_all_of_it_was_shown(repo: Path) -> None:
    from app.delegation.patch import apply_patch, patch_issues, read_patch, with_exact_text

    (repo / "src" / "sum.py").write_text(CODE)
    anew = {"edits": [{"path": "src/sum.py", "old_text": "", "new_text": "total = sum\n"}]}
    assert "exists" in patch_issues(repo, with_exact_text(anew, {}))[0], "it saw only a part"
    whole = read_patch(with_exact_text(anew, {"src/sum.py": CODE}))
    assert whole is not None
    apply_patch(repo, whole, ("src/**",))
    assert (repo / "src" / "sum.py").read_text() == "total = sum\n"


def test_more_tests_can_be_added_to_a_long_file(repo: Path) -> None:
    """Three models in a row solved the task and failed at copying the end of the test file."""
    from app.delegation.patch import apply_patch, patch_issues, read_patch

    (repo / "src" / "sum.py").write_text(CODE)
    more = {"path": "src/sum.py", "new_text": "def mean(x):\n    return 0", "add_to_end": True}
    new = {"path": "src/new.py", "new_text": "y = 2", "add_to_end": True}
    proposal = read_patch({"edits": [more, new]})
    assert proposal is not None and patch_issues(repo, {"edits": [more, new]}) == []
    apply_patch(repo, proposal, ("src/**",))
    assert (repo / "src/sum.py").read_text() == f"{CODE}\n\ndef mean(x):\n    return 0\n"
    assert (repo / "src/new.py").read_text() == "y = 2\n"
    broken = {**more, "new_text": "def mean(x:"}
    assert "would be broken" in patch_issues(repo, {"edits": [broken]})[0]


def test_an_answer_names_files_as_the_person_knows_them(
    repo: Path, agents: Path, production_db: Session
) -> None:
    said = "See [calc.py](file://{cwd}/src/calc.py) and {cwd}/README.md."
    install_fake_agent(agents, "copilot", [{"say": said, "write": {"src/calc.py": "x = 1\n"}}])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    out = term.type("/run copilot --scope src/")
    assert "src/calc.py" in out and "README.md." in out
    assert "worktrees" not in out.partition("See")[2].partition("Changed")[0], out


def test_a_person_sees_the_parts_of_a_plan_as_a_list() -> None:
    """The terminal printed the job descriptions for the workers as raw data."""
    from app.orchestration.parts import with_readable_parts

    parts = [{"title": "The store", "files": ["src/a.py", "src/b.py"], "job": "Write it [all]."}]
    fenced = f"Plan.\n\nPARTS:\n```json\n{json.dumps(parts)}\n```\n\nSECURITY: INPUT: a file"
    for plan in (fenced, fenced.replace("```json\n", "").replace("\n```", "")):
        shown = with_readable_parts(plan)
        assert "- The store: src/a.py, src/b.py" in shown and "Write it" not in shown
        assert shown.startswith("Plan.") and shown.endswith("SECURITY: INPUT: a file")
        assert "```" not in shown
    broken = "Plan.\n\nPARTS:\n[{"
    assert with_readable_parts(broken) == broken == with_readable_parts(broken)
