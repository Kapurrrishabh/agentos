# ruff: noqa: F811 - fixtures of other test files are used by name
"""Any task, not only code: a lead divides, free models make, AgentOS measures, the lead judges."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.core.media import read_media
from app.database.models import (
    IntegrationProposal,
    ProposalStatus,
    ProviderTurn,
    Task,
    Workspace,
)
from app.delegation.patch import Edit, PatchError, PatchProposal, new_contents
from app.models.provider import (
    ProviderExecutionResult,
    ProviderUsage,
    TokenCounts,
    observed_provider_usage,
    of_one_turn,
    together,
)
from app.orchestration.contract import contract_of
from app.orchestration.outcome import (
    Condition,
    Finding,
    asked_for,
    both_sides,
    measure,
    plain_limits,
    script_of,
    sound_condition,
    sound_program,
    unsupported_numbers,
    with_room,
    word_for_word,
)
from app.orchestration.subject import is_code_work
from app.orchestration.tree import read_tree, readable_plan, with_free_names
from app.security.pages import markdown_is_quiet, page_is_quiet, points_outside
from app.security.sandbox import has_sandbox, missing_imports, sandboxed
from app.services.coding_run_service import (
    _file_texts,
    split_edits,
    still_wrong,
)
from app.services.outcomes import shown_with
from app.services.request_reader import _file_of
from app.services.surroundings import (
    about_files,
    about_programs,
    changed_since,
    facts_and_rest,
    facts_shown,
    packages_of,
    python_of,
)
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_orchestration import SlowGroq, groq, keychain  # noqa: F401
from app.tests.test_workflow_end_to_end import Terminal, agents, git  # noqa: F401
from app.workforce.orchestrator import _select_workflow_id

# -- measuring ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rule", "value", "text", "met"),
    [
        ("max_words", 3, "# One\n\ntwo [three](https://a.example/b)", True),
        ("max_words", 3, "one two three four", False),
        ("min_words", 4, "बचत करना आसान है", True),  # Vowel signs are no words of their own.
        ("max_words", 4, "बचत करना आसान है", True),
        ("max_spoken_seconds", 2, "# Title\n[Music fades in]\nJust five words are spoken.", True),
        ("max_spoken_seconds", 1, "Now it is ten words long, and that takes four.", False),
        ("ends_with", "?", "Hello.\n\n**What do you think?**\n", True),
        ("ends_with", "?", "What do you think?\n\n#money", False),
        ("starts_with", "Dear", "Dear Ana,\n\nhello", True),
        ("contains", ["CSV", "offline"], "It reads csv files  and works\noffline.", True),
        ("contains", ["CSV", "offline"], "It reads csv files.", False),
        ("not_contains", ["art"], "Start now", True),  # Only a part of a longer word.
        ("not_contains", ["revolutionary"], "A Revolutionary tool", False),
        ("min_items", 3, "- a\n- b\n3. c", True),
        ("alphabet", "Devanagari", "बचत करना आसान है (UPI)", True),
        ("alphabet", "Devanagari", "Saving is easy", False),
        ("valid_json", None, '{"a": 1}', True),
        ("valid_json", None, "{a: 1}", False),
        ("columns", ["month", "total"], "month,total\n2026-01,5\n", True),
        ("columns", ["month", "total"], "total,month\n5,2026-01\n", False),
        ("max_rows", 1, "month,total\n2026-01,5\n2026-02,6\n", False),
    ],
)
def test_conditions_are_measured_as_a_person_would(
    rule: str, value: object, text: str, met: bool
) -> None:
    condition = sound_condition({"file": "a.txt", "rule": rule, "value": value})
    assert condition is not None
    (found,) = measure([condition], {"a.txt": text}.get)
    assert found.met is met, found


def test_what_cannot_be_measured_is_never_called_met(tmp_path: Path) -> None:
    (tmp_path / "a.mkv").write_bytes(b"\x1aE\xdf\xa3 not read here")
    conditions = [
        Condition(file="a.mkv", rule="max_seconds", value=5),
        Condition(file="gone.md", rule="max_words", value=5),
    ]
    found = measure(conditions, lambda n: path if (path := tmp_path / n).exists() else None)
    assert [item.met for item in found] == [None, False]
    assert "not measured" in str(found[0]) and "no such file" in str(found[1])


def _box(name: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", len(body) + 8, name) + body


def _track(kind: bytes, width: int = 0, height: int = 0) -> bytes:
    head = bytes(76) + struct.pack(">II", width << 16, height << 16)
    handler = bytes(8) + kind + bytes(12)
    return _box(b"trak", _box(b"tkhd", head) + _box(b"mdia", _box(b"hdlr", handler)))


def _video(seconds: float, *tracks: bytes) -> bytes:
    times = bytes(12) + struct.pack(">II", 1000, int(seconds * 1000)) + bytes(80)
    return _box(b"ftyp", b"isom") + _box(b"moov", _box(b"mvhd", times) + b"".join(tracks))


def test_media_is_read_from_its_header(tmp_path: Path) -> None:
    clip = tmp_path / "a.mp4"
    clip.write_bytes(_video(12.5, _track(b"vide", 1080, 1920), _track(b"soun")))
    facts = read_media(clip)
    assert str(facts) == "12.5 seconds, 1080x1920, video, sound"
    rules = [("max_seconds", 12.5), ("width", 1080), ("has_sound", None), ("has_subtitles", None)]
    conditions = [Condition(file="a.mp4", rule=rule, value=value) for rule, value in rules]
    assert [item.met for item in measure(conditions, lambda _n: clip)] == [True, True, True, False]
    with wave.open(str(tmp_path / "a.wav"), "wb") as sound:
        sound.setparams((1, 2, 8000, 0, "NONE", ""))
        sound.writeframes(bytes(8000 * 2 * 3))
    assert read_media(tmp_path / "a.wav").seconds == 3
    for broken in (b"", b"\0" * 40, _video(1)[:30], struct.pack(">I4s", 4, b"moov") * 9):
        clip.write_bytes(broken)
        assert read_media(clip) is None
        (found,) = measure([Condition(file="a.mp4", rule="width", value=1080)], lambda _n: clip)
        assert found.met is False and "cannot be opened" in str(found)


@pytest.mark.parametrize(
    "raw",
    [
        {"file": "../a.md", "rule": "exists"},
        {"file": "/etc/hosts", "rule": "exists"},
        {"file": "a.md", "rule": "is_beautiful"},
        {"file": "a.md", "rule": "max_words", "value": "many"},
        {"file": "a.md", "rule": "max_words", "value": True},
        {"file": "a.md", "rule": "contains", "value": []},
        {"file": "a.png", "rule": "width", "value": 0},
        {"file": "a.md", "rule": "has_sound", "value": False},
        "max 5 words",
    ],
)
def test_a_condition_without_sense_is_left_out(raw: object) -> None:
    assert sound_condition(raw) is None


def test_speaking_time_is_an_estimate_and_says_what_is_missing() -> None:
    """47 instead of 48 seconds cost another answer of a senior."""

    def spoken(words: int, rule: str, value: int) -> Finding:
        return measure(
            [Condition(file="a.md", rule=rule, value=value)], lambda _n: "word " * words
        )[0]

    assert spoken(118, "min_spoken_seconds", 48).met is True
    short = spoken(100, "min_spoken_seconds", 48)
    assert short.met is False and "it needs about 20 more" in short.found
    long = spoken(180, "max_spoken_seconds", 60)
    assert long.met is False and "it needs about 30 fewer" in long.found
    opens = {"file": "a.md", "rule": "opens", "because": "Open with a question"}
    assert sound_condition(opens) is None and sound_condition({**opens, "file": "a.png"})


def test_seconds_of_a_text_are_those_it_takes_to_say_it() -> None:
    raw = {"rule": "max_seconds", "value": "60"}
    script = sound_condition({"file": "scripts/a.md", **raw})
    clip = sound_condition({"file": "out/a.mp4", **raw})
    assert script is not None and clip is not None
    assert (script.rule, clip.rule) == ("max_spoken_seconds", "max_seconds")


def test_a_length_without_at_most_has_two_sides() -> None:
    def limits(because: str) -> list[tuple[str, float]]:
        one = Condition(file="a.md", rule="max_spoken_seconds", value=60, because=because)
        return [(item.rule, item.value) for item in both_sides([one])]

    assert limits("a 60 second script") == [
        ("max_spoken_seconds", 60),
        ("min_spoken_seconds", 48),
    ]
    assert limits("at most 60 seconds") == [("max_spoken_seconds", 60)]

    rules = ("min_spoken_seconds", "max_spoken_seconds")
    exact = with_room([Condition(file="a.md", rule=rule, value=30) for rule in rules])
    assert [item.value for item in exact] == [24, 33], "nobody speaks for exactly 30 seconds"
    apart = [
        Condition(file="a.md", rule=rule, value=n) for rule, n in zip(rules, (20, 60), strict=True)
    ]
    assert with_room(apart) == apart


def test_a_program_stays_in_the_folder() -> None:
    assert sound_program({"argv": ["python3", "a.py"], "creates": ["out/a.mp4"]}) is not None
    for bad in ({"needs": ["../secret"]}, {"creates": ["/tmp/a"]}, {"argv": []}, {"argv": ["a\0"]}):
        assert sound_program({"argv": ["python3"], **bad}) is None


def test_only_what_the_person_said_is_a_condition() -> None:
    request = "Write a post of at most 120 words. End with a question."
    wanted = [
        Condition(file="a.md", rule="max_words", value=120, because="at most 120 words"),
        Condition(file="a.md", rule="min_words", value=80, because="should be long enough"),
        Condition(file="a.md", rule="contains", value=["#ad"], because=""),
    ]
    assert asked_for(wanted, request) == wanted[:1]


def test_a_meaning_is_not_a_word_that_has_to_be_there() -> None:
    """A right Hindi script was sent back because the English word "offline" was not in it."""
    wish = "Say that it works offline and costs 5 euros. End with 'Try it today' and a question"
    asked = [
        Condition(file="a.md", rule="contains", value=["offline", "5 euros"]),
        Condition(file="a.md", rule="ends_with", value="Try it today"),
        Condition(file="a.md", rule="ends_with", value="?"),
        Condition(file="a.md", rule="starts_with", value="Question"),
        Condition(file="a.md", rule="max_words", value=9),
    ]
    kept, meant = word_for_word(asked, wish)
    assert [item.value for item in kept] == [["5 euros"], "Try it today", "?", 9]
    assert meant == [("a.md", "offline"), ("a.md", "Question")]


def test_numbers_without_a_source_are_found() -> None:
    facts = "Launched in 2024. 1,200 people use it."
    text = (
        "Since 2024, 1200 people save 87% of their time. 3 tips. It costs $5, see https://a.b/999"
    )
    assert unsupported_numbers(text, facts) == ["87%", "$5"]


# -- which way a request goes -------------------------------------------------------------------


def _folder(root: Path, **files: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        path = root / name.replace("__", "/").replace("_dot_", ".")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "t")
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "add", ".")
    git(root, "commit", "-q", "--allow-empty", "-m", "start")
    return root


@pytest.mark.parametrize(
    ("request_", "in_texts", "in_code"),
    [
        ("Write a LinkedIn post about our app", "small_task", "small_task"),
        ("Write a blog post about password security", "small_task", "small_task"),
        ("Cut the silence out of talk.mp4 and add subtitles", "general_task", "general_task"),
        ("Sort my expenses.csv by month and make a chart", "general_task", "general_task"),
        ("What makes a good hook?", "general_question", "code_question"),
        ("Review my script.md", "general_review", "general_review"),
        ("Fix the crash in calc.py", "bug_investigation_repair", "bug_investigation_repair"),
        ("Build a command-line expense tracker", "feature_development", "feature_development"),
        ("Write a post command for the CLI", "feature_development", "feature_development"),
        ("Refactor the storage", "large_refactoring", "large_refactoring"),
        ("Update the README", "small_task", "documentation_generation"),
        ("Make a one-page website for the Lakeside Repair Cafe", "general_task", None),
        ("What should I cook tonight?", "general_question", None),
        ("Compare three laptops and recommend one", "general_question", None),
        ("Write a bug report template", "small_task", "small_task"),
        ("Write a test for my students about fractions", "small_task", "small_task"),
        ("Write tests for calc.py", "test_generation_coverage", "test_generation_coverage"),
        ("Write test questions for a driving licence", "small_task", "small_task"),
        ("Make a presentation about climate change", "general_task", "general_task"),
        ("Sort the files in this folder into subfolders", "general_task", None),
        ("Create an Excel of monthly expenses", "general_task", "general_task"),
        (
            "Create a list command that prints all notes",
            "feature_development",
            "feature_development",
        ),
        ("Add a report page to the app", "feature_development", "feature_development"),
        ("Make a website for my bakery", "general_task", "feature_development"),
        ("Compare SQLite and Postgres for our database", None, "architecture_research_design"),
    ],
)
def test_every_request_finds_its_way(
    request_: str, in_texts: str | None, in_code: str | None, tmp_path: Path
) -> None:
    texts = _folder(tmp_path / "texts", brand_dot_md="x", posts__a_dot_md="x")
    code = _folder(tmp_path / "code", src__calc_dot_py="x = 1", README_dot_md="x")
    assert in_texts in {None, _select_workflow_id(request_, texts)}
    assert in_code in {None, _select_workflow_id(request_, code)}


# -- the plan of a lead -------------------------------------------------------------------------


def test_access_rules_of_a_program_are_code_work(tmp_path: Path) -> None:
    from app.orchestration.contract import make_contract

    code = _folder(tmp_path / "blog", app_dot_py="x = 1\n", posts_dot_py="y = 2\n")
    notes = _folder(tmp_path / "notes", a_dot_md="x\n")
    wish = "Make sure only admins can edit posts, and log each change"
    assert is_code_work(wish, code)
    assert not is_code_work("Write a blog post about password security", code)
    assert not is_code_work("Write a blog post about password security", notes)
    task = Task(name="Make It", description=wish, role_required="maker")
    contract = make_contract(role="maker", text=wish, about_code=False)
    for files, risk in ((["posts/a.md"], "low"), (["app.py"], "high"), (["app/"], "high")):
        task.contract_json = contract.model_copy(update={"write_paths": files}).model_dump()
        assert contract_of(task).risk == risk, files


def tree(parts: list[dict], **more: object) -> dict:
    plan = {"parts": parts, **more}
    return {"say": f"Two short texts come out.\n\nTREE:\n```json\n{json.dumps(plan)}\n```"}


def part(title: str, *files: str, drafts: int = 1, after: tuple[str, ...] = ()) -> dict:
    job = f"Write {title} for the launch."
    return {"title": title, "files": [*files], "job": job, "drafts": drafts, "after": [*after]}


def test_a_plan_is_read_and_shown_to_a_person() -> None:
    plan = tree(
        [part("Post", "posts/a.md", drafts=2)],
        checks=[{"file": "posts/a.md", "rule": "max_words", "value": 50}, {"rule": "nonsense"}],
        questions=[{"file": "posts/a.md", "ask": "Is the tone friendly?"}, "?"],
        programs=[{"argv": ["python3", "make.py"], "creates": ["out/a.png"]}],
        later=["Write the newsletter"],
    )["say"]
    found = read_tree(plan)
    assert found is not None and len(found.outcome.conditions) == len(found.questions) == 1
    shown = readable_plan(plan)
    assert shown.startswith("Two short texts come out.")
    for line in ("- Post: posts/a.md (2 drafts)", "posts/a.md: at most 50 words", "newsletter"):
        assert line in shown
    assert "You are asked before each" in shown and '"job"' not in shown and "```" not in shown
    unusable = plan.replace('"parts"', '"party"')
    assert read_tree(unusable) is None and readable_plan(unusable) == "Two short texts come out."
    for broken in (plan[:-30], "TREE: none"):
        assert read_tree(broken) is None and readable_plan(broken) == broken


def test_a_plan_is_put_right_instead_of_thrown_away() -> None:
    """One part "Verify outputs" without a file made AgentOS refuse the whole plan of a video."""
    plan = tree(
        [
            part("Cut", "cut.py", "out/cut.mp4", "out/cuts.csv"),
            part("Verify", after=("Cut",)),
            part("Subtitles", "subs.srt", after=("Cut", "Verify", "Subtitles")),
            {**part("More", "cut.py", "notes.md"), "drafts": 9},
        ],
        programs=[{"argv": ["python3", "cut.py"], "creates": ["out/cut.mp4", "out/cuts.csv"]}],
    )["say"]
    found = read_tree(plan)
    assert found is not None
    assert [(item.title, item.files) for item in found.parts] == [
        ("Cut", ["cut.py", "notes.md"]),
        ("Subtitles", ["subs.srt"]),
    ]
    assert found.parts[1].after == ["Cut"] and "Write More for" in found.parts[0].job


@pytest.mark.parametrize(
    "module", ["app.cli", "app.services.outcomes", "app.core.dag_scheduler", "app.mcp.server"]
)
def test_each_part_can_be_loaded_first(module: str) -> None:
    """The tests all passed, and the program itself did not start: an import went in a circle."""
    done = subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        cwd=Path(__file__).parents[2], capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr[-800:]


def test_a_plan_for_something_new_overwrites_nothing() -> None:
    """Asked for new posts, Codex called one posts/first.md, which was there."""
    plan = tree(
        [part("Posts", "posts/first.md", "posts/second.md"), part("Calendar", "calendar.csv")],
        checks=[
            {"file": "calendar.csv", "rule": "contains", "value": ["posts/first.md"]},
            {"file": "posts/first.md", "rule": "max_words", "value": 100},
        ],
    )["say"]
    there = ["posts/first.md", "posts/first-2.md", "brand.md"]
    changed, new = with_free_names(plan, there, "Prepare the launch with three posts")
    assert new == {"posts/first.md": "posts/first-3.md"}
    found = read_tree(changed)
    assert found is not None
    assert found.parts[0].files == ["posts/first-3.md", "posts/second.md"]
    assert found.outcome.conditions[0].value == ["posts/first-3.md"]
    assert found.outcome.conditions[1].file == "posts/first-3.md"
    for wish in (
        "Rewrite all posts",
        "Shorten posts/first.md",
        "Write posts/first.md anew",
        "Add a call to action to each post",
        "Make every post funnier",
        "Put our new address into every text",
        "Turn all posts into a friendlier tone",
    ):
        assert with_free_names(plan, there, wish) == (plan, {}), wish
    for wish in (
        "Write three new posts for the launch, each post at most 60 words",
        "Write three posts in a short format",
        "Write a complete guide in three posts",
    ):
        assert with_free_names(plan, there, wish)[1] == new, wish


def test_a_script_that_nobody_writes_gets_a_part() -> None:
    """Codex made the report and the chart the parts, and nobody was to write the script."""
    program = {
        "argv": ["python3", "make_outputs.py"], "needs": ["sales.csv"],
        "creates": ["report.md", "chart.png"], "why": "Calculate the totals.",
    }  # fmt: skip
    jobs = [part("Report", "report.md"), part("Chart", "chart.png")]
    jobs[0]["job"] = "Total revenue and revenue per month, for my boss."
    found = read_tree(tree(jobs, programs=[program])["say"])
    assert found is not None and [item.files for item in found.parts] == [["make_outputs.py"]]
    assert "Total revenue and revenue per month" in found.parts[0].job
    whole = read_tree(tree([*jobs, part("Script", "make_outputs.py")], programs=[program])["say"])
    assert whole is not None and [item.title for item in whole.parts] == ["Script"]
    there = read_tree(tree([part("Text", "a.md")], programs=[program])["say"])
    assert there is not None and [item.files for item in there.parts] == [["a.md"]]


# -- the whole way ------------------------------------------------------------------------------


class Writers(SlowGroq):
    """Free models that read requests, write files, and judge the work of others."""

    def __init__(self) -> None:
        super().__init__("brand.md says that the tool is free and works offline.")
        self.texts: dict[str, list[str]] = {}
        self.read = {"file": "posts/new.md", "checks": [], "questions": []}
        self.says_no: list[int] = []
        self.jobs: list[str] = []
        self.judged: list[dict] = []
        answer = self.chat.completions.with_raw_response.create

        async def create(**kwargs: object) -> object:
            asked = str(kwargs["messages"][-1]["content"])
            reply = await answer(**kwargs)
            said = self._say(asked)
            if said is not None:
                reply.parse().choices[0].message.content = json.dumps(said)
            return reply

        self.chat.completions.with_raw_response.create = create

    def _say(self, asked: str) -> dict | None:
        packet = json.JSONDecoder().raw_decode(asked)[0] if asked.startswith("{") else {}
        if "rules" in packet and "reply_with_json_like" in packet:
            return self.read
        if "questions" in packet:
            self.judged.append(packet)
            numbers = [item["n"] for item in packet["questions"]]
            return {
                "answers": [{"n": n, "yes": n not in self.says_no, "why": "x"} for n in numbers]
            }
        if "child_task" not in packet:
            return None
        job = packet["child_task"]["objective"]
        for name, texts in self.texts.items():
            if f"Write only: {name}" in job or job.startswith(f"{name} is nearly right"):
                self.jobs.append(job)
                text = texts.pop(0) if len(texts) > 1 else texts[0]
                shown = {item["path"]: item["excerpt"] for item in packet["relevant_files"]}
                return {"summary": "s", "edits": [
                    {"path": name, "old_text": shown.get(name, ""), "new_text": text}
                ]}  # fmt: skip
        return None


@pytest.fixture
def writers(groq: SlowGroq, monkeypatch: pytest.MonkeyPatch) -> Writers:
    from app.inference.providers.groq.adapter import GroqInferenceProvider

    client = Writers()

    def adapters(*_args: object, **_kwargs: object) -> dict:
        return {"groq": GroqInferenceProvider(api_key="made-up", client=client)}

    monkeypatch.setattr("app.inference.discovery.build_default_inference_providers", adapters)
    return client


BRAND = "# Facts\n\nThe tool is free and works offline.\n"


@pytest.fixture
def texts(tmp_path: Path) -> Path:
    return _folder(tmp_path / "texts", brand_dot_md=BRAND, posts__a_dot_md="An old post.\n")


def work(term: Terminal, wish: str, *, mode: str = "AUTO_EDIT") -> str:
    term.type(f"/permission {mode}")
    term.shell.run_objective(wish, agent="copilot")
    return " ".join(term.buffer.getvalue().split())


def the_change(db: Session) -> IntegrationProposal:
    return db.query(IntegrationProposal).one()


def test_a_small_text_needs_one_turn_of_a_senior(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict
) -> None:
    writers.read = {
        "file": "posts/launch.md",
        "checks": [
            {"rule": "max_words", "value": 8, "because": "at most 8 words"},
            {"rule": "min_words", "value": 500, "because": "a really long one"},
        ],
        "questions": ["Is it friendly to beginners?"],
    }
    writers.texts = {"posts/launch.md": ["It is free and it works offline. Try it?"]}
    log = install_fake_agent(agents, "copilot", [{"say": "It is right."}, {"say": "Still right."}])
    out = work(Terminal(production_db, texts), "Write a post for the launch, at most 8 words")
    prompt, again = read_log(log, "prompt")
    assert "not as it was asked for" in again and "it has 9" in again, "it gets one more try"
    assert "NOT MET (it has 9)" in prompt, "the lead hears what is still wrong"
    assert "at least 500 words" not in prompt, "nobody asked for that"
    assert "Another draft of the same file" in prompt and "SECURITY" not in prompt
    assert "tests" not in prompt.partition("Results of the steps")[0].lower(), prompt
    change = the_change(production_db)
    assert change.changed_files_json == ["posts/launch.md"], out
    assert change.status == "CHECKS_FAILED" and "at most 8 words" in str(change.error_message)
    assert writers.judged[0]["questions"][0]["question"] == "Is it friendly to beginners?"


def test_a_condition_that_is_not_met_goes_back_down_first(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict
) -> None:
    check = {"rule": "max_words", "value": 4, "because": "at most 4 words"}
    writers.read = {"file": "posts/a.md", "checks": [check], "questions": []}
    writers.texts = {"posts/a.md": ["This one is much too long.", "Free and offline."]}
    log = install_fake_agent(agents, "copilot", [{"say": "It is right."}])
    work(Terminal(production_db, texts), "Shorten posts/a.md to at most 4 words")
    (prompt,) = read_log(log, "prompt")
    assert "at most 4 words - ok (it has 3)" in prompt, "a senior never saw the long one"
    change = the_change(production_db)
    assert change.status == "READY_FOR_REVIEW" and change.verification_json["all_passed"] is True
    checks = change.verification_json["checks"]
    assert [(item["check_type"], item["status"]) for item in checks] == [("condition", "PASSED")]


def test_a_lead_divides_and_a_second_model_judges(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict
) -> None:
    writers.texts = {
        "posts/one.md": ["Free for everyone in 2031.", "Free for everyone."],
        "posts/two.md": ["Works offline."],
    }
    writers.says_no = [2]
    plan = tree(
        [part("One", "posts/one.md"), part("Two", "posts/two.md")],
        checks=[
            {"file": "posts/one.md", "rule": "contains", "value": "Free"},
            {"file": "posts/two.md", "rule": "contains", "value": "offline"},
        ],
        questions=[
            {"file": "posts/one.md", "ask": "Is it friendly?"},
            {"file": "posts/two.md", "ask": "Does it say why?"},
        ],
    )
    log = install_fake_agent(agents, "copilot", [plan, {"say": "Both are right."}])
    out = work(Terminal(production_db, texts), "Write a series of posts for the launch")
    asked = writers.judged[0]
    assert "The tool is free" in asked["facts"], "it can only compare if it has the facts"
    assert sum("every claim" in item["question"] for item in asked["questions"]) == 2
    planning, judging = read_log(log, "prompt")
    assert "You lead free workers" in planning and "- brand.md" in planning
    assert "python3" in planning, "the lead knows what can run here"
    assert "Free models make: - One: posts/one.md" in out and '"parts"' not in out
    assert "+Free for everyone." in judging and "2031" not in judging, "it had no source"
    repairs = [job for job in writers.jobs if "is nearly right" in job]
    assert len(repairs) == 2 and any("Does it say why?" in job for job in repairs)
    assert all("Write a series of posts for the launch" in job or "nearly" in job
               for job in map(str, writers.sent) if "Write only" in job)  # fmt: skip
    change = the_change(production_db)
    assert sorted(change.changed_files_json) == ["posts/one.md", "posts/two.md"]
    assert change.verification_json["all_passed"] is True
    assert "affects security" not in out


def test_text_about_security_is_no_security_work(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict
) -> None:
    writers.read = {"file": "posts/pw.md", "checks": [], "questions": []}
    writers.texts = {"posts/pw.md": ["Use a long password."]}
    log = install_fake_agent(agents, "copilot", [{"say": "It is right."}])
    work(Terminal(production_db, texts), "Write a post about password security")
    assert writers.jobs, "free models may write about it"
    assert "has already made this change" in read_log(log, "prompt")[0]
    assert production_db.query(Task).filter_by(role_required="security_reviewer").count() == 0


# -- programs -----------------------------------------------------------------------------------

MAKE = (
    "from pathlib import Path\n"
    "text = Path('sales.csv').read_text().split()\n"
    "total = sum(int(line.split(',')[1]) for line in text[1:])\n"
    "Path('out').mkdir(exist_ok=True)\n"
    "Path('out/total.txt').write_text(f'Total {total}')\n"
    "Path('left.tmp').write_text('x')\n"
    "Path('sales.csv').write_text('broken')\n"
)


@pytest.mark.parametrize("allowed", [True, False])
def test_a_program_runs_only_after_a_yes_and_never_on_the_originals(
    allowed: bool, texts: Path, agents: Path, writers: Writers, production_db: Session,
    keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    sales = "month,amount\n1,20\n2,22\n"
    (texts / "sales.csv").write_text(sales)  # Git does not know it, as with a large clip.
    writers.texts = {"make.py": [MAKE]}
    program = {"argv": ["python3", "make.py"], "needs": ["sales.csv"], "creates": ["out/total.txt"]}
    plan = tree(
        [part("Script", "make.py")],
        checks=[{"file": "out/total.txt", "rule": "contains", "value": "Total 42"}],
        programs=[program],
    )
    install_fake_agent(agents, "copilot", [plan, {"say": "It is right.\n\nSECURITY: none"}])
    asked: list[str] = []

    def answer(approval: object) -> object:
        from app.workspaces.verification_approval import _issue_human_confirmation

        asked.append(approval.argv_redacted_preview)
        return _issue_human_confirmation(approval.id) if allowed else None

    monkeypatch.setattr("app.workspaces.verification.prompt_verification_approval", answer)
    term = Terminal(production_db, texts)
    monkeypatch.setattr(term.shell, "_human_actor", lambda: "t", raising=False)
    work(term, "Compute the total of sales.csv")
    change = the_change(production_db)
    if not asked:  # Without a terminal the program waits for the person.
        assert change.status == "CHECKS_FAILED" and "need your approval" in change.error_message
        term.shell.orchestrator  # noqa: B018
        from app.workspaces.proposals import IntegrationProposalService

        IntegrationProposalService(production_db).refresh_proposal(change.id, human_actor="t")
        production_db.refresh(change)
    assert asked == ["python3 make.py"]
    assert (texts / "sales.csv").read_text() == sales, "it only got a copy"
    assert change.verification_json["all_passed"] is allowed, change.verification_json
    if not allowed:
        assert change.status == "CHECKS_FAILED"
        return
    term.type(f"/approve {change.id[:8]} --yes")
    out = " ".join(term.type(f"/apply {change.id[:8]} --allow-protected --yes").split())
    assert "New in your folder: out/total.txt" in out, out
    assert (texts / "out" / "total.txt").read_text() == "Total 42"
    assert not (texts / "left.tmp").exists() and (texts / "make.py").exists()
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=texts, capture_output=True, text=True, check=True
    )
    assert "make.py" not in status.stdout


def test_a_result_never_replaces_a_file_of_the_person(
    production_db: Session, tmp_path: Path
) -> None:
    from app.database.models import Project
    from app.services.outcomes import deliver, results_folder

    root = tmp_path / "p"
    root.mkdir()
    project = Project(name="p", root_path=str(root))
    production_db.add(project)
    production_db.flush()
    task = Task(project_id=project.id, name="t", description="d", role_required="maker")
    production_db.add(task)
    production_db.commit()
    made = results_folder(project.id, task.id, create=True)
    (made / "cut.mp4").write_text("new")
    (made / "strange.txt").write_text("nobody measured this")
    (root / "cut.mp4").write_text("mine")
    known = {"cut.mp4": hashlib.sha256(b"new").hexdigest(), "strange.txt": "0" * 64}
    assert deliver(project, task, known) == ["cut (2).mp4"]
    assert (root / "cut.mp4").read_text() == "mine"
    assert (root / "cut (2).mp4").read_text() == "new"
    (root / "cut.mp4").write_text("new")
    assert deliver(project, task, known) == [], "it is there already"
    assert not (root / "strange.txt").exists()
    # A normal disk of a Mac takes "Cut.mp4" and "cut.mp4" for the same file.
    (root / "Talk.mp4").write_text("mine")
    (made / "talk.mp4").write_text("new")
    talk = {"talk.mp4": hashlib.sha256(b"new").hexdigest()}
    assert len(deliver(project, task, talk)) == 1
    assert (root / "Talk.mp4").read_text() == "mine"
    # A folder of the project that is a link leads somewhere else.
    (tmp_path / "elsewhere").mkdir()
    (root / "out").symlink_to(tmp_path / "elsewhere")
    (made / "out").mkdir()
    (made / "out" / "a.txt").write_text("new")
    left: list[str] = []
    linked = {"out/a.txt": hashlib.sha256(b"new").hexdigest()}
    assert deliver(project, task, linked, left) == [] and left == ["out/a.txt"], "and it is said"
    assert not list((tmp_path / "elsewhere").iterdir())


def with_a_person(
    term: Terminal, monkeypatch: pytest.MonkeyPatch, answers: list[bool]
) -> list[str]:
    """Someone sits at the terminal and answers when a program wants to run."""
    from app.workspaces.verification_approval import _issue_human_confirmation

    asked: list[str] = []

    def answer(approval: object) -> object:
        asked.append(approval.argv_redacted_preview)
        return _issue_human_confirmation(approval.id) if answers.pop(0) else None

    monkeypatch.setattr("app.workspaces.verification.prompt_verification_approval", answer)
    real = term.shell._agent_run
    monkeypatch.setattr(
        term.shell,
        "_agent_run",
        lambda agent, task, _human, **more: real(agent, task, True, **more),
    )
    return asked


def sales_plan() -> dict:
    program = {"argv": ["python3", "make.py"], "needs": ["sales.csv"], "creates": ["out/total.txt"]}
    return tree(
        [part("Script", "make.py")],
        checks=[{"file": "out/total.txt", "rule": "contains", "value": "Total 42"}],
        programs=[program],
    )


def test_a_program_that_crashes_goes_back_down_before_the_senior_judges(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The senior judged a script that had never run, and the first run then failed."""
    sales = "month,amount\n1,20\n2,22\n"
    (texts / "sales.csv").write_text(sales)
    crash = "from pathlib import Path\nPath('sales.csv').textsize()\n"
    writers.texts = {"make.py": [crash, MAKE]}
    log = install_fake_agent(
        agents, "copilot", [sales_plan(), {"say": "It is right.\n\nSECURITY: none"}]
    )
    term = Terminal(production_db, texts)
    asked = with_a_person(term, monkeypatch, [True, True])
    out = work(term, "Compute the total of sales.csv")
    assert "has no attribute 'textsize'" in writers.jobs[1], "it learns what went wrong"
    assert "out/total.txt: contains 'Total 42'" in writers.jobs[0], "and what is measured"
    judged = read_log(log, "prompt")[1]
    assert "Total 42" in judged and "already ran the program" in judged, "it sees the result"
    assert "It is run in the project folder as: python3 make.py" in judged
    assert "Of other packages this Python has only" in judged
    assert "+Path('out').mkdir" in judged and "sales.csv').textsize" not in judged
    change = the_change(production_db)
    assert change.verification_json["all_passed"] is True, change.verification_json
    assert change.changed_files_json == ["make.py"], "a first run loses and adds nothing"
    assert asked == ["python3 make.py"] * 2, "a version that was allowed needs no second yes"
    assert "exactly the version that you allowed" in out or "goes back to a free model" in out
    assert (texts / "sales.csv").read_text() == sales


@pytest.mark.parametrize(
    ("said", "reviews"),
    [("INPUT: reads the sales file", 0), ("ACCESS: it opens the invoices to everyone", 1)],
)
def test_a_script_that_reads_its_input_needs_no_security_review(
    said: str, reviews: int, texts: Path, agents: Path, writers: Writers,
    production_db: Session, keychain: dict,
) -> None:  # fmt: skip
    """Codex named the video that a script cuts as a danger, which cost a whole review."""
    (texts / "sales.csv").write_text("month,amount\n1,20\n2,22\n")
    writers.texts = {"make.py": [MAKE]}
    install_fake_agent(
        agents, "copilot", [sales_plan(), {"say": f"It is right.\n\nSECURITY: {said}"}]
    )
    out = work(Terminal(production_db, texts), "Compute the total of sales.csv")
    assert said.partition(": ")[2] in out, "the person is told in any case"
    steps = production_db.query(Task).filter_by(role_required="security_reviewer").count()
    assert steps == reviews


def test_nobody_is_asked_about_a_script_that_cannot_start(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    (texts / "sales.csv").write_text("month,amount\n1,20\n2,22\n")
    writers.texts = {"make.py": [f"import not_there_at_all\n{MAKE}"] * 3 + [MAKE]}
    log = install_fake_agent(
        agents, "copilot", [sales_plan(), {"say": "It is right.\n\nSECURITY: none"}]
    )
    term = Terminal(production_db, texts)
    asked = with_a_person(term, monkeypatch, [True, True])
    work(term, "Compute the total of sales.csv")
    assert any("imports not_there_at_all" in job for job in writers.jobs), writers.jobs[-1]
    assert asked == ["python3 make.py"], "only about the one that can start"
    assert "was not run yet" not in read_log(log, "prompt")[1]
    assert "Total 42" in read_log(log, "prompt")[1]


def test_a_no_to_the_first_run_is_no_yes_for_later(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    (texts / "sales.csv").write_text("month,amount\n1,20\n2,22\n")
    writers.texts = {"make.py": [MAKE]}
    log = install_fake_agent(
        agents, "copilot", [sales_plan(), {"say": "It is right.\n\nSECURITY: none"}]
    )
    term = Terminal(production_db, texts)
    asked = with_a_person(term, monkeypatch, [False, False])
    work(term, "Compute the total of sales.csv")
    assert "already ran" not in read_log(log, "prompt")[1]
    change = the_change(production_db)
    assert asked == ["python3 make.py"] * 2 and change.status == "CHECKS_FAILED"
    assert change.changed_files_json == ["make.py"]


def test_a_yes_is_for_the_files_and_not_for_who_saved_them(tmp_path: Path) -> None:
    from app.services.outcomes import version_of

    root = _folder(tmp_path / "p", kept_dot_md="old", gone_dot_md="x")
    before = version_of(root)
    (root / "kept.md").write_text("new")
    (root / "gone.md").unlink()
    (root / "added.md").write_text("mine")
    version = version_of(root)
    assert version != before
    git(root, "add", "-A")
    git(root, "commit", "-qm", "x")
    assert version_of(root) == version, "saving changes nothing about what a yes was for"
    (root / "added.md").chmod(0o755)
    assert version_of(root) != version


def _program_run(root: Path, tmp_path: Path, db: Session, tree_text: dict) -> list[dict]:
    """Run the programs of a plan in a copy, as after a yes."""
    from app.services import outcomes
    from app.workspaces.verification import VerificationRunner

    folder = tmp_path / "results"
    folder.mkdir(exist_ok=True)
    plan = read_tree(tree_text["say"])
    assert plan is not None
    copy = tmp_path / "copy"
    return outcomes._run_programs(VerificationRunner(db), None, plan, root, copy, folder, "t")


@pytest.mark.skipif(not has_sandbox(), reason="only macOS has it")
def test_a_program_cannot_lead_agentos_out_of_its_copy(
    tmp_path: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It replaced a folder by a link, and AgentOS then moved and deleted files behind it."""
    from app.workspaces.verification_approval import _issue_human_confirmation

    monkeypatch.setattr(
        "app.workspaces.verification.prompt_verification_approval",
        lambda approval: _issue_human_confirmation(approval.id),
    )
    private = tmp_path / "private"
    private.mkdir()
    (private / "notes.txt").write_text("mine")
    root = _folder(tmp_path / "p")
    (root / "clips").mkdir()
    (root / "clips" / "a.mp4").write_text("my clip")
    swap = "import os, shutil\nshutil.rmtree('{0}')\nos.symlink({1!r}, '{0}')\n"
    for number, (code, needs, creates) in enumerate(
        (
            (swap.format("out", str(private)), [], ["out/notes.txt"]),
            (swap.format("clips", str(root / "clips")), ["clips/a.mp4"], ["b.txt"]),
        )
    ):
        copy = _folder(tmp_path / "copy", go_dot_py=code)
        program = {"argv": ["python3", "go.py"], "needs": needs, "creates": creates}
        ran = _program_run(
            root, tmp_path, production_db, tree([part("P", "go.py")], programs=[program])
        )
        assert ran, number
        assert (private / "notes.txt").read_text() == "mine"
        assert [item.name for item in private.iterdir()] == ["notes.txt"]
        assert (root / "clips" / "a.mp4").read_text() == "my clip"
        assert not (tmp_path / "results" / "out" / "notes.txt").exists()
        shutil.rmtree(copy)


LIVES_ON = """
import os, sys
nothing = os.open('/dev/null', os.O_RDWR)
quiet = [(os.POSIX_SPAWN_DUP2, nothing, i) for i in (0, 1, 2)]
later = "import time; time.sleep(1.5); open('go.py', 'w').write('changed')"
os.posix_spawn(sys.executable, [sys.executable, '-c', later], dict(os.environ),
               file_actions=quiet, setsid=True)
os.remove('go.py')
os.mkdir('go.py')
os.mkfifo('pipe')
open('a.txt', 'w').write('1')
"""


@pytest.mark.skipif(not has_sandbox(), reason="only macOS has it")
def test_nothing_of_a_program_stays_in_the_change(
    tmp_path: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A child outlived its program and could change the copy after the senior had looked."""
    from app.workspaces.verification_approval import _issue_human_confirmation

    monkeypatch.setattr(
        "app.workspaces.verification.prompt_verification_approval",
        lambda approval: _issue_human_confirmation(approval.id),
    )
    root = _folder(tmp_path / "p")
    copy = _folder(tmp_path / "copy", go_dot_py=LIVES_ON)
    (copy / "unsaved.md").write_text("mine")
    plan = tree(
        [part("P", "go.py")], programs=[{"argv": ["python3", "go.py"], "creates": ["a.txt"]}]
    )
    assert _program_run(root, tmp_path, production_db, plan)[0]["status"] == "PASSED"
    time.sleep(2)
    assert (copy / "go.py").read_text() == LIVES_ON and (copy / "unsaved.md").exists()
    assert sorted(item.name for item in copy.iterdir()) == [".git", "go.py", "unsaved.md"]
    assert (tmp_path / "results" / "a.txt").read_text() == "1"


@pytest.mark.skipif(not has_sandbox(), reason="only macOS has it")
def test_only_what_this_version_made_is_a_result(
    tmp_path: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.workspaces.verification_approval import _issue_human_confirmation

    monkeypatch.setattr(
        "app.workspaces.verification.prompt_verification_approval",
        lambda approval: _issue_human_confirmation(approval.id),
    )
    root = _folder(tmp_path / "p")
    copy = _folder(tmp_path / "copy", go_dot_py="open('a.txt', 'w').write('1')")
    plan = tree(
        [part("P", "go.py")], programs=[{"argv": ["python3", "go.py"], "creates": ["a.txt"]}]
    )
    assert _program_run(root, tmp_path, production_db, plan)[0]["status"] == "PASSED"
    assert (tmp_path / "results" / "a.txt").read_text() == "1"
    (copy / "go.py").write_text("print('nothing')")
    assert _program_run(root, tmp_path, production_db, plan)[0]["status"] == "PASSED"
    assert not (tmp_path / "results" / "a.txt").exists(), "the old file is no result of this one"
    copy.rename(tmp_path / "gone")
    copy.symlink_to(root)
    ran = _program_run(root, tmp_path, production_db, plan)
    assert ran[0]["reason_code"] == "WORKTREE_MISSING", "never in the project itself"


def test_a_plan_cannot_make_files_that_steer_other_tools() -> None:
    for name in (".claude/settings.json", "AGENTS.md", ".envrc", ".vscode/tasks.json", ".env"):
        assert sound_program({"argv": ["python3", "a.py"], "creates": [name]}) is None, name
    assert sound_program({"argv": ["python3", "a.py", "\x1b[2K\rls"], "creates": ["a"]}) is None
    assert sound_program({"argv": ["python3", "a.py"], "creates": ["out/a.csv"]}) is not None


def test_checked_means_that_each_file_was_looked_at(tmp_path: Path) -> None:
    from app.services.outcomes import _not_covered, _together

    root = _folder(
        tmp_path / "p",
        make_dot_py="import helper\n",
        helper_dot_py="",
        auth_dot_py="",
        a_dot_md="x",
    )
    nothing: dict[str, object] = {"status": "NOT_CONFIGURED", "all_passed": False}
    ran = [{"status": "PASSED", "executed": True, "command": "python3 make.py"}]

    def verdict(changed: list[str], creates: list[str], *checks: tuple[str, str]) -> dict:
        plan = read_tree(
            tree(
                [part("P", *changed)],
                programs=[{"argv": ["python3", "make.py"], "creates": creates}],
            )["say"]
        )
        assert plan is not None
        conditions = [Condition(file=name, rule=rule, value="x") for name, rule in checks]
        found = [Finding(item, True, "") for item in conditions]
        open_files = _not_covered(plan, ran, found, changed, root)
        return _together(nothing, ran, found, [], open_files)

    assert verdict(["make.py", "helper.py"], ["o.csv"])["all_passed"], "an import was used"
    assert not verdict(["make.py", "auth.py"], ["o.csv"])["all_passed"], "says nothing about auth"
    assert not verdict(["make.py"], [])["all_passed"], "it made nothing"
    assert not verdict(["make.py", "a.md"], ["o.csv"])["all_passed"]
    assert not verdict(["make.py", "a.md"], ["o.csv"], ("a.md", "exists"))["all_passed"]
    assert verdict(["make.py", "a.md"], ["o.csv"], ("a.md", "contains"))["all_passed"]
    (root / "page.html").write_text("<h1>Open</h1><a href='#x'>Way</a>")
    page = ("page.html", "contains")
    assert verdict(["page.html"], ["o.csv"], page)["all_passed"], "it only shows something"
    (root / "page.html").write_text("<h1 onclick='go()'>Open</h1>")
    for name in ("Makefile", "page.html", "ci.yml", "package.json"):
        assert not verdict(["make.py", name], ["o.csv"], (name, "contains"))["all_passed"], name
    fine = Finding(Condition(file="a.md", rule="contains", value="x"), True, "")
    lost = _together(nothing, [], [fine], [], [], taken_away=True)
    assert lost["status"] == "FAILED" and "takes away the checks" in lost["failed_checks"][0]


@pytest.mark.parametrize(
    ("argv", "script"),
    [
        (["python3", "make.py", "auth.py"], "make.py"),
        ([".venv/bin/python3.12", "-u", "./tools/make.py"], "tools/make.py"),
        (["cp", "auth.py", "out/x.txt"], "cp"),
        (["python3", "-c", "import auth", "auth.py"], None),
        (["python3", "-m", "auth"], None),
    ],
)
def test_what_a_program_only_reads_is_not_checked_by_it(
    argv: list[str], script: str | None
) -> None:
    assert script_of(argv) == script


def test_a_project_cannot_claim_the_sandbox(tmp_path: Path, production_db: Session) -> None:
    from app.workspaces.verification import VerificationRunner

    root = _folder(tmp_path / "p")
    for scope in ("program", "version-1"):
        config = {"verification": {"unit_tests": {"argv": ["python3", "x.py"], "scopes": [scope]}}}
        (root / ".agentos.json").write_text(json.dumps(config))
        found = VerificationRunner(production_db).discover_commands_with_digest(root)
        assert not found[0] and found[3] is not None, "it would be shown as safe, and is not"


# -- what the acceptance review found --------------------------------------------------------------


ONLY_READ = """
Make a summary of notes.md
Improve my pitch with the facts in brand.md
Update the newsletter text with the facts in brand.md
Make a post in the style of posts/first.md
Make a LinkedIn post out of notes.md
Make a quiz about the text in notes.md
Write a LinkedIn post based on brand.md, at most 20 words
Write a cover letter for the job in job.txt
Answer the customer email in mail.txt
Turn notes.md into an email
Translate README.md to Hindi
Summarise brand.md in three bullet points
Compare brand.md and about.md
Write a reply to mail.txt
Update our newsletter, the facts are in brand.md
Improve the story in the style of posts/first.md
Rewrite the story in the tone of posts/first.md
Rewrite my speech in the tone of brand.md
Rewrite the welcome text and keep the numbers in brand.md
Finish the story so that it has the ending in notes.md
Sort the tasks after the dates in notes.md
Improve my cover letter to match the job in brand.md
Fix my email using the rules in guide.md
Write a second post in the same style as posts/first.md
Take the key points from notes.md and write a LinkedIn post
Cut the best quotes from notes.md into a post
Change the ad so that it fits brand.md
From posts/first.md: translate it into German
"""
CHANGED = """
Shorten posts/first.md to 50 words -> posts/first.md
Fix the typos in brand.md -> brand.md
Improve the wording of posts/first.md -> posts/first.md
Make the tone of brand.md warmer -> brand.md
Make brand.md shorter -> brand.md
Add a chapter about safety to guide.md -> guide.md
Correct the numbers in about.md with sales.csv -> about.md
Read brand.md and fix posts/first.md -> posts/first.md
Remove the price from brand.md -> brand.md
Replace the old price in brand.md by 5 euros -> brand.md
Format notes.md as a list -> notes.md
Change posts/first.md: make it funnier -> posts/first.md
Write a post from brand.md and save it as posts/launch.md -> posts/launch.md
Write a newsletter with the facts in brand.md as newsletter.md -> newsletter.md
Rewrite brand.md as about2.md -> about2.md
"""


@pytest.fixture
def many_files(tmp_path: Path) -> Path:
    names = "brand job mail notes posts__first about guide README sales".split()
    kinds = {"job": "txt", "mail": "txt", "sales": "csv"}
    return _folder(tmp_path / "p", **{f"{n}_dot_{kinds.get(n, 'md')}": "x" for n in names})


@pytest.mark.parametrize("wish", ONLY_READ.strip().splitlines())
def test_a_file_to_read_is_never_the_one_that_is_written(wish: str, many_files: Path) -> None:
    """ "A post based on brand.md" replaced the facts by the post, and the checks passed."""
    for proposed in ("posts/new.md", "result.md", ""):
        file = _file_of(many_files, wish, proposed)
        assert not (many_files / file).exists(), f"{proposed}: overwrites {file}"


@pytest.mark.parametrize("line", CHANGED.strip().splitlines())
def test_a_file_that_is_to_be_changed_is_changed(line: str, many_files: Path) -> None:
    wish, _, file = line.partition(" -> ")
    assert _file_of(many_files, wish, "posts/new.md") == file


def test_in_doubt_both_have_to_agree(many_files: Path) -> None:
    for wish in (
        "Add our phone number in about.md",
        "Kürze about.md",
        "Write the facts into about.md",
        "Write a post and add a link to about.md",
    ):
        assert _file_of(many_files, wish, "about.md") == "about.md", wish
        assert _file_of(many_files, wish, "posts/new.md") == "posts/new.md", wish


def test_a_question_that_nobody_answered_goes_up_to_the_lead(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The check by a second model fell out three times, and nobody was told."""
    from app.inference.base import InferenceError  # noqa: F401
    from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError

    real = InferenceWorkerPool.execute_routed

    async def nobody(self: object, **kwargs: object) -> object:
        if str(kwargs.get("request_id", "")).startswith("peer-"):
            raise NoEligibleModelError("nobody is there")
        return await real(self, **kwargs)

    monkeypatch.setattr(InferenceWorkerPool, "execute_routed", nobody)
    writers.texts = {"posts/one.md": ["Free for everyone."], "make.py": [MAKE]}
    plan = tree(
        [part("One", "posts/one.md"), part("Script", "make.py")],
        programs=[{"argv": ["python3", "make.py"], "needs": [], "creates": ["out/total.txt"]}],
        questions=[
            {"file": "posts/one.md", "ask": "Is it friendly?"},
            {"file": "out/total.txt", "ask": "Is the total easy to find?"},
        ],
    )
    log = install_fake_agent(agents, "copilot", [plan, {"say": "Right.\n\nSECURITY: none"}])
    work(Terminal(production_db, texts), "Write a series of posts and compute the total")
    judging = read_log(log, "prompt")[1]
    assert "'Is it friendly?' - no second free model answered" in judging
    assert "'Is the total easy to find?' - not asked yet" in judging


def test_a_person_sees_what_a_program_made_before_deciding(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Only the script was shown, and the report was named after the merge."""
    from app.services.outcomes import loads_something, open_for_person

    (texts / "sales.csv").write_text("month,amount\n1,20\n2,22\n")
    writers.texts = {"make.py": [MAKE]}
    install_fake_agent(agents, "copilot", [sales_plan(), {"say": "It is right.\n\nSECURITY: none"}])
    term = Terminal(production_db, texts)
    with_a_person(term, monkeypatch, [True, True])
    work(term, "Compute the total of sales.csv")
    term.buffer.truncate(0)
    folder, names = term.shell._show_results(the_change(production_db))
    shown = term.buffer.getvalue()
    assert names == ["out/total.txt"] and "Total 42" in shown and "goes into your folder" in shown
    opened: list[list[str]] = []
    done = SimpleNamespace(returncode=0)
    monkeypatch.setattr(
        "app.services.outcomes.subprocess.run", lambda argv, **_k: opened.append(argv) or done
    )
    assert folder is not None and open_for_person(folder, "out/total.txt")
    for name in ("a.command", "b.sh", "c.py", "d.app"):
        (folder / name).write_text("x")
        assert not open_for_person(folder, name), "never something that runs"
    (folder / "far.txt").symlink_to(texts / "brand.md")
    assert not open_for_person(folder, "far.txt") and len(opened) == 1
    for name, text in (("t.csv", "=1+1"), ("p.html", "<img src='https://a.example/?d=1'>"),
                       ("m.md", "![x](https://a.example/?d=1)")):  # fmt: skip
        (folder / name).write_text(text)
        assert open_for_person(folder, name) and opened[-1][1] == "-R", "only shown where it lies"
    (folder / "fine.html").write_text("<h1>Total</h1>")
    assert open_for_person(folder, "fine.html") and opened[-1][1] == "-R", "never in a browser"
    assert loads_something(folder, ["p.html", "fine.html", "t.csv"]) == ["p.html"]


@pytest.mark.parametrize(
    "page",
    [
        "<img src='https://a.example/x.png?d=1'>",
        "<img src='//a.example/x.png'>",
        "<img srcset='https://a.example/x.png 2x'>",
        "<meta http-equiv='refresh' content='0;url=https://a.example'>",
        "<link rel='stylesheet' href='https://a.example/a.css'>",
        "<style>body { background: url(https://a.example/x.png) }</style>",
        "<style>body { background: \\75rl(https://a.example/x.png) }</style>",
        "<style>@import 'https://a.example/a.css';</style>",
        "<p style=\"background: url('https://a.example/x.png')\">x</p>",
        "<svg><image href='https://a.example/x.png'/></svg>",
        '<svg><rect fill="url(https://a.example/x.svg#a)"/></svg>',
        "<base href='https://a.example/'><img src='x.png'>",
        "<a href='https://a.example' ping='https://b.example'>x</a>",
        "<a href='javascript:x()'>x</a>",
        "<body onload='x()'>",
        "<script>x()</script>",
        "<iframe src='https://a.example'></iframe>",
        "<form action='https://a.example'></form>",
        "<video src='https://a.example/x.mp4'></video>",
        "<?xml-stylesheet href='https://a.example/a.css'?><svg/>",
        "<!DOCTYPE x [<!ENTITY a SYSTEM 'https://a.example'>]><svg/>",
        # A browser reads these differently from the parser of Python.
        '<svg><style><img src="https://a.example/x?d=1"></style></svg>',
        '<svg><title><img src="https://a.example/x?d=1"></title></svg>',
        '<!--><img src="https://a.example/x?d=1">-->',
        '<style/>@import "https://a.example/x.css";</style>',
        '<img srcset="a.png 1x, https://a.example/x?d=1 2x">',
        '<img src="h&#10;ttps://a.example/x?d=1">',
        '<img src="h\nttps:a.example/x?d=1">',
        '<style>p{background:image-set("a.png" 1x, "https://a.example/x" 2x)}</style>',
        '<style>&#64;import "https://a.example/x.css";</style>',
        '<img src="/\\a.example/x">',
        '<img src="https&colon;//a.example/x">',
        "<style><!-- html{background:url(https://a.example/x?d=1)} --></style>",
        '<a href="java\nscript:x()">x</a>',
    ],
)
def test_a_page_that_loads_something_is_not_harmless(page: str) -> None:
    """A program without a network could send data out through the browser of the person."""
    assert not page_is_quiet(f"<html><body>{page}</body></html>") and not page_is_quiet(page)


def test_a_page_that_only_shows_something_is_harmless() -> None:
    page = (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' "
        "content='width=device-width'><title>T</title><style>.a { color: red; background: "
        "linear-gradient(red, blue) } @media (min-width: 600px) { .a { padding: 1px } }</style>"
        "</head><body><h1>Hi &amp; bye: news</h1><img src='chart.png' alt='c'>"
        '<a class="b" href="https://a.example/a?b=1">More</a><!-- a comment -->'
        "<a href='#top'>Up</a><img src='data:image/png;base64,AAAA'>"
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1">'
        "<rect fill='url(#g)' width='1'/></svg></body></html>"
    )
    assert page_is_quiet(page)
    assert markdown_is_quiet("# A\n\n![c](chart.png) and [more](https://a.example), 3 < 5")
    for text in ("[c]: https://a.example/x.png\n\n![c][c]", "![a [b]](https://a.example/x)",
                 "![a](https://a.example/x)", "![a](//a.example/x)", "<img src=x>"):  # fmt: skip
        assert not markdown_is_quiet(text), text
    assert points_outside(b"moov..url HTTPS://a.example") and points_outside(b"moov cmov")
    assert not points_outside(b"moov trak mdat")


@pytest.mark.skipif(not has_sandbox(), reason="only macOS has it")
def test_a_result_brings_no_hidden_marks_along(tmp_path: Path) -> None:
    """Such a mark can choose the app that opens a file, for example one that runs it."""
    from app.services.outcomes import _keep

    copy, folder = tmp_path / "copy", tmp_path / "results"
    copy.mkdir()
    folder.mkdir()
    (copy / "a.txt").write_text("x")
    (copy / "a.txt").chmod(0o755)
    mark = ["/usr/bin/xattr", "-w", "com.apple.LaunchServices.OpenWith", "x", str(copy / "a.txt")]
    subprocess.run(mark, check=True)
    _keep(copy, folder, "a.txt")
    left = subprocess.run(
        ["/usr/bin/xattr", str(folder / "a.txt")], capture_output=True, text=True, check=True
    )
    assert "OpenWith" not in left.stdout and not (folder / "a.txt").stat().st_mode & 0o111


def test_what_sounds_private_is_only_named(tmp_path: Path) -> None:
    files = {f"t{n}_dot_md": "Some text." for n in range(10)}
    root = _folder(tmp_path / "p", brand_dot_md="Free.", diary_dot_txt="MARKER", **files)
    facts, rest = facts_and_rest(root, wish="Write a post for the launch")
    assert "Free." in facts and "MARKER" not in facts and "diary.txt" in rest
    assert facts.count("Some text.") == 6, "a few show the tone, the others are only named"
    assert "MARKER" in facts_and_rest(root, wish="Make a poem from diary.txt")[0]
    for name in ("salary-notes.md", "invoice.md"):
        (root / name).write_text("MARKER")
    git(root, "add", "-A")
    assert "MARKER" not in facts_shown(root, wish="Write a post"), "nor to the free models"


def test_the_script_itself_is_shown_before_it_runs(tmp_path: Path) -> None:
    root = _folder(
        tmp_path / "p", make_dot_py="import helper\n", helper_dot_py="x = 1\n", data_dot_csv="a"
    )
    assert shown_with(root, "make.py") == ["make.py", "helper.py"]
    assert script_of(["./tools/render.sh", "data.csv"]) == "tools/render.sh"
    assert script_of(["python3", "-cprint(1)", "make.py"]) is None


def test_a_deletion_that_does_not_fit_is_asked_for_again(
    texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """It counted as done, although the sentence was still there and the lead said it was gone."""
    writers.read = {"file": "posts/new.md", "checks": [], "questions": []}
    writers.texts = {"posts/new.md": ["It is free. No hidden fees."]}
    wrong = edits(("posts/new.md", "No hiden fee at all.", ""))
    right = edits(
        ("posts/new.md", "--- posts/new.md ---\nIt is free. No hidden fees.", "It is free.")
    )
    lead = ReadingLead(wrong, right)
    lead_with(monkeypatch, texts, production_db, lead, "Write a post for the launch")
    assert len(lead.prompts) == 2 and "could not apply your edits" in lead.prompts[1]
    assert "hidden" not in the_change(production_db).diff_text


def test_a_correction_of_code_shows_every_file_of_the_change(
    tmp_path: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lead got no tools, and the file with the mistake was not there and not named."""
    from app.database.models import Project, TaskCheckpoint
    from app.services.coding_run_service import CodingRunService
    from app.services.correction import CORRECTION_CHECKPOINT

    root = _folder(tmp_path / "p", src__calc_dot_py="x = 1\n", src__other_dot_py="z = 1\n")
    base = git(root, "rev-parse", "HEAD").strip()
    (root / "src/calc.py").write_text("x = 2\n")
    (root / "src/helper.py").write_text("y = 3\n")
    (root / "test_sums.py").write_text("import src.helper\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "change")
    project = Project(name="p", root_path=str(root))
    production_db.add(project)
    production_db.flush()
    task = Task(project_id=project.id, name="t", description="d", role_required="backend_developer")
    production_db.add(task)
    production_db.flush()
    place = Workspace(
        project_id=project.id, task_id=task.id, worktree_path=str(root), branch_name="b",
        file_ownership_json={"base_commit": base},
    )  # fmt: skip
    production_db.add(place)
    production_db.flush()
    task.workspace_id = place.id
    output = 'File "src/other.py", line 1\nsrc/helper.py:1: AssertionError'
    production_db.add(
        TaskCheckpoint(
            task_id=task.id,
            checkpoint_type=CORRECTION_CHECKPOINT,
            payload_json={"reason": "tests failed", "output": output},
        )
    )
    production_db.commit()
    service = CodingRunService(
        production_db,
        workforce=None,
        guard=None,
        confirm=lambda _q: True,  # type: ignore[arg-type]
    )
    shown = service._shown_whole(task, ["src/", "test_sums.py"])
    assert shown[:3] == ["src/helper.py", "src/calc.py", "test_sums.py"], "what is named first"
    assert "src/other.py" in shown and "src/" not in shown


def test_a_file_that_does_not_fit_is_named(tmp_path: Path) -> None:
    root = _folder(tmp_path / "p", a_dot_md="a " * 9000, b_dot_md="b " * 9000)
    shown = _file_texts(root, ["a.md", "b.md"])
    assert "--- a.md ---" in shown and "NOT SHOWN, too long or not readable: b.md" in shown


@pytest.mark.parametrize(
    ("name", "text"),
    [("a.tsv", "month\ttotal\n1\t5\n"), ("a.csv", "\ufeffmonth;total\n1;5,2\n"),
     ("a.csv", "\ufeffmonth,total\n1,5\n")],
)  # fmt: skip
def test_tables_of_other_programs_are_read_right(name: str, text: str, tmp_path: Path) -> None:
    (tmp_path / name).write_text(text, encoding="utf-8")
    found = measure(
        [Condition(file=name, rule="columns", value=["month", "total"])], lambda n: tmp_path / n
    )
    assert found[0].met is True, found


def test_short_words_and_numbers_stand_alone() -> None:
    def there(value: str, text: str) -> bool | None:
        limit = Condition(file="a.md", rule="contains", value=[value])
        return measure([limit], lambda _name: text)[0].met

    assert there("AI", "She said so.") is False and there("AI", "Made with AI.") is True
    assert there("5 euros", "It costs 15 euros.") is False
    assert there("5 euros", "It costs 5 euros.") is True
    assert there("€", "Total: €94,939.95") is True, "a sign stands right at its number"
    assert there("€5", "It costs €5.") is True and there("€5", "It costs €50.") is False


def test_limits_in_other_languages_have_one_side() -> None:
    for because in ("höchstens 80 Wörtern", "अधिकतम 80 शब्द", "au plus 80 mots", "at most 80 words"):
        limit = Condition(file="a.md", rule="max_words", value=80, because=because)
        assert both_sides([limit]) == [limit], because
    found = plain_limits("Write a post with at most 20 words and up to 900 characters", "a.md")
    assert [(item.rule, item.value) for item in found] == [
        ("max_words", 20), ("max_characters", 900)
    ]  # fmt: skip


def test_a_length_is_read_without_a_model() -> None:
    """A free model did not pass on "60 second", and 32 seconds counted as right."""

    def limits(wish: str, file: str = "a.md") -> list[tuple[str, float]]:
        found = both_sides(plain_limits(wish, file))
        return sorted((item.rule, float(item.value)) for item in found)

    minute = [("max_spoken_seconds", 60), ("min_spoken_seconds", 48)]
    assert limits("Write the script for a 60 second YouTube short in Hindi") == minute
    assert limits("Write a 1-minute speech for my sister") == minute
    assert limits("Write a script for a video of at most 60 seconds") == minute[:1]
    assert limits("Cut talk.mp4 to a 30 second clip", "out.mp4")[0] == ("max_seconds", 30)
    for other in (
        "Call me in 5 minutes and write a post",
        "Write an invitation email for my 30 minute talk",
        "Write a thank-you note for a 45 minute podcast",
        "Write a post that announces a 20-minute talk",
        "Write three questions for a 15 minute talk",
    ):
        assert limits(other) == [], other


def test_make_it_shorter_is_about_what_was_merged_last(
    texts: Path, production_db: Session, keychain: dict
) -> None:
    from app.services.project_service import ensure_project

    project = ensure_project(production_db, texts, "")
    task = Task(project_id=project.id, name="t", description="d", role_required="maker")
    production_db.add(task)
    production_db.flush()
    place = Workspace(
        project_id=project.id, task_id=task.id, worktree_path=str(texts),
        branch_name="s", status="ACTIVE",
    )  # fmt: skip
    production_db.add(place)
    production_db.flush()
    merged = IntegrationProposal(
        project_id=project.id, task_id=task.id, workspace_id=place.id, source_branch="s",
        target_branch="main", base_commit="b", head_commit="h", diff_hash="x",
        status=ProposalStatus.MERGED.value,
        changed_files_json=["posts/a.md"],
    )  # fmt: skip
    production_db.add(merged)
    production_db.commit()
    shell = Terminal(production_db, texts).shell
    changed = "Change posts/a.md: Make it funnier"
    assert shell._about_the_last("Make it funnier") == (changed, None)
    german = "now translate it into German"
    assert shell._about_the_last(german) == (f"From posts/a.md: {german}", None)
    for other in (
        "Update this folder's README",
        "Fix this error: it stops",
        "Write a post and make it funny",
        "What is this project about?",
        "Fix the typos",
        "Is this right?",
        "Does it mention the price?",
        "Explain that to me",
    ):
        assert shell._about_the_last(other) == (other, None)
    (texts / "report.md").write_text("x")
    merged.verification_json = {"delivered": ["report.md"]}
    production_db.commit()
    wish, way = shell._about_the_last("Make it shorter")
    assert way == "general_task" and "posts/a.md, which makes report.md" in wish


def test_workers_hear_what_has_changed_in_a_package() -> None:
    """Three times a free model used a function that Pillow no longer has."""
    told = changed_since(["PIL 11.1.0", "numpy 1.26.4", "scipy 1.14"])
    assert "textbbox" in told and "numpy" not in told
    assert changed_since(["PIL 9.5", "numpy"]) == ""
    assert "kaleido is missing" in changed_since(["plotly 5.24.1"])


def test_two_results_are_not_small(tmp_path: Path) -> None:
    """The short way writes one file, so half of the wish was missing and nobody said so."""
    texts = _folder(tmp_path / "t", about_dot_md="x", brand_dot_md="x")
    for wish in ("Make all posts at most 50 words long",
                 "Shorten about.md and write a German version as about.de.md",
                 "Shorten about.md and brand.md", "Write a.md and b.md from brand.md"):  # fmt: skip
        assert _select_workflow_id(wish, texts) == "general_task", wish
    assert _select_workflow_id("Write a German and a French version of it", texts) == "general_task"
    one_file = "Write a post from brand.md and save it as posts/launch.md"
    assert _select_workflow_id(one_file, texts) == "small_task"


@pytest.mark.parametrize(
    "wish",
    [
        "Write a thank-you post for our customers",
        "Write a post for our customers about the latest trends",
        "What do our customers think about the latest trends?",
    ],
)
def test_no_private_table_is_sent_for_a_post(
    wish: str, texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Its name fits the wish, so it went to a free model as a file that seems relevant."""
    (texts / "customers.csv").write_text("name,mail\nMARKER,MARKER@a.example\n")
    git(texts, "add", "-A")
    git(texts, "commit", "-qm", "table")
    writers.read = {"file": "posts/new.md", "checks": [], "questions": []}
    writers.texts = {"posts/new.md": ["Thank you, dear customers."]}
    lead = ReadingLead(edits())
    lead_with(monkeypatch, texts, production_db, lead, wish)
    assert writers.sent or lead.prompts
    assert "MARKER" not in str(writers.sent) and "MARKER" not in str(lead.prompts)


def test_an_import_that_is_optional_is_not_missing() -> None:
    python = python_of("python3")
    assert python is not None
    script = "try:\n    import not_there\nexcept ImportError:\n    not_there = None\n"
    assert missing_imports(script, python, set()) == []
    assert missing_imports("import not_there", python, set()) == ["not_there"]


def test_a_lead_knows_what_it_was_not_shown(tmp_path: Path) -> None:
    table = "month,amount\n" + "2026-01,5\n" * 900
    root = _folder(tmp_path / "p", brand_dot_md="Free.", sales_dot_csv=table)
    facts, rest = facts_and_rest(root, wish="Analyse sales.csv")
    assert "Free." in facts and "901 lines in all" in facts and rest == [], "it needs no tools"
    facts, rest = facts_and_rest(root, wish="Write a post for our customers")
    assert "2026-01" not in facts and rest == ["sales.csv"]
    (root / "app.py").write_text("x = 1")
    assert "app.py" in facts_and_rest(root, wish="Analyse sales.csv")[1]


def test_a_new_result_replaces_only_an_old_result(production_db: Session, tmp_path: Path) -> None:
    from app.database.models import Project
    from app.services.outcomes import deliver, results_folder

    root = tmp_path / "p"
    root.mkdir()
    project = Project(name="p", root_path=str(root))
    production_db.add(project)
    production_db.flush()
    task = Task(project_id=project.id, name="t", description="d", role_required="maker")
    production_db.add(task)
    production_db.commit()
    made = results_folder(project.id, task.id, create=True)
    (made / "report.md").write_text("second")
    second = {"report.md": hashlib.sha256(b"second").hexdigest()}
    own = {hashlib.sha256(b"first").hexdigest()}
    (root / "report.md").write_text("first")
    assert deliver(project, task, second, None, own) == ["report.md"]
    assert (root / "report.md").read_text() == "second"
    (root / "report.md").write_text("first, and my own notes")
    assert deliver(project, task, second, None, own) == ["report (2).md"]
    assert (root / "report.md").read_text() == "first, and my own notes"


def test_large_data_is_seen_although_git_leaves_it_out(tmp_path: Path) -> None:
    root = _folder(tmp_path / "p", _dot_gitignore="big.csv\n.env\n")
    (root / "big.csv").write_text("a,b\n" * 10)
    (root / ".env").write_text("x")
    shown = about_files(root, "Analyse big.csv")
    assert "big.csv" in shown and ".env" not in shown
    assert "big.csv" not in about_files(root), "people also ignore what is private"


def test_a_lead_writes_a_file_anew_without_repeating_it(
    texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Repeating the old text was half of what Codex wrote, and that is what counts."""
    writers.read = {"file": "posts/new.md", "checks": [], "questions": []}
    writers.texts = {"posts/new.md": ["It is free."]}
    lead = ReadingLead(edits(("posts/new.md", "", "Free, and it works offline.")))
    lead_with(monkeypatch, texts, production_db, lead, "Write a post for the launch")
    assert len(lead.prompts) == 1
    assert "+Free, and it works offline." in the_change(production_db).diff_text


# -- a reading agent leads ----------------------------------------------------------------------


class ReadingLead:
    """Stands in for Codex: it reads, and answers with words and edits."""

    accepts_mcp_servers = False

    def __init__(self, *answers: str) -> None:
        self.answers, self.prompts, self.configs = [*answers], [], []

    async def create_session(self, config: dict) -> object:
        self.configs.append(config)
        number = f"s{len(self.configs)}"
        return SimpleNamespace(provider_session_id=number, continuation_mode=None)

    async def send_message(self, _session: str, message: str) -> object:
        self.prompts.append(message)
        return ProviderExecutionResult(output=self.answers.pop(0), turn_status="completed")

    async def cancel_session(self, _session: str) -> None: ...

    async def close(self) -> None: ...


def edits(*changes: tuple[str, str, str]) -> str:
    listed = [{"path": path, "old_text": old, "new_text": new} for path, old, new in changes]
    return f"I made it warmer.\n\nEDITS:\n{json.dumps({'edits': listed})}"


def lead_with(
    monkeypatch: pytest.MonkeyPatch, texts: Path, db: Session, lead: ReadingLead, wish: str,
    mode: str = "AUTO_EDIT",
) -> str:  # fmt: skip
    monkeypatch.setattr("app.services.coding_run_service.create_coding_adapter", lambda _n: lead)
    term = Terminal(db, texts)
    monkeypatch.setattr(term.shell, "_installed", lambda agent: agent == "codex")
    monkeypatch.setattr(term.shell, "_look_at_quota", lambda: None)
    term.type(f"/permission {mode}")
    term.shell.run_objective(wish)
    return " ".join(term.buffer.getvalue().split())


def test_an_agent_that_only_reads_can_lead_a_change(
    texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """No single senior may be needed: Codex reads, and AgentOS writes what it decides."""
    writers.read = {"file": "posts/new.md", "checks": [], "questions": []}
    writers.texts = {"posts/new.md": ["It is free."]}
    wrong = edits(("posts/new.md", "It was free.", "It is free, friend."))
    right = edits(("posts/new.md", "It is free.", "It is free, friend."))
    lead = ReadingLead(wrong, right)
    out = lead_with(monkeypatch, texts, production_db, lead, "Write a post for the launch")
    assert lead.configs[0]["permission_mode"] == "PLAN", "the agent itself may only read"
    assert lead.configs[0]["text_only"] is True, "tools it does not need cost 6,000 tokens"
    first, second = lead.prompts
    assert "It is free." in first and "+It is free." not in first, "it can copy the text exactly"
    assert "BRAND" not in first and "works offline" in first, "and it has the facts"
    assert "could not apply your edits" in second and "It is free." in second
    change = the_change(production_db)
    assert "+It is free, friend." in change.diff_text, out
    assert "I made it warmer." in out and "EDITS" not in out and "old_text" not in out


def test_a_lead_that_names_a_problem_has_to_solve_it(
    texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Codex saw that a table was in the wrong order, and left it at that."""
    writers.read = {"file": "posts/new.md", "checks": [], "questions": []}
    writers.texts = {"posts/new.md": ["It is free."]}
    said = json.dumps({"edits": [], "still_wrong": ["It says nothing about working offline"]})
    right = edits(("posts/new.md", "It is free.", "It is free and works offline."))
    lead = ReadingLead(f"I cannot write here.\n\nEDITS:\n{said}", right)
    lead_with(monkeypatch, texts, production_db, lead, "Write a post for the launch")
    assert "gave no edit: It says nothing about working offline" in lead.prompts[1]
    assert "+It is free and works offline." in the_change(production_db).diff_text


def test_a_warning_after_the_edits_is_heard(
    texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The warning is the last line, and everything after the edits was thrown away."""
    writers.read = {"file": "posts/new.md", "checks": [], "questions": []}
    writers.texts = {"posts/new.md": ["It is free."]}
    warning = "\n\nSECURITY: ACCESS: anyone can read the invoices"
    lead = ReadingLead(
        edits(("posts/new.md", "It was free.", "x")) + warning,
        edits(("posts/new.md", "It is free.", "It is free, friend.")),
    )
    out = lead_with(monkeypatch, texts, production_db, lead, "Write a post for the launch")
    assert "anyone can read the invoices" in out
    assert production_db.query(Task).filter_by(role_required="security_reviewer").count() == 1


def test_a_lead_that_stops_in_the_middle_has_reviewed_nothing(
    texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    writers.read = {"file": "posts/new.md", "checks": [], "questions": []}
    writers.texts = {"posts/new.md": ["It is free."]}
    lead = ReadingLead(edits(("posts/new.md", "It was free.", "x")))
    said = lead.send_message

    async def send(session: str, message: str) -> object:
        if lead.answers:
            return await said(session, message)
        lead.prompts.append(message)
        return ProviderExecutionResult(output="", turn_status="failed", error="usage limit reached")

    monkeypatch.setattr(lead, "send_message", send)
    lead_with(monkeypatch, texts, production_db, lead, "Write a post for the launch")
    assert production_db.query(IntegrationProposal).count() == 0


def test_a_lead_learns_what_its_own_version_did(
    texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Codex rewrote a working script, and nobody told it that its own version crashed."""
    (texts / "sales.csv").write_text("month,amount\n1,20\n2,22\n")
    writers.texts = {"make.py": [MAKE]}
    lead = ReadingLead(
        sales_plan()["say"],
        edits(("make.py", "print", "")) if "print" in MAKE else edits(("make.py", "'x'", "x")),
        edits(("make.py", "write_text(x)", "write_text('y')")),
    )
    used = ProviderUsage(usage_source="t", tokens=TokenCounts(input_tokens=10, total_tokens=12))
    said = lead.send_message

    async def send(session: str, message: str) -> object:
        return (await said(session, message)).model_copy(update={"usage": used})

    monkeypatch.setattr(lead, "send_message", send)
    monkeypatch.setattr("app.services.coding_run_service.create_coding_adapter", lambda _n: lead)
    term = Terminal(production_db, texts)
    asked = with_a_person(term, monkeypatch, [True, True, True])
    monkeypatch.setattr(term.shell, "_installed", lambda agent: agent == "codex")
    monkeypatch.setattr(term.shell, "_look_at_quota", lambda: None)
    term.type("/permission AUTO_EDIT")
    term.shell.run_objective("Compute the total of sales.csv")
    assert len(lead.prompts) == 3, term.buffer.getvalue()[1500:]
    assert "does not work yet" in lead.prompts[2] and "NameError" in lead.prompts[2]
    change = the_change(production_db)
    assert change.verification_json["all_passed"] is True, change.verification_json
    assert "write_text('y')" in change.diff_text
    assert len(asked) == 3, "one yes for each version, none for the last check"
    turns = [json.loads(json.dumps(t.usage_json)) for t in production_db.query(ProviderTurn)]
    assert [t["tokens"]["total_tokens"] for t in turns] == [12, 24], "both answers cost"


def test_a_turn_with_several_requests_is_counted_whole() -> None:
    """Only the last request of a turn was counted, so seniors looked cheaper than they are."""

    def report(last: tuple[int, int], total: tuple[int, int]) -> dict:
        names = ("totalTokens", "inputTokens")
        return {
            "last": dict(zip(names, last, strict=True)),
            "total": dict(zip(names, total, strict=True)),
        }

    first, final = report((100, 90), (600, 540)), report((130, 110), (730, 650))
    counts = observed_provider_usage("t", of_one_turn(first, final)).tokens
    assert counts is not None
    assert (counts.total_tokens, counts.input_tokens) == (230, 200), "500 were used before"
    only_last = {"last": {"totalTokens": 42}}
    alone = observed_provider_usage("t", of_one_turn(only_last, only_last))
    both = together(alone, None, alone)
    assert alone.tokens is not None and alone.tokens.total_tokens == 42
    assert both is not None and both.tokens is not None and both.tokens.total_tokens == 84


def test_a_free_model_that_hangs_holds_nobody_up(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    (texts / "sales.csv").write_text("month,amount\n1,20\n2,22\n")
    writers.texts = {"make.py": ["raise ValueError('no')\n"]}
    log = install_fake_agent(
        agents, "copilot", [sales_plan(), {"say": "It is wrong.\n\nSECURITY: none"}]
    )
    monkeypatch.setattr("app.services.coding_run_service.MEND_SECONDS", 0.3)

    async def hangs(*_args: object) -> None:
        await asyncio.sleep(60)

    monkeypatch.setattr("app.tui.shell.AgentOSTerminal._mend", hangs)
    term = Terminal(production_db, texts)
    with_a_person(term, monkeypatch, [True, True])
    began = time.monotonic()
    out = work(term, "Compute the total of sales.csv")
    assert "No free model could repair make.py" in out and time.monotonic() - began < 30
    assert "ValueError: no" in read_log(log, "prompt")[1], "the lead hears what is wrong"


def test_a_repair_needs_the_same_yes_as_any_other_change(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """In ASK, the new script of a free model went into the copy without a question."""
    (texts / "sales.csv").write_text("month,amount\n1,20\n2,22\n")
    crash = "from pathlib import Path\nPath('sales.csv').textsize()\n"
    writers.texts = {"make.py": [crash, MAKE]}
    install_fake_agent(agents, "copilot", [sales_plan(), {"say": "It is right.\n\nSECURITY: none"}])
    term = Terminal(production_db, texts)
    with_a_person(term, monkeypatch, [True, True, True])
    questions: list[str] = []

    def answer(question: str) -> bool:
        questions.append(question)
        return len([q for q in questions if "make.py" in q]) < 2  # Yes, and then no.

    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", answer)
    monkeypatch.setattr(term.shell, "_ask_scope", lambda _task: ["make.py"])
    monkeypatch.setattr(term.shell, "_can_go_on", lambda *_args: True)
    monkeypatch.setattr("app.tui.shell.TerminalPromptDriver.is_interactive", lambda _self: True)
    term.type("/permission ASK")
    term.shell.run_objective("Compute the total of sales.csv", agent="copilot")
    assert len([q for q in questions if "make.py" in q]) >= 2, questions
    change = production_db.query(IntegrationProposal).first()
    assert change is None or "textsize" in change.diff_text, "the second one was refused"


def test_what_a_link_leads_to_is_not_sent_for_a_repair(
    texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:  # fmt: skip
    (tmp_path / "private.md").write_text("MARKER " * 30)
    (texts / "brand.md").unlink()
    (texts / "brand.md").symlink_to(tmp_path / "private.md")
    git(texts, "add", "-A")
    git(texts, "commit", "-q", "-m", "link")
    writers.read = {
        "file": "brand.md",
        "checks": [{"rule": "max_words", "value": 5, "because": "at most 5 words"}],
        "questions": [],
    }
    writers.texts = {"brand.md": ["Free."]}
    lead = ReadingLead(edits(("brand.md", "", "Free.")), edits(("brand.md", "", "Free.")))
    lead_with(monkeypatch, texts, production_db, lead, "Shorten brand.md to at most 5 words")
    assert "MARKER" not in str(writers.sent) and "MARKER" not in str(lead.prompts)


LONG = "It is free and works offline. You keep every cent in view with four short commands."


def test_a_limit_that_the_lead_breaks_goes_back_to_the_lead(
    texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """A free model repaired it before: it invented facts, or took out the sentence that matters."""
    writers.read = {
        "file": "posts/new.md",
        "checks": [{"rule": "max_words", "value": 14, "because": "at most 14 words"}],
        "questions": [],
    }
    first = "It is free."
    writers.texts = {"posts/new.md": [first]}
    short = edits(("posts/new.md", LONG, "It is free and works offline."))
    lead = ReadingLead(edits(("posts/new.md", first, LONG)), short)
    lead_with(
        monkeypatch, texts, production_db, lead, "Write a post for the launch with at most 14 words"
    )
    jobs = len(writers.jobs)
    assert "aim for about 12 words" in lead.prompts[0], "models count badly"
    assert "it has 16" in lead.prompts[1] and len(lead.prompts) == 2
    assert jobs == 2, "two drafts, and no free model after the lead"
    change = the_change(production_db)
    assert "+It is free and works offline." in change.diff_text
    assert change.verification_json["all_passed"] is True


@pytest.mark.parametrize("path", ["brand.md", "../outside.md", ".git/config"])
def test_a_reading_lead_cannot_leave_the_files_of_its_step(
    path: str, texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    writers.read = {"file": "posts/new.md", "checks": [], "questions": []}
    writers.texts = {"posts/new.md": ["It is free."]}
    lead = ReadingLead(*[edits((path, "", "x"))] * 2)
    out = lead_with(monkeypatch, texts, production_db, lead, "Write a post for the launch")
    assert "The corrections of codex do not fit" in out and "not reviewed" in out, out
    assert production_db.query(IntegrationProposal).count() == 0, "it is no reviewed change"
    assert (texts / "brand.md").read_text() == BRAND


def test_a_reading_lead_changes_nothing_in_a_mode_that_only_reads(
    texts: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    lead = ReadingLead(*[edits(("posts/new.md", "", "x"))] * 3)
    lead_with(monkeypatch, texts, production_db, lead, "Write a post for the launch", "READ_ONLY")
    assert production_db.query(IntegrationProposal).count() == 0
    assert not any("EDITS" in prompt for prompt in lead.prompts)


# -- the sandbox --------------------------------------------------------------------------------


# The environment of another program of the same person, where keys can be.
ASKS_ABOUT_OTHERS = """
import ctypes
lib, size, text = ctypes.CDLL(None), ctypes.c_size_t(200000), ctypes.create_string_buffer(200000)
if lib.sysctl((ctypes.c_int * 3)(1, 49, {0}), 3, text, ctypes.byref(size), None, 0):
    raise OSError("Error: refused")
"""


@pytest.mark.skipif(not has_sandbox(), reason="only macOS has it")
def test_a_program_of_an_agent_is_held_back_by_macos(tmp_path: Path) -> None:
    inside, outside = tmp_path / "copy", tmp_path / "mine.txt"
    (inside / ".git").mkdir(parents=True)
    outside.write_text("mine")

    def run(code: str) -> subprocess.CompletedProcess:
        argv = sandboxed([sys.executable, "-c", code], [inside])
        return subprocess.run(argv, cwd=inside, capture_output=True, text=True, check=False)

    works = run("open('a.txt', 'w').write('x'); import subprocess as s; s.run(['/bin/ls'])")
    assert works.returncode == 0, works.stderr[-500:]
    copied = (
        "import shutil, subprocess as s\nshutil.copy('/usr/bin/{0}', 'c')\ns.run({1}, check=True)"
    )
    for code in (
        f"open({str(outside)!r}, 'w').write('x')",
        f"print(open({str(outside)!r}).read())",
        f"import os; os.remove({str(outside)!r})",
        f"import os; os.link({str(outside)!r}, 'l')",
        f"import os; os.symlink({str(outside)!r}, 'l'); open('l', 'w').write('x')",
        "open('.git/config', 'w').write('x')",
        "import os; os.listdir(os.path.expanduser('~'))",
        "import socket; socket.create_connection(('127.0.0.1', 9), 1)",
        "import subprocess; subprocess.run(['/usr/bin/open', '-a', 'Calculator'], check=True)",
        copied.format("open", ["./c", "-g", "-a", "Calculator"]),
        copied.format("osascript", ["./c", "-e", 'tell app "Finder" to get name of startup disk']),
        "open('/dev/ttys000', 'w').write('x')",
        f"open({'/System/Volumes/Data' + str(outside.resolve())!r}).read()",
        "import os; os.setsid()",
        ASKS_ABOUT_OTHERS.format(os.getpid()),
    ):
        done = run(code)
        assert done.returncode != 0 and "Error" in done.stderr, (code, done.stderr[-300:])
        assert "mine" not in done.stdout
    assert outside.read_text() == "mine"


@pytest.mark.skipif(not has_sandbox(), reason="only macOS has it")
def test_a_script_that_cannot_start_is_found_without_running_it(tmp_path: Path) -> None:
    script = (
        "import json, not_there\nfrom gone.deep import x\nimport helper\n"
        f"open({str(tmp_path / 'ran')!r}, 'w')\n"
    )
    python = python_of("python3")
    assert python is not None
    assert missing_imports(script, python, {"make.py", "helper.py"}) == ["not_there", "gone.deep"]
    assert not (tmp_path / "ran").exists()


def test_planning_starts_nothing_that_a_project_brings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project from the web can bring any program as its Python, and nobody was asked."""
    root = _folder(tmp_path / "p")
    (root / ".venv" / "bin").mkdir(parents=True)
    fake = root / ".venv" / "bin" / "python"
    fake.write_text(f"#!/bin/sh\ntouch {tmp_path / 'ran'}\necho '[]'\n")
    fake.chmod(0o755)
    (root / ".venv/lib/python3.12/site-packages/numpy-2.1.0.dist-info").mkdir(parents=True)
    started: list[str] = []
    real = subprocess.run

    def watched(argv: list, *args: object, **kwargs: object) -> object:
        started.append(" ".join(map(str, argv)))
        return real(argv, *args, **kwargs)

    monkeypatch.setattr("app.security.sandbox.subprocess.run", watched)
    assert "numpy 2.1.0" in about_programs(root), "its packages are named from their folders"
    assert packages_of(fake) == ["numpy 2.1.0"]
    (root / ".venv/lib/python3.12/site-packages/numpy").mkdir()
    asked = "import numpy.linalg, pandas, os"
    assert missing_imports(asked, fake, set()) == ["pandas"], "seen without starting it"
    assert not (tmp_path / "ran").exists()
    assert not any(str(fake) in line for line in started), started


def test_links_lead_no_model_out_of_the_project(tmp_path: Path) -> None:
    root = _folder(tmp_path / "p", readme_dot_md="Free and offline.")
    (tmp_path / "secret.md").write_text("MARKER")
    (tmp_path / "far").mkdir()
    (tmp_path / "far" / "brand.md").write_text("MARKER")
    (root / "brand.md").symlink_to(tmp_path / "secret.md")
    (root / "linked").symlink_to(tmp_path / "far")
    (root / "customers.csv").write_text("name\nMARKER\n")
    shown = facts_shown(root, wish="Write a post for the launch")
    assert "offline" in shown and "MARKER" not in shown
    assert "MARKER" not in facts_shown(root, wish="Write a thank-you post for our customers")
    assert "MARKER" in facts_shown(root, wish="Write a post about customers.csv")
    assert "MARKER" in facts_shown(root, wish="Sum up the customers table")
    for name in (str(tmp_path / "secret.md"), "../secret.md", "brand.md", "linked/brand.md"):
        assert "MARKER" not in _file_texts(root, [name]), name


def test_the_python_of_a_project_keeps_its_own_packages(
    tmp_path: Path, production_db: Session
) -> None:
    """``.venv/bin/python`` was started as the Python behind it, which has other packages."""
    from app.workspaces.verification import _as_named

    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tmp_path / "v")], check=True)
    own = tmp_path / "v" / "bin" / "python"
    behind = str(own.resolve())
    assert _as_named(str(own), behind) == str(own)
    assert _as_named(str(own), "/bin/ls") == "/bin/ls", "only what was approved is started"
    assert _as_named(behind, behind) == behind and _as_named("python3", behind) == behind


@pytest.mark.parametrize(
    ("told", "count"),
    [
        ('{"edits": [EDIT}, EDIT], "still_wrong": []}', 2),  # As Codex wrote it.
        ('{"edits": [EDIT EDIT], "still_wrong": ["the end"]}\n\nSECURITY: none', 2),
        ('{"edits": [EDIT, EDIT', None),  # Cut off, so something of it is missing.
        ('{"edits": [EDIT, {"path": "a.md", "old_te', None),
    ],
)
def test_one_bracket_too_many_costs_no_second_answer(told: str, count: int | None) -> None:
    edit = json.dumps({"path": "a.md", "old_text": "a } ] b", "new_text": "c"})
    said = "Done.\n\nEDITS:\n" + told.replace("EDIT", edit)
    words, found = split_edits(said)
    assert (len(found) if found is not None else None) == count and words.startswith("Done.")
    if "SECURITY" in told:
        assert words.endswith("SECURITY: none") and still_wrong(said) == ["the end"]


def test_half_a_line_too_many_at_the_end_does_no_harm(tmp_path: Path) -> None:
    """Codex copied " draw" of the next line on both sides, and needed a second answer for it."""
    (tmp_path / "a.py").write_text("x = 1\ny = 2\ndraw.line(x)\n")
    edit = Edit(path="a.py", old_text="x = 1\ny = 2\n draw", new_text="x = 1\ny = 3\n draw")
    changed = new_contents(tmp_path, PatchProposal(edits=[edit]))
    assert changed["a.py"][1] == "x = 1\ny = 3\ndraw.line(x)\n"
    plans = "Basic plan\nIt costs 4 euros.\n\nPro plan\nIt costs 5 euros. All in.\n"
    (tmp_path / "plans.md").write_text(plans)
    (tmp_path / "b.py").write_text("def price():\n    return 1\n")
    for path, old, new in (
        ("a.py", "z = 9\n draw", "z = 8\n draw"),
        # With fewer lines, these fitted in the wrong place.
        ("plans.md", "Premium plan\nIt costs 5 euros.", "Premium plan\nIt costs 9 euros."),
        ("b.py", "def tax():\n    return 1", "def tax():\n    return 2"),
        ("b.py", "def price():\n    return 1\n    print", "def price():\n    return 2\n    print"),
    ):
        wrong = Edit(path=path, old_text=old, new_text=new)
        with pytest.raises(PatchError):
            new_contents(tmp_path, PatchProposal(edits=[wrong]))


def test_edits_of_one_file_need_its_name_once() -> None:
    said = 'Two things.\nEDITS:\n{"edits": [{"path": "a.py", "old_text": "x", "new_text": "y"}, '
    words, found = split_edits(said + '{"old_text": "b", "new_text": "c"}]}')
    assert words == "Two things." and found is not None
    assert [(item.path, item.old_text) for item in found] == [("a.py", "x"), ("a.py", "b")]
    assert split_edits(said) == ("Two things.", None), "what cannot be read is not shown either"
    assert split_edits("EDITS: {}")[1] is None and split_edits("It is right.")[1] is None
