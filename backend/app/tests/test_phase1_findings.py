# ruff: noqa: F811 - fixtures of other test files are used by name
"""Phase 1 of PLAN_OF_ACTIONS.md: what the reviews of 22 December found (IDs F-01 to F-22)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from sqlalchemy.orm import Session

from app.database.models import IntegrationProposal, WorkerRun
from app.inference.providers.openrouter.adapter import OpenRouterInferenceProvider
from app.inference.rate_limiter import RateLimiter
from app.inference.registry import InferenceModelRegistry
from app.security.plain_error import plain_error
from app.tests.fake_agent import install_fake_agent
from app.tests.test_free_models import LLAMA, allow, approved_models, hosted
from app.tests.test_offline_gate6_second_look import waiting_change
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401

OTHER = "def add(a, b):\n    return b + a\n\n\ndef sub(a, b):\n    return -(b - a)\n"
RESOLVED = FIXED + "# resolved by hand\n"


def cut_off(term: Terminal, db: Session) -> IntegrationProposal:
    """A merge that AgentOS had announced when its process went away."""
    from app.database.models import TaskCheckpoint

    proposal = db.query(IntegrationProposal).one()
    term.type(f"/approve {proposal.id[:8]} --accept-unverified --yes")
    proposal.status = "MERGE_IN_PROGRESS"
    for row in db.query(TaskCheckpoint).filter_by(checkpoint_type="proposal_work"):
        row.payload_json = {**row.payload_json, "owner": "999999@gone"}
    db.commit()
    return proposal


# F-01
@pytest.mark.parametrize("case", ["conflict", "clean", "staged"])
def test_a_merge_of_the_same_change_by_a_person_is_left_alone(
    case: str, repo: Path, agents: Path, production_db: Session
) -> None:
    term = waiting_change(repo, agents, production_db)
    proposal = cut_off(term, production_db)
    calc = repo / "src" / "calc.py"
    if case == "conflict":
        calc.write_text(OTHER)
        git(repo, "commit", "-qam", "other")
    with pytest.raises(Exception) if case == "conflict" else _nothing():
        git(repo, "merge", "-q", "--no-commit", "--no-ff", proposal.source_branch)
    if case == "conflict":
        calc.write_text(RESOLVED)
        git(repo, "add", "src/calc.py")
    elif case == "staged":
        # Even with the message that AgentOS uses, staged work of the person must stay.
        message = f"AgentOS integrate proposal {proposal.id[:8]} (a -> b)\n"
        (repo / ".git" / "MERGE_MSG").write_text(message)
        (repo / "README.md").write_text("an hour of work\n")
        git(repo, "add", "README.md")
    kept = (calc.read_text(), (repo / "README.md").read_text(), git(repo, "write-tree"))
    said = " ".join(Terminal(production_db, repo).buffer.getvalue().split())
    assert git(repo, "rev-parse", "MERGE_HEAD") == proposal.head_commit
    assert (calc.read_text(), (repo / "README.md").read_text(), git(repo, "write-tree")) == kept
    assert "A merge is still open" in said, said
    production_db.expire_all()
    assert proposal.status == "READY_FOR_REVIEW"


def test_the_own_untouched_merge_is_cleared(
    repo: Path, agents: Path, production_db: Session
) -> None:
    term = waiting_change(repo, agents, production_db)
    proposal = cut_off(term, production_db)
    message = f"AgentOS integrate proposal {proposal.id[:8]} (a -> b)"
    git(repo, "merge", "-q", "--no-commit", "--no-ff", "-m", message, proposal.head_commit)
    Terminal(production_db, repo)
    assert not (repo / ".git" / "MERGE_HEAD").exists()
    assert git(repo, "status", "--porcelain") == ""


class _nothing:
    def __enter__(self) -> None: ...

    def __exit__(self, *_args: object) -> None: ...


# F-22
def test_a_later_revert_is_reported_and_so_is_its_own_revert(
    repo: Path, agents: Path, production_db: Session
) -> None:
    term = waiting_change(repo, agents, production_db)
    proposal = production_db.query(IntegrationProposal).one()
    term.type(f"/approve {proposal.id[:8]} --accept-unverified --yes")
    term.type(f"/apply {proposal.id[:8]} --allow-protected --yes")

    def opened() -> str:
        text = " ".join(Terminal(production_db, repo).buffer.getvalue().split())
        production_db.expire_all()
        return text

    assert "Taken back" not in opened()
    git(repo, "revert", "-m", "1", "--no-edit", proposal.merge_commit)
    assert "Taken back in 'main' by commit" in opened()
    assert proposal.error_message and proposal.status == "MERGED"
    assert "Taken back" not in opened(), "it is said once"
    git(repo, "revert", "--no-edit", "HEAD")
    assert "in the project again" in opened() and proposal.error_message is None


# F-07
def test_a_busy_provider_is_asked_once_and_not_again_in_the_next_step(
    production_db: Session,
) -> None:
    from app.inference.base import InferenceError
    from app.inference.mock_provider import MockInferenceProvider
    from app.inference.schemas.request import ChatMessage, RoutingRequirement
    from app.inference.schemas.response import InferenceErrorInfo
    from app.inference.worker_pool import InferenceWorkerPool

    asked: list[str] = []

    class Busy(MockInferenceProvider):
        provider_type = "groq"

        async def generate(self, request):
            asked.append(request.model_id)
            info = InferenceErrorInfo(
                provider_type="groq",
                code="rate_limited",
                message="busy",
                status_code=429,
                retryable=True,
                rate_limited=True,
            )
            raise InferenceError(info)

    names = ["a-8b", "b-8b", "c-8b", "d-8b"]
    for name in names:
        InferenceModelRegistry(production_db).upsert_model(hosted(model=name))
    allow(production_db, "groq", *names)

    def step() -> None:
        pool = InferenceWorkerPool(production_db, {"groq": Busy()})  # Every step makes its own.
        need = RoutingRequirement(task_type="general_reasoning", max_output_tokens=64)
        messages = [ChatMessage(role="user", content="Hi")]
        with pytest.raises(Exception):  # noqa: B017 - busy, or no model left
            asyncio.run(pool.execute_routed(requirement=need, messages=messages))

    step()
    assert len(asked) == 2, "two busy models mean that the account is at its limit"
    step()
    assert len(asked) == 2
    assert production_db.query(WorkerRun).count() == 2


def test_repeated_limits_double_the_pause(production_db: Session) -> None:
    first = RateLimiter(production_db)
    ends = []
    for _ in range(3):
        first.record_rate_limit(provider_type="groq", model_id="m", retry_after_seconds=10)
        ends.append(RateLimiter(production_db).cooldown_until("groq", "m"))
    assert 9 < (ends[1] - ends[0]).total_seconds() < 12
    assert 19 < (ends[2] - ends[1]).total_seconds() < 22
    assert RateLimiter(production_db).cooldown_until("groq", "other") is None
    assert RateLimiter(production_db).cooldown_until("gemini", "m") is None


# F-09
def test_an_approval_ends_when_the_key_in_the_environment_changes(
    production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "first-made-up-key")
    InferenceModelRegistry(production_db).upsert_model(hosted())
    allow(production_db)
    assert ("groq", LLAMA) in approved_models(production_db)
    monkeypatch.setenv("GROQ_API_KEY", "second-made-up-key")
    assert approved_models(production_db) == {}
    monkeypatch.setenv("GROQ_API_KEY", "first-made-up-key")
    assert ("groq", LLAMA) in approved_models(production_db)
    monkeypatch.delenv("GROQ_API_KEY")
    assert approved_models(production_db) == {}
    dump = "\n".join(production_db.connection().connection.iterdump())
    assert "made-up-key" not in dump


# F-15
@pytest.mark.parametrize("status", [401, 403, 500, 200])
def test_openrouter_says_when_the_key_is_wrong(status: int) -> None:
    healthy = status == 200

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/key"):
            return httpx.Response(status, json={"data": {}})
        return httpx.Response(200, json={"data": []})

    async def check():
        transport = httpx.MockTransport(answer)
        async with httpx.AsyncClient(base_url="https://x.test/v1", transport=transport) as client:
            return await OpenRouterInferenceProvider(
                api_key="made-up", client=client
            ).health_check()

    health = asyncio.run(check())
    assert health.authenticated is healthy and (health.status == "HEALTHY") is healthy
    said = {200: "reachable", 500: "could not check the key (HTTP 500)"}
    assert said.get(status, "does not accept this key") in health.message, health.message


# F-16
@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("{'code': -32000, 'message': 'Not signed in'}", "Not signed in"),
        ('{"error": {"message": "No such \\"model\\"", "code": 4}}', 'No such "model"'),
        ("Connection refused", "Connection refused"),
    ],
)
def test_errors_are_shown_as_sentences(raw: str, shown: str) -> None:
    assert plain_error(raw) == shown


# F-18
def test_a_crash_passes_the_step_on(repo: Path, agents: Path, production_db: Session) -> None:
    install_fake_agent(agents, "agy", [])
    (agents / "agy").write_text("#!/bin/sh\nexit 3\n")
    install_fake_agent(agents, "copilot", [{"say": "It adds both numbers."}])
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    out = term.type("/run")
    assert "copilot takes over" in out and "It adds both numbers." in out, out


# F-21
def test_a_folder_with_a_space_can_be_named(
    repo: Path, agents: Path, production_db: Session
) -> None:
    (repo / "my code").mkdir()
    git(repo, "mv", "src/calc.py", "my code/calc.py")
    git(repo, "commit", "-qm", "move")
    edit = {"write": {"my code/calc.py": FIXED}}
    install_fake_agent(agents, "copilot", [edit])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    out = " ".join(term.type("/run copilot").split())
    assert "--scope 'my code/,tests/'" in out, out
    assert "Proposal" in term.type("/run copilot --scope 'my code/,tests/'")
