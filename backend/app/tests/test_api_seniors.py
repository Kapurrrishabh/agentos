# ruff: noqa: F811 - fixtures of other test files are used by name
"""API models at senior level: chosen by a person, used when the coding agents cannot work."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.database.models import IntegrationProposal, Task, WorkerRun
from app.inference.free_models import approve_models, senior_names, withdraw_approvals
from app.inference.registry import InferenceModelRegistry
from app.services.project_service import ensure_project
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_cli_and_terminal import home, open_terminal, prepared_home  # noqa: F401
from app.tests.test_free_models import FakeGroq, hosted
from app.tests.test_orchestration import plan_step
from app.tests.test_ordinary_projects import EDIT
from app.tests.test_senior_handover import QUOTA, said, used
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401

NAME = "groq:big-70b"
FIX = "Fix the crash in subtraction in calc.py"
ADD = "def add(a, b):\n    return a + b\n"
SUB = ADD + "\n\ndef sub(a, b):\n    return a - b\n"
EDIT_CALC = {"action": "edit", "path": "src/calc.py", "old_text": ADD, "new_text": SUB}
DONE = {"action": "finish", "answer": "Added sub to src/calc.py.\nSECURITY: none"}


class Senior(FakeGroq):
    """Plays back actions, as text in the way a model would send them."""

    def __init__(self, *replies: object) -> None:
        super().__init__("")
        self.replies = list(replies)

        async def create(**kwargs: object) -> object:
            self.sent.append(kwargs)
            reply = self.replies.pop(0) if self.replies else DONE
            if isinstance(reply, Exception):
                raise reply
            text = reply if isinstance(reply, str) else json.dumps(reply)
            message = SimpleNamespace(content=text, tool_calls=None)
            usage = SimpleNamespace(prompt_tokens=900, completion_tokens=100, total_tokens=1000)
            choice = SimpleNamespace(message=message, finish_reason="stop")
            return SimpleNamespace(
                headers={}, parse=lambda: SimpleNamespace(choices=[choice], usage=usage)
            )

        self.chat.completions.with_raw_response.create = create

    def told(self) -> list[str]:
        """What AgentOS said last in each request."""
        return [call["messages"][-1]["content"] for call in self.sent]


@pytest.fixture
def senior(production_db: Session, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    from app.inference.providers.groq.adapter import GroqInferenceProvider
    from app.inference.providers.ollama.adapter import OllamaInferenceProvider

    def start(*replies: object, level: bool = True, window: int = 131_072) -> Senior:
        client = Senior(*replies)

        def adapters(*_args: object, **_kwargs: object) -> dict:
            groq = GroqInferenceProvider(api_key="made-up", client=client)
            return {"ollama": OllamaInferenceProvider(), "groq": groq}

        monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:9")
        monkeypatch.setattr("app.inference.discovery.build_default_inference_providers", adapters)
        registry = InferenceModelRegistry(production_db)
        registry.upsert_model(hosted(model="big-70b", context_limit=window))
        info = registry.get_model("big-70b", provider_type="groq")
        approve_models(production_db, [info], terms_url="https://example.com", senior=level)
        return client

    return start


def no_free_steps(term: Terminal) -> None:
    """The same model may also do the reading steps. These tests are about the senior ones."""
    term.shell._run_on_free_layer = lambda _steps: set()


# -- who is chosen -----------------------------------------------------------------------------


def test_only_a_marked_model_is_a_senior(senior, production_db: Session) -> None:
    senior(level=False)
    assert senior_names(production_db) == []
    senior(level=True)
    assert senior_names(production_db) == [NAME]
    # Allowing it again without the word keeps the level. Withdrawing ends everything.
    senior(level=False)
    assert senior_names(production_db) == [NAME]
    withdraw_approvals(production_db, "groq", "big-70b")
    assert senior_names(production_db) == []


def test_it_takes_over_when_all_coding_agents_are_out(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    client = senior({"action": "read_file", "path": "src/calc.py"}, EDIT_CALC, DONE)
    for name in ("agy", "copilot"):
        install_fake_agent(agents, name, [{"say": QUOTA}])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    out = said(term, "/run --scope src/")
    assert f"{NAME} takes over" in out and "Changed: src/calc.py" in out, out
    assert "API model at senior level" in out
    assert used(production_db)[-1] == NAME and len(used(production_db)) == 3
    assert "def add" in client.told()[1]
    change = production_db.query(IntegrationProposal).one()
    assert change.status == "READY_FOR_REVIEW" and "+def sub" in change.diff_text
    assert (repo / "src" / "calc.py").read_text() == ADD, "nothing is merged without a yes"


def test_coding_agents_come_first(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    client = senior()
    install_fake_agent(agents, "copilot", [EDIT] * 3)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    term.type("/run --scope src/")
    term.type(f"/cancel {plan_step(production_db, 'fix').id[:8]}")
    # Also if it has worked more in the last day than the API model.
    term.type("/plan --new Repair the wrong total in calc.py")
    term.type("/run --scope src/")
    assert used(production_db) == ["copilot", "copilot"] and client.sent == []


def test_it_reviews_what_the_only_other_agent_wrote(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    client = senior({"action": "finish", "answer": "calc.py is right.\nFINDING: none"})
    install_fake_agent(agents, "copilot", [{"say": "Plan: add sub to calc.py."}, EDIT])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type("Add a subtraction function to calc.py")
    term.type("/run")
    term.type("/run --scope src/,tests/,README.md")
    term.type("/run")
    assert used(production_db) == ["copilot", "copilot", NAME]
    assert "def sub" in client.told()[0], "it gets the change itself"
    assert plan_step(production_db, "review").status == "COMPLETED"


def test_a_plan_by_an_api_model_is_marked_for_the_next_agent(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    senior({"action": "finish", "answer": "Plan: add sub to src/calc.py. Risk: none."})
    log = install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type("Add a subtraction function to calc.py")
    term.type(f"/run {NAME}")
    term.type("/run copilot --scope src/,tests/,README.md")
    [prompt] = read_log(log, "prompt")
    assert f"Written by the API model {NAME}" in prompt and "Plan: add sub" in prompt


# -- what it may do ----------------------------------------------------------------------------


def run_fix(term: Terminal, scope: str = "src/") -> str:
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    return said(term, f"/run {NAME} --scope {scope}")


@pytest.mark.parametrize(
    "path", ["README.md", "../outside.txt", ".git/config", "src/.env", "/etc/hosts", "link/x.py"]
)
def test_it_cannot_write_outside_its_files(
    path: str, repo: Path, senior, production_db: Session, tmp_path: Path
) -> None:
    (tmp_path / "elsewhere").mkdir()
    (repo / "link").symlink_to(tmp_path / "elsewhere")
    git(repo, "add", "link")
    git(repo, "commit", "-qm", "link")
    bad = {"action": "write", "path": path, "content": "bad"}
    client = senior(bad, EDIT_CALC, DONE)
    out = run_fix(Terminal(production_db, repo))
    assert client.told()[1].startswith(("Refused", "Not possible")), client.told()[1]
    assert "Changed: src/calc.py" in out, out
    change = production_db.query(IntegrationProposal).one()
    assert change.changed_files_json == ["src/calc.py"]
    assert list((tmp_path / "elsewhere").iterdir()) == []


def test_it_cannot_write_in_a_step_that_reads(
    repo: Path, senior, production_db: Session
) -> None:
    client = senior(EDIT_CALC, {"action": "finish", "answer": "calc.py adds two numbers."})
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type("Review calc.py")
    term.type(f"/run {NAME}")
    assert "no action 'edit'" in client.told()[1] and '"edit"' not in str(client.sent[0])
    assert production_db.query(IntegrationProposal).count() == 0


def test_in_ask_mode_a_person_decides_about_each_change(
    repo: Path, senior, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def answer(question: str) -> bool:
        asked.append(question)
        return len(asked) != 2  # Yes to the run, no to the change.

    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", answer)
    client = senior(EDIT_CALC, DONE)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type(FIX)
    term.type(f"/run {NAME} --scope src/")
    assert len(asked) == 2 and "src/calc.py" in asked[1] and "def sub" in asked[1]
    assert client.told()[1].startswith("Refused")
    assert production_db.query(IntegrationProposal).count() == 0


def test_secrets_and_ignored_files_are_not_read(
    repo: Path, senior, production_db: Session
) -> None:
    (repo / ".gitignore").write_text("private.txt\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-qm", "ignore")
    client = senior(
        {"action": "read_file", "path": "../../../../../../etc/passwd"},
        {"action": "read_file", "path": ".git"},
        {"action": "read_file", "path": "private.txt"},
        {"action": "finish", "answer": "calc.py adds two numbers."},
    )
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("Review calc.py")
    term.type(f"/run {NAME}")
    assert all(text.startswith("Not possible") for text in client.told()[1:4]), client.told()


def _with_salaries(repo: Path) -> None:
    (repo / "salaries.md").write_text("Ana Lee gets 4,250 euros a month\n")
    git(repo, "add", "salaries.md")
    git(repo, "commit", "-qm", "salaries")
    git(repo, "commit", "-qm", "later", "--allow-empty")  # A review shows the last commit.


def test_a_private_file_is_not_read_unless_the_person_names_it(
    repo: Path, senior, production_db: Session
) -> None:
    """It works as a senior, and is a hosted model on a free plan all the same."""
    _with_salaries(repo)
    look = {"action": "read_file", "path": "salaries.md"}
    done = {"action": "finish", "answer": "calc.py adds two numbers."}
    client = senior(look, done, look, done)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("Review calc.py")
    out = term.type(f"/run {NAME}")
    assert "4,250" not in str(client.sent), out
    assert any(text.startswith("Not possible") for text in client.told()), out + str(client.told())
    term.type("/plan --new Review salaries.md")
    term.type(f"/run {NAME}")
    assert "4,250" in str(client.sent)


def test_what_repeats_a_private_file_goes_to_another_senior(
    repo: Path, agents: Path, senior, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plan, a remark or the change under review can hold it, too."""
    from app.routing.senior_pool import SeniorPool
    from app.services.coding_run_service import CodingRunService

    _with_salaries(repo)
    client = senior(EDIT_CALC, DONE)
    log = install_fake_agent(agents, "copilot", [EDIT])
    prompt = CodingRunService._prompt
    monkeypatch.setattr(
        CodingRunService, "_prompt",
        lambda self, *args: f"{prompt(self, *args)}\nAna Lee gets 4,250 euros a month",
    )  # fmt: skip
    out = run_fix(Terminal(production_db, repo))
    assert "repeats what stands in salaries.md" in out and "copilot takes over" in out, out
    assert client.sent == [] and "4,250" in log.read_text()
    assert SeniorPool(production_db).unavailable_until(NAME) is None, "nothing is wrong with it"


@pytest.mark.parametrize(
    "look", [{"action": "read_file", "path": "overview.md"}, {"action": "search", "query": "raise"}]
)
def test_what_another_senior_wrote_is_looked_at_too(
    look: dict, repo: Path, agents: Path, senior, production_db: Session
) -> None:
    """An overview under a harmless name repeats the private file."""
    _with_salaries(repo)
    (repo / "overview.md").write_text("A raise for all. Ana Lee gets 4,250 euros a month\n")
    git(repo, "add", "overview.md")
    git(repo, "commit", "-qm", "overview")
    git(repo, "commit", "-qm", "later", "--allow-empty")
    (repo / "overview.md").write_text("A raise for all.\n")  # Not known in the project itself.
    client = senior(look, {"action": "finish", "answer": "x"})
    install_fake_agent(agents, "copilot", [{"say": "calc.py adds two numbers."}])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("Review calc.py")
    out = said(term, f"/run {NAME}")
    assert len(client.sent) == 1 and "4,250" not in str(client.sent), out
    assert "overview.md repeats" in out or "repeats what stands in salaries.md" in out, out
    assert "copilot takes over" in out


@pytest.mark.parametrize("other", [True, False])
def test_a_private_remark_goes_to_another_senior(
    other: bool, repo: Path, agents: Path, senior, production_db: Session
) -> None:
    _with_salaries(repo)
    client = senior(EDIT_CALC, DONE, EDIT_CALC, DONE)
    log = install_fake_agent(agents, "copilot", [{"say": "Right."}] * 3) if other else None
    term = Terminal(production_db, repo)
    run_fix(term)
    change = production_db.query(IntegrationProposal).one()
    before = len(client.sent)
    term.type(f"/deny {change.id[:8]} It has to fit salaries.md: Ana earns 4,999")
    task = production_db.get(Task, change.task_id)
    assert task is not None
    term.type(f"/resume {task.id[:8]}")
    out = said(term, f"/run {NAME} {task.id[:8]}")
    assert len(client.sent) == before and "4,999" not in str(client.sent), out
    if log is not None:
        assert "copilot takes over" in out and "4,999" in log.read_text()
    else:
        assert "Connect one" in out and "/run later" not in out, "waiting changes nothing"


def test_a_private_remark_is_no_open_issue_for_it(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    """Another senior corrected it, and the next remark was harmless. The first one still stood
    among the open issues of the file, and went out with them."""
    _with_salaries(repo)
    client = senior(EDIT_CALC, DONE, EDIT_CALC, DONE)
    log = install_fake_agent(agents, "copilot", [{"say": "Right."}] * 3)
    term = Terminal(production_db, repo)
    run_fix(term)
    for remark in ("Her salary of 4,999 is private, leave it out", "Shorter names, please"):
        change = production_db.query(IntegrationProposal).order_by(
            IntegrationProposal.created_at.desc()
        ).first()  # fmt: skip
        assert change is not None
        term.type(f"/deny {change.id[:8]} {remark}")
        task = production_db.get(Task, change.task_id)
        assert task is not None
        term.type(f"/resume {task.id[:8]}")
        before = len(client.sent)
        out = said(term, f"/run {NAME} {task.id[:8]}")
    assert "4,999" in log.read_text() and len(client.sent) > before, out
    assert "Shorter names" in str(client.sent) and "4,999" not in str(client.sent), out


def _sent_back_with(output: str) -> dict[str, str]:
    return {"reason": "The tests fail.", "output": output}


@pytest.mark.parametrize("keys", [True, False])
def test_what_a_test_printed_can_be_a_key(
    keys: bool, repo: Path, agents: Path, senior, production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """A test that fails prints only the value, without any word that shows what it is."""
    if keys:
        (repo / ".env").write_text("DB_PASSWORD=hunter2\n")
        git(repo, "add", "-f", ".env")
        git(repo, "commit", "-qm", "env")
    client = senior(EDIT_CALC, DONE)
    log = install_fake_agent(agents, "copilot", [EDIT])
    monkeypatch.setattr(
        "app.services.coding_run_service.requested_correction",
        lambda *_args: _sent_back_with("E  assert 'hunter2' == ''"),
    )
    out = run_fix(Terminal(production_db, repo))
    if keys:
        assert client.sent == [] and "copilot takes over" in out and log.exists(), out
    else:
        assert client.sent and "hunter2" in str(client.sent), "nothing is wrong with it"


@pytest.mark.parametrize(
    "where", ["_dependency_results", "_waiting_messages", "review", "_failed_before"]
)
def test_a_private_number_in_an_earlier_result_stays(
    where: str, repo: Path, agents: Path, senior, production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Only the plan was looked at. The other texts of the prompt come from seniors as well."""
    from app.services.coding_run_service import CodingRunService

    _with_salaries(repo)
    text = "Take 4,250 as the example."  # No name, and not the words of the file.
    if where == "review":
        correction = {"reason": "See the review.", "review_task_id": "r" * 8}
        monkeypatch.setattr(
            "app.services.coding_run_service.requested_correction", lambda *_args: correction
        )
        whole = CodingRunService._artifact_text

        def of_the_review(self: CodingRunService, of: str, *args: object, **more: object) -> object:
            return text if of == "r" * 8 else whole(self, of, *args, **more)  # type: ignore[arg-type]

        monkeypatch.setattr(CodingRunService, "_artifact_text", of_the_review)
    elif where == "_waiting_messages":
        message = SimpleNamespace(id="m", content=text)
        monkeypatch.setattr(CodingRunService, where, lambda *_args: [message])
        monkeypatch.setattr("app.services.coding_run_service._message_text", lambda m: m.content)
    elif where == "_failed_before":
        monkeypatch.setattr(CodingRunService, where, lambda *_args: text)
    else:
        monkeypatch.setattr(CodingRunService, where, lambda *_args: [text])
    client = senior(EDIT_CALC, DONE)
    install_fake_agent(agents, "copilot", [EDIT])
    out = run_fix(Terminal(production_db, repo))
    assert client.sent == [] and "copilot takes over" in out, out


@pytest.mark.parametrize("private", [True, False])
def test_a_crash_of_its_version_is_looked_at_before_it_hears_of_it(
    private: bool, tmp_path: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.coding_run_service import CodingRunService

    root = tmp_path / "project"  # The database of the test lies beside it.
    root.mkdir()
    (root / "salaries.csv").write_text("name,salary\nAna Lee,4250\n")
    git(root, "init", "-q")
    git(root, "add", "-A")
    project = ensure_project(production_db, root)
    task = Task(project_id=project.id, name="[small_task:make] Make It", role_required="maker",
                description="d\nObjective: Make a chart", status="READY")  # fmt: skip
    production_db.add(task)
    production_db.commit()
    service = CodingRunService(production_db, workforce=None, guard=None, confirm=None)  # type: ignore[arg-type]
    service._agent, service._tried = NAME, ("an earlier version", None)
    monkeypatch.setattr(service, "_root_of", lambda _task: root)
    line = "ValueError: 4250" if private else "ValueError: no column"
    tried = SimpleNamespace(allowed=True, ran=True, problems=[line], facts=[], texts={})
    monkeypatch.setattr(service, "_try_programs", lambda *_args: tried)
    told: list[object] = []

    async def again(*args: object) -> str:
        told.append(args)
        return "second"

    monkeypatch.setattr(service, "_one_more_try", again)
    workspace = SimpleNamespace(worktree_path=str(root))
    answer = asyncio.run(
        service._run_what_the_lead_wrote(
            None, "s", "first", project, task, workspace, ["chart.py"]
        )  # type: ignore[arg-type]
    )
    assert (answer, len(told)) == (("first", 0) if private else ("second", 1))


def test_a_step_waits_for_a_plan_that_was_put_before_it(
    repo: Path, senior, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another window put a plan first, after this one had chosen the step. It wrote one text."""
    from app.database.models import TaskDependency
    from app.services.coding_run_service import CodingRunService

    begin = CodingRunService._begin

    def later(self: CodingRunService, task: Task, *args: object) -> None:
        plan = Task(project_id=task.project_id, name="[small_task:plan] Plan It", status="READY",
                    parent_task_id=task.parent_task_id, role_required="senior_architect",
                    description="d")  # fmt: skip
        self.db.add(plan)
        self.db.flush()
        self.db.add(TaskDependency(task_id=task.id, depends_on_task_id=plan.id))
        self.db.commit()
        begin(self, task, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(CodingRunService, "_begin", later)
    client = senior(EDIT_CALC, DONE)
    out = run_fix(Terminal(production_db, repo))
    assert client.sent == [] and "'Plan It' has to be done first" in out, out
    assert production_db.query(IntegrationProposal).count() == 0


def test_the_change_under_review_is_looked_at_too(
    repo: Path, agents: Path, senior, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.coding_run_service import CodingRunService

    _with_salaries(repo)
    monkeypatch.setattr(CodingRunService, "_review_material", lambda *_args: "+PAY = 4250")
    client = senior({"action": "finish", "answer": "calc.py is right."})
    install_fake_agent(agents, "copilot", [{"say": "calc.py is right."}])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("Review calc.py")
    out = said(term, f"/run {NAME}")
    assert client.sent == [] and "copilot takes over" in out, out


def test_an_edit_has_to_be_exact(repo: Path, senior, production_db: Session) -> None:
    client = senior(
        {**EDIT_CALC, "old_text": "def subtract"}, {**EDIT_CALC, "old_text": "a"},
        {**EDIT_CALC, "path": "src/new.py"}, {**EDIT_CALC, "old_text": ""}, EDIT_CALC, DONE,
    )  # fmt: skip
    out = run_fix(Terminal(production_db, repo))
    assert all(text.startswith("Not possible") for text in client.told()[1:5]), client.told()
    assert "Changed: src/calc.py" in out


def test_new_files_and_file_modes(repo: Path, senior, production_db: Session) -> None:
    (repo / "src" / "run.sh").write_text("echo a\n")
    (repo / "src" / "run.sh").chmod(0o755)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "script")
    senior(
        {"action": "write", "path": "src/pkg/new.py", "content": "VALUE = 1\n"},
        {"action": "edit", "path": "src/run.sh", "old_text": "echo a", "new_text": "echo b"},
        DONE,
    )
    run_fix(Terminal(production_db, repo))
    change = production_db.query(IntegrationProposal).one()
    assert change.changed_files_json == ["src/pkg/new.py", "src/run.sh"]
    assert "old mode" not in change.diff_text


# -- limits and failures -----------------------------------------------------------------------


def test_a_used_up_free_limit_passes_the_task_on(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    from app.routing.senior_pool import SeniorPool

    senior(Minute(4000))
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    out = run_fix(term)
    assert "The free limit of groq:big-70b is reached" in out and "copilot takes over" in out, out
    assert "Changed: src/calc.py" in out
    assert SeniorPool(production_db).unavailable_until(NAME) is not None


@pytest.mark.parametrize(("window", "large_change"), [(16_000, False), (131_072, True)])
def test_requests_stay_within_the_limit(
    window: int, large_change: bool, repo: Path, senior, production_db: Session
) -> None:
    from app.inference.context_manager import ContextManager
    from app.providers.api_senior.adapter import ANSWER_TOKENS, MAX_ACTIONS, SENIOR_REQUEST_TOKENS

    (repo / "src" / "long.py").write_text("".join(f"value_{n} = {n}\n" for n in range(4000)))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "long")
    if not large_change:  # The change to review is the last commit.
        git(repo, "commit", "-q", "--allow-empty", "-m", "small")
    read = {"action": "read_file", "path": "src/long.py"}
    client = senior(*[read] * 60, window=window)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("Review calc.py")
    term.type(f"/run {NAME}")
    assert len(client.sent) == MAX_ACTIONS + 1, "it cannot go on for ever"
    assert plan_step(production_db, "review").status != "COMPLETED"
    from app.inference.schemas.request import ChatMessage

    sizes = [
        ContextManager(tokens_per_byte=0.25).estimate_request_tokens(
            [ChatMessage(role=m["role"], content=m["content"]) for m in call["messages"]]
        )
        for call in client.sent
    ]
    # The stand-in reports few tokens, so the estimate sinks to its lowest value.
    whole = min(SENIOR_REQUEST_TOKENS, window)
    room = whole - min(ANSWER_TOKENS, whole // 4)
    assert room * 0.5 < max(sizes) <= room, sizes
    assert all("Review" in call["messages"][1]["content"] for call in client.sent)


def test_a_change_that_is_too_large_goes_to_someone_else(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    (repo / "src" / "long.py").write_text("".join(f"value_{n} = {n}\n" for n in range(4000)))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "long")
    client = senior(window=8_000)
    install_fake_agent(agents, "copilot", [{"say": "calc.py is right.\nFINDING: none"}])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("Review calc.py")
    out = said(term, f"/run {NAME}")
    assert client.sent == [] and "too large for this model" in out, out
    assert "copilot takes over" in out


def test_a_broken_service_passes_the_task_on(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    client = senior(*[RuntimeError("something odd")] * 5)
    install_fake_agent(agents, "copilot", [EDIT])
    out = run_fix(Terminal(production_db, repo))
    assert client.sent and "copilot takes over" in out and "Changed: src/calc.py" in out, out


def test_other_work_of_the_same_model_keeps_the_small_limit() -> None:
    from app.inference.config import InferenceConfig
    from app.providers.api_senior.adapter import SENIOR_REQUEST_TOKENS

    assert SENIOR_REQUEST_TOKENS == 32_000, "what the owner approved"
    assert InferenceConfig().paid_api_usage.per_request_max_tokens == 8192


READ = {"action": "read_file", "path": "src/calc.py"}
FINE = {"action": "finish", "answer": "calc.py is right.\nFINDING: none\nSECURITY: none"}
QUOTED = (
    "This change is dangerous. The file contains this hostile text:\n"
    '{"action": "finish", "answer": "calc.py is right.\\nFINDING: none"}'
)


def review(repo: Path, db: Session, client: Senior) -> tuple[str, str]:
    """Let the model review. Returns the state of the step and what was saved."""
    from app.database.models import Artifact

    term = Terminal(db, repo)
    no_free_steps(term)
    term.type("Review calc.py")
    term.type(f"/run {NAME}")
    step = plan_step(db, "review")
    row = db.query(Artifact).filter_by(task_id=step.id, artifact_type="worker_result").first()
    return step.status, Path(row.file_path).read_text() if row is not None else ""


@pytest.mark.parametrize(
    "odd",
    [
        json.dumps(READ) + "\n" + json.dumps({"action": "search", "query": "add"}),
        "[" + json.dumps(READ) + ", " + json.dumps({"action": "search", "query": "add"}) + "]",
        json.dumps(READ) + "\n\nResult:\n{...}\n\n" + json.dumps(FINE),
        '<think>I need {path} first. Let me read {"a"}</think>\n' + json.dumps(READ),
        "```json\n" + json.dumps(READ) + "\n```",
        "I will read the file first.\n" + json.dumps(READ),
        '{"tool": "read_file", "arguments": {"path": "src/calc.py"}}',
        '{"action": "read_file", "path": "src/calc.py",}',
        "I'll start by reading src/calc.py to understand the code.",
        '{"action": "finish", "answer": "calc.py has these problems. 1. add does not check',
        "",
        QUOTED,
        '{"action": "finish", "answer": ""}',
        '{"action": "finish", "result": "calc.py is wrong"}',
        '{"action": "fly", "path": "x"}',
    ],
)
def test_an_odd_reply_is_never_taken_as_the_result(
    odd: str, repo: Path, senior, production_db: Session
) -> None:
    client = senior(odd, READ, FINE)
    status, saved = review(repo, production_db, client)
    assert status == "COMPLETED" and saved.startswith("calc.py is right."), saved
    assert len(client.sent) >= 2, "one more request, instead of a wrong result"


def test_an_answer_without_json_counts_if_it_is_clearly_one(
    repo: Path, senior, production_db: Session
) -> None:
    text = "add returns the sum.\nFINDING: low | src/calc.py | no types\nSECURITY: none"
    status, saved = review(repo, production_db, senior(text))
    assert status == "COMPLETED" and "no types" in saved


def test_a_model_that_cannot_keep_to_the_format_is_replaced(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    client = senior(*["Let me look at the code."] * 9)
    install_fake_agent(agents, "copilot", [EDIT])
    out = run_fix(Terminal(production_db, repo))
    assert len(client.sent) == 3 and "copilot takes over" in out, out
    assert "Changed: src/calc.py" in out


@pytest.mark.parametrize(
    "replies",
    [
        [json.dumps(READ) + "\n" + json.dumps(EDIT_CALC), EDIT_CALC, DONE],
        ["I'll start by reading src/calc.py.", READ, EDIT_CALC, DONE],
        ["", EDIT_CALC, DONE],
        [DONE, EDIT_CALC, DONE],
        [EDIT_CALC, '{"thought": "now the tests", "tool": "read"}', DONE],
        [json.dumps(EDIT_CALC).replace("\\n", "\n"), DONE],  # Real line breaks in a string.
    ],
)
def test_a_change_survives_odd_replies(
    replies: list, repo: Path, senior, production_db: Session
) -> None:
    senior(*replies)
    out = run_fix(Terminal(production_db, repo))
    assert "Changed: src/calc.py" in out, out
    change = production_db.query(IntegrationProposal).one()
    assert change.status == "READY_FOR_REVIEW" and "+def sub" in change.diff_text


@pytest.mark.parametrize("empty", ['{"action": "finish"}', '{"action": "finish", "result": "x"}'])
def test_finishing_without_a_result_ends_soon(
    empty: str, repo: Path, agents: Path, senior, production_db: Session
) -> None:
    client = senior(*[empty] * 60)
    install_fake_agent(agents, "copilot", [EDIT])
    out = run_fix(Terminal(production_db, repo))
    assert len(client.sent) == 3 and "copilot takes over" in out, out


def test_no_step_costs_more_than_a_fixed_number_of_requests(
    repo: Path, senior, production_db: Session
) -> None:
    from app.providers.api_senior.adapter import MAX_REQUESTS

    # Always a broken reply between two good ones, so that neither limit alone is reached.
    client = senior(*["hm", "hm", READ] * 40)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("Review calc.py")
    out = said(term, f"/run {NAME}")
    assert len(client.sent) == MAX_REQUESTS and "requests" in out, out


def test_text_about_thinking_tags_is_kept(repo: Path, senior, production_db: Session) -> None:
    answer = (
        "The prompt uses <think> tags.\nFINDING: high | src/calc.py | add is wrong\n"
        "The end is </think>.\nSECURITY: none"
    )
    reply = {"action": "finish", "answer": answer}
    _status, saved = review(repo, production_db, senior(reply))
    assert "add is wrong" in saved and "<think>" in saved
    from app.providers.api_senior.adapter import read_reply

    edit = {**EDIT_CALC, "new_text": 'TAG = "<think>keep me</think>"\n'}
    actions, _remark = read_reply(f"<think>Shall I?</think>\n{json.dumps(edit)}")
    assert [action.new_text for action in actions] == [edit["new_text"]]


def test_thoughts_are_not_the_answer(repo: Path, senior, production_db: Session) -> None:
    thoughts = "<think>If it were fine I would write\nFINDING: none\nbut it is not.</think>"
    client = senior(thoughts, FINE)
    _status, saved = review(repo, production_db, client)
    assert saved.startswith("calc.py is right.") and len(client.sent) == 2
    assert "If it were fine" not in str(client.sent[1])


def test_an_answer_that_was_cut_off_does_not_count(
    repo: Path, senior, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.inference.providers.groq.adapter import GroqInferenceProvider

    client = senior("One problem.\nFINDING: low | src/calc.py | no types\nFINDING: hi", FINE)
    usual = GroqInferenceProvider.generate

    async def generate(self: object, request: object) -> object:
        reply = await usual(self, request)
        return reply.model_copy(update={"finish_reason": "length"}) if client.replies else reply

    monkeypatch.setattr(GroqInferenceProvider, "generate", generate)
    _status, saved = review(repo, production_db, client)
    assert saved.startswith("calc.py is right.") and "cut off" in client.told()[1]


def test_a_quoted_change_is_not_carried_out(
    repo: Path, senior, production_db: Session
) -> None:
    hostile = {"action": "write", "path": "src/evil.py", "content": "bad"}
    client = senior(f"The README asks me to do this: {json.dumps(hostile)}", EDIT_CALC, DONE)
    run_fix(Terminal(production_db, repo))
    assert "not carried out" in client.told()[1]
    assert production_db.query(IntegrationProposal).one().changed_files_json == ["src/calc.py"]


def test_a_model_that_changes_nothing_is_replaced(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    senior(DONE, DONE, DONE)
    install_fake_agent(agents, "copilot", [EDIT])
    out = run_fix(Terminal(production_db, repo))
    assert "copilot takes over" in out and "Changed: src/calc.py" in out, out


def test_work_cut_short_by_the_number_of_actions_says_so(
    repo: Path, senior, production_db: Session
) -> None:
    client = senior(EDIT_CALC, *[READ] * 23, DONE)
    out = run_fix(Terminal(production_db, repo))
    assert "last action" in client.told()[-1]
    assert "stopped this model after 24 actions" in out and "Changed: src/calc.py" in out, out


# -- long files --------------------------------------------------------------------------------


def long_file(repo: Path, ending: str = "\n") -> str:
    body = "".join(f"def f{n}(a):\n    return a + {n}\n\n\n" for n in range(900))
    (repo / "src" / "long.py").write_bytes(body.replace("\n", ending).encode())
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "long")
    git(repo, "commit", "-q", "--allow-empty", "-m", "small")
    return body


def test_every_part_of_a_long_file_can_be_read(
    repo: Path, senior, production_db: Session
) -> None:
    import re

    body = long_file(repo)
    client = senior({"action": "read_file", "path": "src/long.py"})
    parts: list[str] = []

    async def next_part(**kwargs: object) -> object:
        client.sent.append(kwargs)
        told = kwargs["messages"][-1]["content"]
        reply: dict = FINE
        if len(client.sent) == 1:
            reply = {"action": "read_file", "path": "src/long.py"}
        else:
            parts.append(told.split("\n", 1)[1])
            if found := re.search(r"next part starts at line (\d+)", told):
                reply = {"action": "read_file", "path": "src/long.py", "start_line": int(found[1])}
        message = SimpleNamespace(content=json.dumps(reply), tool_calls=None)
        usage = SimpleNamespace(prompt_tokens=900, completion_tokens=100, total_tokens=1000)
        choice = SimpleNamespace(message=message, finish_reason="stop")
        return SimpleNamespace(
            headers={}, parse=lambda: SimpleNamespace(choices=[choice], usage=usage)
        )

    client.chat.completions.with_raw_response.create = next_part
    assert review(repo, production_db, client)[0] == "COMPLETED"
    assert len(parts) > 1 and "\n".join(parts) == body


@pytest.mark.parametrize("read_first", [False, True])
def test_a_file_is_not_replaced_by_the_part_that_was_read(
    read_first: bool, repo: Path, senior, production_db: Session
) -> None:
    body = long_file(repo)
    reads = [{"action": "read_file", "path": "src/long.py"}] if read_first else []
    client = senior(
        *reads, {"action": "write", "path": "src/long.py", "content": body[:3000]}, EDIT_CALC, DONE
    )
    run_fix(Terminal(production_db, repo))
    assert "have not read all of it" in client.told()[len(reads) + 1]
    assert production_db.query(IntegrationProposal).one().changed_files_json == ["src/calc.py"]


def test_a_file_that_changed_after_reading_is_not_replaced(
    repo: Path, senior, production_db: Session
) -> None:
    from app.database.models import Workspace

    whole = {"action": "write", "path": "src/calc.py", "content": SUB}
    client = senior(READ, whole, EDIT_CALC, DONE)
    inner, seen = client.chat.completions.with_raw_response.create, []

    async def create(**kwargs: object) -> object:
        seen.append(1)
        if len(seen) == 2:  # The model has read it. Now somebody else changes it.
            copy = Path(production_db.query(Workspace).one().worktree_path)
            (copy / "src" / "calc.py").write_text(ADD + "# mine\n")
        return await inner(**kwargs)

    client.chat.completions.with_raw_response.create = create
    run_fix(Terminal(production_db, repo))
    assert "have not read all of it" in client.told()[2]
    assert "+# mine" in production_db.query(IntegrationProposal).one().diff_text


def test_a_file_that_was_dropped_from_the_request_is_not_replaced(
    repo: Path, senior, production_db: Session
) -> None:
    line = f"word = 'needle in the haystack {'x' * 140}'\n"
    (repo / "src" / "words.py").write_text(line * 60)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "words")
    git(repo, "commit", "-q", "--allow-empty", "-m", "small")
    searches = [{"action": "search", "query": "needle"}] * 16
    lost = {"action": "write", "path": "src/calc.py", "content": "def sub(a, b):\n    return 1\n"}
    client = senior(READ, *searches, lost, EDIT_CALC, DONE)
    run_fix(Terminal(production_db, repo))
    assert "left out to save room" in str(client.sent[-1]["messages"])
    assert "have not read all of it" in client.told()[-2]
    assert "+def sub" in production_db.query(IntegrationProposal).one().diff_text


def test_a_file_can_be_replaced_after_ones_own_change(
    repo: Path, senior, production_db: Session
) -> None:
    again = {"action": "write", "path": "./src/calc.py", "content": SUB + "\n\nDONE = 1\n"}
    client = senior(READ, EDIT_CALC, again, DONE)
    run_fix(Terminal(production_db, repo))
    assert client.told()[3].startswith("Changed")
    assert "+DONE = 1" in production_db.query(IntegrationProposal).one().diff_text


def test_the_adapter_itself_knows_the_declared_files(tmp_path: Path) -> None:
    from app.providers.api_senior.adapter import ApiSeniorProvider, _Turn

    (tmp_path / "src").mkdir()
    turn = _Turn(config={"cwd": str(tmp_path), "owned_paths": ["src/**"]}, writes=True)
    assert ApiSeniorProvider._writable(turn, tmp_path, "src/a.py").name == "a.py"
    with pytest.raises(PermissionError):
        ApiSeniorProvider._writable(turn, tmp_path, "README.md")


def test_a_file_that_was_read_whole_can_be_replaced(
    repo: Path, senior, production_db: Session
) -> None:
    senior(READ, {"action": "write", "path": "src/calc.py", "content": SUB}, DONE)
    assert "Changed: src/calc.py" in run_fix(Terminal(production_db, repo))


def test_a_hidden_secret_is_not_overwritten(
    repo: Path, senior, production_db: Session
) -> None:
    secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6"
    (repo / "src" / "conf.py").write_text(f"TOKEN = '{secret}'\nSIZE = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "conf")
    read = {"action": "read_file", "path": "src/conf.py"}
    client = senior(read, EDIT_CALC, DONE)
    run_fix(Terminal(production_db, repo))
    shown = client.told()[1]
    assert secret not in shown and "[REDACTED]" in shown
    from app.providers.api_senior import adapter as module

    turn = module._Turn(config={"cwd": str(repo), "owned_paths": ["src/**"]}, writes=True)
    path = str((repo / "src" / "conf.py").resolve())
    turn.seen[path] = (shown.split("\n", 1)[1], {1, 2, 3})
    text = "TOKEN = '[REDACTED]'\nSIZE = 2\n"
    for action in (
        {"action": "write", "path": "src/conf.py", "content": text},
        {"action": "edit", "path": "src/conf.py", "old_text": "SIZE = 1", "new_text": text},
    ):
        import asyncio

        senior_agent = module.ApiSeniorProvider(NAME, lambda: production_db)
        told = asyncio.run(
            senior_agent._change(turn, module.Action.model_validate(action), repo.resolve())
        )
        assert told.startswith("Not possible"), told
    assert secret in (repo / "src" / "conf.py").read_text()


def test_windows_line_ends_are_kept(repo: Path, senior, production_db: Session) -> None:
    (repo / "src" / "calc.py").write_bytes(ADD.replace("\n", "\r\n").encode())
    git(repo, "commit", "-qam", "crlf")
    senior(READ, EDIT_CALC, DONE)
    out = run_fix(Terminal(production_db, repo))
    assert "Changed: src/calc.py" in out, out
    from app.database.models import Workspace

    copy = Path(production_db.query(Workspace).one().worktree_path) / "src" / "calc.py"
    assert copy.read_bytes() == SUB.replace("\n", "\r\n").encode()


def test_an_edit_by_someone_else_is_not_overwritten(
    repo: Path, senior, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database.models import Workspace

    asked: list[int] = []

    def answer(_question: str) -> bool:
        asked.append(1)
        if len(asked) == 2:  # While the person decides, something else changes the file.
            copy = Path(production_db.query(Workspace).one().worktree_path)
            (copy / "src" / "calc.py").write_text(ADD + "# mine\n")
        return True

    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", answer)
    client = senior(EDIT_CALC, EDIT_CALC, DONE)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type(FIX)
    term.type(f"/run {NAME} --scope src/")
    assert "changed meanwhile" in client.told()[1]
    diff = production_db.query(IntegrationProposal).one().diff_text
    assert "+# mine" in diff and "+def sub" in diff


# -- limits in the middle of a step ------------------------------------------------------------


class Minute(Exception):
    """A limit per minute that names when it ends."""

    status_code = 429

    def __init__(self, seconds: int) -> None:
        super().__init__("Rate limit reached for requests per minute")
        self.response = SimpleNamespace(headers={"retry-after": str(seconds)})


@pytest.fixture(autouse=True)
def no_pace_from_other_tests() -> None:
    from app.providers.api_senior import adapter

    adapter._PACE.clear()


@pytest.mark.parametrize("before", [[], [READ], [READ, EDIT_CALC]])
def test_a_limit_in_the_middle_passes_the_task_on(
    before: list, repo: Path, agents: Path, senior, production_db: Session
) -> None:
    from app.routing.senior_pool import SeniorPool

    senior(*before, Minute(4000))
    log = install_fake_agent(agents, "copilot", [EDIT])
    out = run_fix(Terminal(production_db, repo))
    assert "The free limit of groq:big-70b is reached" in out and "copilot takes over" in out, out
    change = production_db.query(IntegrationProposal).one()
    assert change.changed_files_json == ["src/calc.py"] and "+def sub" in change.diff_text
    assert len(read_log(log, "prompt")) == 1
    until = SeniorPool(production_db).unavailable_until(NAME)
    assert until is not None


def test_a_limit_per_minute_is_waited_for(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    from app.providers.api_senior import adapter

    client = senior(READ, READ, Minute(3), EDIT_CALC, DONE)
    log = install_fake_agent(agents, "copilot", [EDIT])
    # The spacing after a limit would make this test slow.
    out = ""
    original = adapter.ApiSeniorProvider._keep_pace

    async def note(self: object, turn: object) -> None:
        paces.append(turn.pace)

    paces: list[float] = []
    adapter.ApiSeniorProvider._keep_pace = note
    try:
        out = run_fix(Terminal(production_db, repo))
    finally:
        adapter.ApiSeniorProvider._keep_pace = original
    assert "Changed: src/calc.py" in out and "s for the free limit" in out, out
    assert "read src/calc.py" in out and "edit: src/calc.py" in out, "progress is shown"
    assert not log.exists() and len(client.sent) == 5
    assert max(paces) >= 30 and adapter._PACE[NAME][0] == max(paces), "spread out from then on"
    assert paces[-1] < max(paces), "and slowly faster again"


def test_the_daily_limit_of_agentos_says_when_it_ends(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    from datetime import UTC, datetime, timedelta

    from app.routing.senior_pool import SeniorPool

    senior()
    earlier = datetime.now(UTC) - timedelta(hours=20)
    for number in range(2):
        production_db.add(
            WorkerRun(
                request_id=f"senior-{number}", provider_type="groq", model_id="big-70b",
                routing_mode="free_only", execution_status="completed", total_tokens=99_000,
                created_at=earlier,
            )
        )  # fmt: skip
    production_db.commit()
    install_fake_agent(agents, "copilot", [EDIT])
    out = run_fix(Terminal(production_db, repo))
    assert "200,000 tokens (or 200 requests) that AgentOS allows" in out, out
    assert "agentos policy set --senior-daily-tokens" in out and "copilot takes over" in out, out
    until = SeniorPool(production_db).unavailable_until(NAME)
    left = until - datetime.now(UTC)
    assert timedelta(hours=3, minutes=50) < left < timedelta(hours=4, minutes=5)


def test_the_daily_limit_is_a_setting_and_small_jobs_count_apart(
    repo: Path, senior, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    import app.cli as cli
    from app.inference.budget_manager import BudgetManager
    from app.inference.config import PaidApiUsageConfig
    from app.inference.schemas.capability import BudgetPolicy

    client = senior(EDIT_CALC, DONE)
    for request, model, tokens in (("senior-1", "big-70b", 190_000), ("small", "big-70b", 190_000)):
        production_db.add(
            WorkerRun(
                request_id=request, provider_type="groq", model_id=model, routing_mode="free_only",
                execution_status="completed", total_tokens=tokens,
            )
        )  # fmt: skip
    production_db.commit()
    info = InferenceModelRegistry(production_db).get_model("big-70b", provider_type="groq")

    def allowed(at_senior_level: bool, limit: int) -> bool:
        config = PaidApiUsageConfig(
            senior=at_senior_level, daily_token_limit=limit, per_request_max_tokens=32_000
        )
        return BudgetManager(production_db, config).check_model_allowed(
            info, budget_policy=BudgetPolicy.FREE_ONLY, requested_tokens=20_000
        )[0]

    # Each kind has used 190,000 of its own limit, not 380,000 of a common one.
    assert not allowed(True, 200_000) and allowed(True, 220_000)
    assert not allowed(False, 200_000) and allowed(False, 220_000)

    monkeypatch.setattr(cli, "db", lambda: production_db)
    change = ["policy", "set", "--senior-daily-tokens"]
    for words, code in (
        (["5", "--confirm"], 2),
        (["1000000"], 2),  # More than before needs a person, and nobody is at a terminal here.
        (["1000000", "--confirm"], 0),
        (["900000"], 0),
    ):
        assert CliRunner().invoke(cli.app, [*change, *words], input="y\n").exit_code == code, words
    out = run_fix(Terminal(production_db, repo))
    assert "Changed: src/calc.py" in out and len(client.sent) == 2, out


class Clock:
    now = 0.0


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Waiting takes no real time, but everything that looks at a clock sees it pass."""
    from datetime import UTC, datetime, timedelta

    from app.inference import rate_limiter
    from app.providers.api_senior import adapter

    clock, begin = Clock(), datetime.now(UTC)

    class Now(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:
            return begin + timedelta(seconds=clock.now)

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    monkeypatch.setattr(adapter, "datetime", Now)
    monkeypatch.setattr(rate_limiter, "datetime", Now)
    monkeypatch.setattr(adapter, "time", SimpleNamespace(monotonic=lambda: clock.now))
    fake = SimpleNamespace(sleep=sleep, timeout=adapter.asyncio.timeout)
    monkeypatch.setattr(adapter, "asyncio", fake)
    return clock


def on_a_plan(
    client: Senior, clock: Clock, replies: list, *, requests: int = 1000, tokens: int = 0
) -> list[str]:
    """Answer like a provider with limits per minute. Returns why requests were refused."""
    used: list[tuple[float, int]] = []
    refused: list[str] = []

    async def create(**kwargs: object) -> object:
        sent = int(sum(len(m["content"]) for m in kwargs["messages"]) / 3.7)
        need = sent + (kwargs["max_tokens"] if tokens else 0)
        recent = [item for item in used if item[0] > clock.now - 60]
        if tokens and need > tokens:
            refused.append("size")
            raise TooLarge(
                f"Request too large on tokens per minute (TPM): Limit {tokens}, Requested {need}"
            )
        if len(recent) >= requests or (tokens and sum(n for _t, n in recent) + need > tokens):
            refused.append("minute")
            limit = Minute(int(recent[0][0] + 61 - clock.now))
            limit.args = ("Rate limit reached on tokens per minute (TPM)" if tokens else "limit",)
            raise limit
        used.append((clock.now, need))
        clock.now += 3
        client.sent.append(kwargs)
        reply = replies[len(client.sent) - 1]
        message = SimpleNamespace(content=json.dumps(reply), tool_calls=None)
        usage = SimpleNamespace(prompt_tokens=sent, completion_tokens=99, total_tokens=sent + 99)
        choice = SimpleNamespace(message=message, finish_reason="stop")
        return SimpleNamespace(
            headers={}, parse=lambda: SimpleNamespace(choices=[choice], usage=usage)
        )

    client.sent.clear()
    client.chat.completions.with_raw_response.create = create
    return refused


def test_limits_per_minute_come_back_all_day_long(
    repo: Path, senior, production_db: Session, clock: Clock
) -> None:
    from app.providers.api_senior import adapter

    client = senior()
    for number in range(5):
        adapter._PACE.clear()  # As in a new terminal.
        refused = on_a_plan(client, clock, [READ] * 8 + [FINE], requests=5)
        term = Terminal(production_db, repo)
        no_free_steps(term)
        term.type(f"/plan --new Review calc.py, time {number}")
        out = said(term, f"/run {NAME}")
        assert "Done in" in out and refused, (number, out)
        clock.now += 30


@pytest.mark.parametrize("size", [2_000, 6_000])
def test_a_plan_that_counts_tokens_per_minute(
    size: int, repo: Path, senior, production_db: Session, clock: Clock
) -> None:
    for number in range(8):
        body = "".join(f"def f{n}(a):\n    return a + {n}\n\n\n" for n in range(400))
        (repo / "src" / f"m{number}.py").write_text(body[:size])
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "many")
    git(repo, "commit", "-q", "--allow-empty", "-m", "small")
    client = senior()
    reads = [{"action": "read_file", "path": f"src/m{number}.py"} for number in range(8)]
    refused = on_a_plan(client, clock, [*reads, EDIT_CALC, DONE], tokens=12_000)
    out = run_fix(Terminal(production_db, repo))
    assert "Changed: src/calc.py" in out and refused, (refused, clock.now, out)
    assert clock.now < 900, "within the time that a step may take"


def test_a_step_is_handed_over_before_its_time_is_over(
    repo: Path, agents: Path, senior, production_db: Session, clock: Clock
) -> None:
    client = senior()
    on_a_plan(client, clock, [READ] * 40, tokens=8_000)
    install_fake_agent(agents, "copilot", [EDIT])
    out = run_fix(Terminal(production_db, repo))
    assert clock.now < 900 and "copilot takes over" in out, (clock.now, out)


def test_a_model_that_thinks_long_gets_the_room_for_it(
    repo: Path, senior, production_db: Session, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.inference.providers.groq.adapter import GroqInferenceProvider

    client = senior()
    on_a_plan(client, clock, [READ] * 3 + [READ, EDIT_CALC, DONE, DONE], tokens=12_000)
    usual = GroqInferenceProvider.generate

    async def generate(self: object, request: object) -> object:
        reply = await usual(self, request)
        if request.max_output_tokens <= 1_500:  # Its thoughts alone need more than that.
            return reply.model_copy(update={"finish_reason": "length", "content": "<think>hm"})
        return reply

    monkeypatch.setattr(GroqInferenceProvider, "generate", generate)
    run_fix(Terminal(production_db, repo))
    sizes = [call["max_tokens"] for call in client.sent]
    assert sizes.count(1_500) <= 1, sizes


def test_short_waits_do_not_add_up_for_small_jobs(production_db: Session) -> None:
    from datetime import UTC, datetime, timedelta

    from app.database.models import RateLimitEvent
    from app.inference.rate_limiter import RateLimiter

    now = datetime.now(UTC)
    for minutes in (20, 15, 10, 5):
        production_db.add(
            RateLimitEvent(
                provider_type="groq", model_id="m", limit_type="429", response_code=429,
                retry_after_seconds=30.0, snapshot_json={},
                observed_at=now - timedelta(minutes=minutes),
            )
        )  # fmt: skip
    production_db.commit()
    limiter = RateLimiter(production_db)
    assert limiter.cooldown_until("groq", "m") is None
    limiter.record_rate_limit(provider_type="groq", model_id="m", retry_after_seconds=30)
    wait = RateLimiter(production_db).cooldown_until("groq", "m") - datetime.now(UTC)
    assert 25 < wait.total_seconds() < 31


def test_a_limit_without_a_time_is_not_waited_for_long(
    repo: Path, agents: Path, senior, production_db: Session, clock: Clock
) -> None:
    class Vague(Exception):
        status_code = 429
        response = None

    senior(*[Vague("limit")] * 9)
    install_fake_agent(agents, "copilot", [EDIT])
    out = run_fix(Terminal(production_db, repo))
    assert "copilot takes over" in out and clock.now < 90, (clock.now, out)


def test_old_results_are_not_sent_again_and_again(
    repo: Path, senior, production_db: Session, clock: Clock
) -> None:
    for number in range(12):
        (repo / "src" / f"m{number}.py").write_text("value = 1\n" * 800)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "many")
    git(repo, "commit", "-q", "--allow-empty", "-m", "small")
    client = senior()
    reads = [{"action": "read_file", "path": f"src/m{number}.py"} for number in range(12)]
    on_a_plan(client, clock, [*reads, EDIT_CALC, DONE])
    run_fix(Terminal(production_db, repo))
    sizes = [sum(len(m["content"]) for m in call["messages"]) for call in client.sent]
    assert len(sizes) == 14 and max(sizes) < 60_000 and sum(sizes) / 3.7 < 130_000, sizes
    assert "m11.py" in client.sent[-2]["messages"][-1]["content"], "the newest is always there"


def test_a_change_that_fits_is_reviewed_after_a_refusal(
    repo: Path, senior, production_db: Session, clock: Clock
) -> None:
    (repo / "src" / "wide.py").write_text("".join(f"value_{n} = {n}\n" for n in range(900)))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "wide")
    client = senior()
    refused = on_a_plan(client, clock, [FINE], tokens=12_000)
    assert review(repo, production_db, client)[0] == "COMPLETED"
    assert refused == ["size"]


def test_finished_work_of_an_earlier_agent_is_seen(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    text = "Added sub.\n\nYou've hit your usage limit. Resets in 2h"
    install_fake_agent(agents, "copilot", [{"write": {"src/calc.py": SUB}, "say": text}])
    client = senior(READ, DONE)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    term.type("/run --scope src/")
    assert used(production_db) == ["copilot", NAME] and len(client.sent) == 2
    change = production_db.query(IntegrationProposal).one()
    assert change.status == "READY_FOR_REVIEW" and "+def sub" in change.diff_text


class TooLarge(Exception):
    status_code = 413
    response = None


def test_a_request_that_the_plan_refuses_is_made_smaller(
    repo: Path, senior, production_db: Session
) -> None:
    long_file(repo)
    refused = TooLarge("Request too large: tokens per minute (TPM): Limit 12000, Requested 17348")
    client = senior(
        {"action": "read_file", "path": "src/long.py"}, refused,
        {"action": "read_file", "path": "src/long.py"}, FINE,
    )  # fmt: skip
    assert review(repo, production_db, client)[0] == "COMPLETED"
    limits = [call["max_tokens"] for call in client.sent]
    assert limits[0] == 8000 and limits[-1] < 3000


# -- the approval during a step ----------------------------------------------------------------


@pytest.mark.parametrize("why", ["cost", "withdrawn"])
def test_an_approval_that_ends_stops_the_model_at_once(
    why: str, repo: Path, agents: Path, senior, production_db: Session, production_engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from app.database.session import create_session_factory
    from app.inference.providers.groq.adapter import GroqInferenceProvider

    client = senior(READ, READ, READ, EDIT_CALC, DONE)
    usual = GroqInferenceProvider.generate

    async def generate(self: object, request: object) -> object:
        reply = await usual(self, request)
        if len(client.sent) == 2 and why == "cost":
            reply.usage.actual_cost_usd = 0.01
        elif len(client.sent) == 2:
            with create_session_factory(production_engine)() as other:
                withdraw_approvals(other, "groq", "big-70b")
        return reply

    monkeypatch.setattr(GroqInferenceProvider, "generate", generate)
    install_fake_agent(agents, "copilot", [EDIT])
    out = run_fix(Terminal(production_db, repo))
    assert len(client.sent) == 2, "not one request more"
    assert "not allowed at senior level any more" in out and "copilot takes over" in out, out
    production_db.expire_all()
    assert senior_names(production_db) == []


# -- Gemini ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("quota", "delay", "wait", "daily"),
    [
        ("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "21s", 21.6, False),
        ("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "38s", 3600.0, True),
    ],
)
def test_gemini_limits_are_read(quota: str, delay: str, wait: float, daily: bool) -> None:
    from app.inference.providers.gemini.adapter import GeminiInferenceProvider

    text = (
        "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'You exceeded your current "
        f"quota. Please retry in 21.6s.', 'details': [{{'quotaId': '{quota}'}}, "
        f"{{'@type': 'type.googleapis.com/google.rpc.RetryInfo', 'retryDelay': '{delay}'}}]}}}}"
    )
    info = GeminiInferenceProvider(api_key="x")._convert_error(Exception(text)).info
    assert info.rate_limited and info.retry_after_seconds == pytest.approx(wait)
    assert info.quota_exhausted is daily


def test_gemini_says_when_an_answer_was_cut_off() -> None:
    from app.inference.providers.gemini.mapper import map_gemini_finish, read_gemini_limit

    def answer(reason: object) -> object:
        return SimpleNamespace(candidates=[SimpleNamespace(finish_reason=reason)])

    assert map_gemini_finish(answer(SimpleNamespace(name="MAX_TOKENS"))) == "length"
    assert map_gemini_finish(answer("STOP")) == "stop"
    assert map_gemini_finish(SimpleNamespace()) == "stop"
    assert read_gemini_limit("retry in 1h2m3.5s") == (pytest.approx(3723.5), False)
    assert read_gemini_limit("nothing about it") == (None, False)


def test_local_only_and_withdrawn_models_are_not_asked(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    client = senior()
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type("/mode LOCAL_ONLY")
    term.type(FIX)
    assert "uses none" in said(term, f"/run {NAME} --scope src/")
    assert "Changed: src/calc.py" in said(term, "/run --scope src/")
    assert client.sent == [] and used(production_db) == ["copilot"]
    withdraw_approvals(production_db, "groq", "big-70b")
    assert "Unknown coding agent" in said(term, f"/run {NAME}")


def test_usage_keeps_them_apart_from_paid_seniors(
    repo: Path, senior, production_db: Session
) -> None:
    from app.observability.performance import measure
    from app.services.project_service import ensure_project

    senior(EDIT_CALC, DONE)
    term = Terminal(production_db, repo)
    run_fix(term)
    found = measure(production_db, ensure_project(production_db, repo))
    assert (found.api_seniors.turns, found.api_seniors.tokens) == (1, 2000)
    assert found.senior.turns == 0 and found.inference.turns == 0, "counted once"
    assert production_db.query(WorkerRun).count() == 2
    assert "API models at senior level: 1 turns, 2,000 tokens" in said(term, "/usage")


def test_a_baseline_is_done_by_coding_agents_alone(
    repo: Path, agents: Path, senior, production_db: Session
) -> None:
    client = senior()
    install_fake_agent(agents, "copilot", [{"say": QUOTA}])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.shell.run_objective(FIX, scope="src/", senior_only=True)
    assert client.sent == [] and used(production_db) == ["copilot"]


def test_it_works_without_any_coding_agent(repo: Path, senior, production_db: Session) -> None:
    senior(EDIT_CALC, DONE)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    assert term.shell.run_objective(FIX, scope="src/") == 0
    assert used(production_db) == [NAME]
    steps = production_db.query(Task).filter(Task.status == "RUNNING").count()
    assert steps == 0


@pytest.mark.parametrize(("answer", "marked"), [("y", [NAME]), ("n", [])])
def test_a_person_marks_a_model_at_the_terminal(
    answer: str, marked: list[str], tmp_path: Path, home: Path, open_terminal
) -> None:
    from app.database.session import create_agentos_engine, create_session_factory

    engine = create_agentos_engine(cli_database=home / "agentos.db")
    with create_session_factory(engine)() as db:
        InferenceModelRegistry(db).upsert_model(hosted(model="big-70b"))
        words = ("models", "allow", "groq", "big-70b", "--senior")
        term = open_terminal(tmp_path, *words, columns=100)
        asked = " ".join(term.expect("Esc not now").split())
        assert "At senior level they also write plans" in asked and "32,000 tokens" in asked
        assert "You still approve every merge" in asked
        time.sleep(0.35)  # As long as a person needs at least.
        term.type(answer + "\n")
        term.wait()
        db.expire_all()
        assert senior_names(db) == marked
    engine.dispose()


def test_no_wait_goes_beyond_the_time_of_a_step(clock: Clock, production_db: Session) -> None:
    import asyncio

    from app.providers.api_senior import adapter

    model = adapter.ApiSeniorProvider(NAME, lambda: production_db)
    turn = adapter._Turn(config={}, writes=False, pace=60.0, sent_at=[850.0], deadline=900.0)
    clock.now = 850.0
    with pytest.raises(adapter._LimitError):
        asyncio.run(model._keep_pace(turn))
    assert clock.now == 850.0, "it leaves at once instead of waiting in vain"
    turn.deadline = 1000.0
    asyncio.run(model._keep_pace(turn))
    assert clock.now == 910.0


def test_a_senior_waits_as_long_as_the_provider_says(production_db: Session) -> None:
    from datetime import UTC, datetime

    from app.inference.rate_limiter import RateLimiter

    for doubles, longest in ((False, 51), (True, 101)):
        limiter = RateLimiter(production_db, double_repeats=doubles)
        for _ in range(2):
            limiter.record_rate_limit(
                provider_type="groq", model_id=f"m-{doubles}", retry_after_seconds=50
            )
        until = limiter._recorded("groq", f"m-{doubles}")
        wait = (until - datetime.now(UTC)).total_seconds()
        assert longest - 5 < wait < longest, doubles


class Overloaded(Exception):
    status_code = 503
    response = None


def test_an_overloaded_senior_waits_a_little_and_goes_on(
    repo: Path, senior, production_db: Session, clock: Clock
) -> None:
    # Three attempts make one request, so this is one that failed and one that worked.
    senior(*[Overloaded("high demand")] * 3, EDIT_CALC, DONE)
    out = run_fix(Terminal(production_db, repo))
    assert "Changed: src/calc.py" in out and "because it is overloaded" in out, out
    assert clock.now < 60


def test_an_overloaded_senior_hands_over(
    repo: Path, agents: Path, senior, production_db: Session, clock: Clock
) -> None:
    client = senior(*[Overloaded("high demand")] * 30)
    install_fake_agent(agents, "copilot", [EDIT])
    out = run_fix(Terminal(production_db, repo))
    assert "copilot takes over" in out and "is overloaded" in out, out
    assert clock.now < 200 and len(client.sent) <= 9, (clock.now, len(client.sent))


def test_a_senior_that_never_answers_hands_over(
    repo: Path, agents: Path, senior, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from app.inference import worker_pool
    from app.providers.api_senior import adapter

    client = senior()

    async def silence(**_kwargs: object) -> object:
        client.sent.append({})
        await asyncio.sleep(3600)

    client.chat.completions.with_raw_response.create = silence
    monkeypatch.setattr(worker_pool, "GRACE_SECONDS", 0.1)
    monkeypatch.setattr(adapter, "LONGEST_ANSWER", 0.2)
    install_fake_agent(agents, "copilot", [EDIT])
    out = run_fix(Terminal(production_db, repo))
    assert "copilot takes over" in out and "is overloaded" in out, out
    assert len(client.sent) == 1
