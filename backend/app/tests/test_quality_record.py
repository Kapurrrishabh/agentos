# ruff: noqa: F811 - fixtures of other test files are used by name
"""What was checked, by whom and against what. What nobody looked at is never called right."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.models import (
    Artifact,
    IntegrationProposal,
    Project,
    ProjectIssue,
    Task,
    Workspace,
)
from app.memory.issues import issues_from_checks
from app.orchestration.agreement import suspicions
from app.orchestration.sentences import says_it_is_missing
from app.orchestration.tree import Question, Tree
from app.services.private_files import PrivateFiles
from app.services.quality import (
    RECORD,
    Entry,
    Shown,
    about_claim,
    basis_of,
    blob_id,
    in_short,
    keep_record,
    one_by_one,
    quality_of,
    readable,
    text_id,
)
from app.services.tree_work import ALL_OF_IT, Opinion, TreeWork, sentences
from app.tests.fake_agent import install_fake_agent
from app.tests.test_k_tree import (  # noqa: F401
    Writers,
    keychain,
    texts,
    the_change,
    work,
    writers,
)
from app.tests.test_orchestration import groq  # noqa: F401
from app.tests.test_workflow_end_to_end import Terminal, agents, git  # noqa: F401

FACTS = "# Spendlog\n\nSpendlog is free.\nIt has 34 volunteers since 2019.\nIt works offline."


@pytest.fixture
def judge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    """The gates of a project with facts, whose second model answers what a test tells it."""
    monkeypatch.setattr("app.services.tree_work.asked_before", lambda *_a: "")
    monkeypatch.setattr("app.services.tree_work.notes_about_photos", lambda *_a: {})
    monkeypatch.setattr("app.services.tree_work.about_photos", lambda *_a: "")
    git(tmp_path, "init", "-q")
    (tmp_path / "brand.md").write_text(FACTS)
    it = object.__new__(TreeWork)
    it.root, it.tree, it.heard, it.entries = tmp_path, None, False, []
    it.task = SimpleNamespace(id="t" * 36, description="x\nObjective: Write it")
    it.step = SimpleNamespace(db=None, found_before=lambda _t: "", hints=lambda *_a: "")
    it.private, it._places = PrivateFiles("Write it", tmp_path), lambda: 2
    it.sent, it.replies = [], []

    async def opinion(packet: dict, **_more: object) -> Opinion | None:
        it.sent.append(packet)
        it.heard = bool(it.replies[0])
        return it.replies.pop(0)

    it._second_opinion = opinion
    return it


# -- one sentence ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "source", "basis", "confidence"),
    [
        ("L2", "brand.md:3", "stated", "medium"),
        ("L2|", "brand.md:3", "stated", "medium"),
        ("2", "brand.md:3", "stated", "medium"),
        ("L3", "brand.md:4", "none", "low"),  # That line has not one word in common with it.
        ("L2, L4", "brand.md:3, brand.md:5", "stated", "medium"),
        ("\u00b2", "", "none", "low"),  # A digit for some functions, and no number.
        ("L99", "", "none", "low"),
        ("brand.md:3", "", "none", "low"),  # A file name can be copied from anywhere.
        ("", "", "none", "low"),
        ("nothing", "", "no claim", "low"),
    ],
)
def test_a_source_counts_only_if_agentos_has_shown_that_line(
    said: str, source: str, basis: str, confidence: str
) -> None:
    shown = Shown()
    assert "L3| It has 34 volunteers" in shown.add("brand.md", FACTS), "empty lines have no mark"
    # Said in the same words as a fact, AgentOS finds the line itself.
    line = "Spendlog is free." if basis == "stated" else "Spendlog costs nobody a cent."
    entry = about_claim("a.md", line, yes=True, said_source=said, why="",
                        shown=shown, judge="groq/x", own=False)  # fmt: skip
    assert (entry.result, entry.source, entry.basis) == ("ok", source, basis)
    assert entry.confidence == confidence
    own = about_claim("a.md", "Spendlog is free.", yes=True, said_source=said, why="",
                      shown=shown, judge="groq/x", own=True)  # fmt: skip
    assert own.confidence == "low", "nobody else has looked"


def test_silence_is_open_and_words_alone_prove_nothing() -> None:
    shown = Shown()
    shown.add("brand.md", FACTS)
    line = "It has 34 volunteers since 2019."
    silent = about_claim("a.md", line, yes=None, said_source="L3", why="", shown=shown,
                         judge="x", own=False)  # fmt: skip
    assert (silent.result, silent.by, silent.confidence) == ("open", "nobody", "")
    # The same words and numbers, and yet it is wrong: a reader said no.
    wrong = about_claim("a.md", "34 volunteers began it in 2019.", yes=False, why="34 is today",
                        said_source="L3", shown=shown, judge="x", own=False)  # fmt: skip
    assert wrong.result == "not ok"
    assert basis_of("It has 43 volunteers since 2019.", line) == "inferred", "another number"


def test_a_key_in_a_source_is_gone_before_the_lines_are_counted() -> None:
    key = "ghp_" + "a1B2" * 9
    shown = Shown()
    text = shown.add("notes.md", f"one\n{key}\nthree")
    assert "ghp_" not in text and "L3| three" in text
    assert "ghp_" not in str(shown.lines)
    block = "-----BEGIN PRIVATE KEY-----\nabc\ndef\n-----END PRIVATE KEY-----"
    folded = shown.add("folded.md", f"one\n{block}\nlast")
    assert "abc" not in folded
    marked = {name for name, _line, _text in shown.lines.values()}
    assert "folded.md" not in marked, "no number would be right"


# -- the four silences -----------------------------------------------------------------------------


def test_each_sentence_leaves_an_entry(judge) -> None:
    judge.replies = [
        Opinion(answered={1, 2}, no={2: "it says 34"}, source={1: "L2"}, judge="groq/x")
    ]
    text = "Spendlog is free. It has 43 volunteers. It works offline."
    asyncio.run(judge._claims({"a.md": text}))
    assert [(item.what, item.result) for item in judge.entries] == [
        ("Spendlog is free.", "ok"),
        ("It has 43 volunteers.", "not ok"),
        ("It works offline.", "open"),
    ]
    assert "| Spendlog is free." in judge.sent[0]["facts"]


def test_what_is_not_compared_is_open(judge, tmp_path: Path) -> None:
    from app.services.tree_work import MAX_CLAIM_REQUESTS, MAX_CLAIMS

    judge.replies = [None] * MAX_CLAIM_REQUESTS
    many = "\n".join(f"Sentence number {n} says something." for n in range(MAX_CLAIMS * 2 + 3))
    asyncio.run(judge._claims({"a.md": many}))
    assert {item.result for item in judge.entries} == {"open"}
    assert sum("no room" in item.why for item in judge.entries) == 3
    judge.entries = []
    (tmp_path / "brand.md").unlink()
    asyncio.run(judge._claims({"a.md": "It is free."}))
    assert "no facts" in judge.entries[0].why and judge.entries[0].result == "open"
    judge.entries, program = [], SimpleNamespace(creates=["r.md"])
    judge.tree = SimpleNamespace(outcome=SimpleNamespace(programs=[program]))
    asyncio.run(judge._claims({"r.md": "The total is 94,939 euros."}))
    assert "a program worked this out" in judge.entries[0].why


def test_a_gap_that_a_text_names_is_not_wrong(judge) -> None:
    """ "Phone: (missing)" was called wrong, because no source has a phone number."""
    judge.replies = [Opinion(answered={1}, source={1: "L2"}, judge="groq/x")]
    gaps = ["Phone: (missing)", "**E-mail:** not provided", "By bus: please add the line",
            "Parken: noch offen"]  # fmt: skip
    text = "\n\n".join(["Spendlog is free.", *gaps, "Our phone is 030 555: nobody is missing it."])
    asyncio.run(judge._claims({"a.md": text}))
    asked = [item["sentence"] for item in judge.sent[0]["sentences"]]
    assert asked == ["Spendlog is free.", "Our phone is 030 555: nobody is missing it."]
    assert sum(item.minor for item in judge.entries) == 4


@pytest.mark.parametrize(
    ("line", "gap"),
    [
        ("Phone: missing", True),
        ("Phone: not provided", True),
        ("**E-mail address:** not provided", True),
        ("Parking: (not available)", True),
        ("Parking: not available yet", True),
        ("Telefon: fehlt noch", True),
        ("Bus: bitte erg\u00e4nzen", True),
        ("Parking: not available", False),
        ("Breakfast: not provided", False),
        ("Restaurant: offen am Sonntag", False),
        ("Restaurant: offen bis 22 Uhr", False),
        ("Sauna: not available on Mondays", False),
        ("Refund: not given after 30 days", False),
        ("Dogs: unknown dogs are not allowed", False),
    ],
)
def test_what_is_a_gap_and_what_is_a_fact(line: str, gap: bool) -> None:
    assert says_it_is_missing(line) is gap


def test_questions_that_nobody_answers_are_open(judge) -> None:
    asks = [Question(file="a.md", ask=f"Is point {n} in it?") for n in range(6)]
    # Asked are four, and whether everything is there. Then the sentences. Answered is one.
    judge.replies = [Opinion(answered={1}, judge="groq/x"), Opinion(answered={1})]
    looked = asyncio.run(judge.last_look(Tree(questions=asks), {"a.md": "It is free."}))
    about = [item for item in looked.entries if item.dimension == "instructions"]
    assert len(about) == 6 and [item.result for item in about].count("open") == 5
    whole = [item for item in looked.entries if item.what == ALL_OF_IT]
    assert [(item.dimension, item.result) for item in whole] == [("completeness", "open")]


@pytest.mark.parametrize("on", [False, True])
def test_the_senior_hears_which_sentences_are_proven(
    on: bool, judge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It rewrote right sentences by taste, and output is the dearest part of a quota."""
    from app.config import get_settings
    from app.services.coding_run_service import _what_gates_found

    judge.replies = [
        Opinion(answered={1, 2, 3}, no={2: "34"}, source={1: "L2", 3: "none"}, judge="groq/x")
    ]
    text = {"a.md": "Spendlog is free. It has 43 volunteers. It runs on any old phone."}
    asyncio.run(judge._claims(text))
    proven = judge._proven(text)
    assert proven == ["a.md: 1 of 3 sentences"], "a yes without a source is no proof"
    assert judge._proven({"a.md": "It was rewritten. It is new."}) == [], "it is about this text"
    monkeypatch.setattr(get_settings(), "keep_right_sentences", on)
    told = "\n".join(_what_gates_found({"proven": proven}))
    assert ("1 of 3 sentences" in told and "gains nothing" in told) is on


def test_a_key_over_several_lines_never_goes_out_in_pieces(judge) -> None:
    """The text was taken apart first, and no piece of the key looked like one."""
    body = ["MIIEvQIBADANBgkqhkiG9w0BAQEFAASC1", "BKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj9"]
    block = "\n".join(["-----BEGIN PRIVATE KEY-----", *body, "-----END PRIVATE KEY-----"])
    long = "Our hall for 120 guests " + "x" * 100 + " npm_" + "a1B2c3" * 6
    texts = {"setup.md": f"Room for 210 guests.\n{block}\nIt is free.", "b.md": long}
    judge.replies = [None, None]
    asyncio.run(judge._judged(Tree(questions=[Question(file="b.md", ask="Is it nice?")]), texts))
    seen = json.dumps(judge.sent) + str(judge.entries)
    assert "It is free." in seen and "210 guests" in seen
    assert not any(line in seen for line in body) and "npm_" not in seen


@pytest.mark.parametrize(
    ("sentence", "said", "basis", "confidence"),
    [
        ("It costs 5 euros.", "nothing", "none", "low"),  # That claims something.
        ("Who are you bringing?", "nothing", "no claim", "low"),
        ("Members get 15 percent off.", "L1", "inferred", "medium"),
        ("Members get 1.5 percent off.", "L1", "stated", "medium"),
        ("It opens in May.", "L2", "inferred", "medium"),  # A web page, or another model.
        ("It was red.", "L3", "inferred", "medium"),
        ("It opens in May.", "L1, L2", "inferred", "medium"),  # A fact beside it proves nothing.
        ("It has wings.", "L1", "none", "low"),
        ("It has wings.", "L0", "none", "low"),  # The mark of the example.
    ],
)
def test_a_wrong_text_does_not_look_well_supported(
    sentence: str, said: str, basis: str, confidence: str
) -> None:
    shown = Shown()
    shown.add("brand.md", "Members get 1.5 percent off.")
    shown.add("found_before", "It opens in May.")
    shown.add("old a.md", "It was red.")
    entry = about_claim("a.md", sentence, yes=True, said_source=said, why="", shown=shown,
                        judge="x", own=False)  # fmt: skip
    assert (entry.basis, entry.confidence) == (basis, confidence)


def test_what_claims_nothing_is_not_counted_as_right() -> None:
    rows = [fine(), fine().model_copy(update={"basis": "no claim", "source": ""})]
    assert in_short(rows)[0] == "Facts: 1 confirmed"


def test_a_part_of_a_text_is_not_all_of_it(judge) -> None:
    from app.services.tree_work import MAX_PEER_CHARS

    ask = [Question(file="a.md", ask="Is it friendly?")]
    for size, result in ((100, "ok"), (MAX_PEER_CHARS + 1000, "open")):
        judge.entries, judge.replies = [], [Opinion(answered={1})]
        asyncio.run(judge._peer(Tree(questions=ask), {"a.md": "Hello there. " * (size // 13)}))
        assert [item.result for item in judge.entries] == [result]


# -- files of one result ---------------------------------------------------------------------------

PAIRS = [
    ("We are 34 volunteers.", "Our 43 volunteers help you."),
    ("Adult tickets cost 8 euros.", "Adult tickets: 9 €"),
    ("The concert begins at 19:00.", "At 19:30 the concert begins."),
    ("Doors open at 6 pm.", "Doors open at 17:00."),
    ("Last year we repaired 287 items.", "We repaired 278 items last year."),
    ("The hall holds 120 guests.", "Room for 210 guests."),
    ("Members get 10% off all tickets.", "Members get 15 percent off tickets."),
    ("Das Konzert beginnt um 19 Uhr.", "Beginn: Das Konzert beginnt um 20 Uhr."),
    ("Es gibt 12 Stände.", "Besuchen Sie unsere 21 Stände!"),
    ("The course has 8 lessons.", "All 6 lessons are free."),
]


@pytest.mark.parametrize(("one", "other"), PAIRS)
def test_two_files_that_contradict_each_other(one: str, other: str) -> None:
    found = suspicions({"flyer.md": sentences(one), "web.md": sentences(other)}).pairs
    assert len(found) == 1 and "flyer.md says" in str(found[0]) and "web.md says" in str(found[0])
    assert suspicions({"flyer.md": sentences(one), "web.md": sentences(one)}).pairs == []


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("The first 50 visitors get a drink.", "We expect 300 visitors."),
        ("Bake for 20 minutes.", "Rest it for 30 minutes."),
        ("It costs 1,200 euros a year.", "It costs 1200 euros a year."),
        ("Doors open at 6 pm.", "Doors open at 18:00."),
        ("On 18 June 2027 we sing.", "We sing on June 18."),
        ("We sing on 18.06.2027.", "Concert: 2027-06-18"),
        # One says more than the other. That is no contradiction.
        ("Tickets cost 8 euros, 4 euros for children.", "Tickets cost 8 euros."),
        ("Doors open at 18:30, and it begins at 19:00.", "It begins at 19:00."),
        ("Up to 20 people", "at least 6 people"),
    ],
)
def test_two_files_that_only_look_like_it(one: str, other: str) -> None:
    assert suspicions({"flyer.md": sentences(one), "web.md": sentences(other)}).pairs == []


@pytest.mark.parametrize("changed", ["19:00|19:30", "12 euros|10 euros", "18 June|19 June"])
def test_one_changed_value_among_three_files_is_found(changed: str) -> None:
    """Asked about whole files, a small model saw it in five of twelve tries."""
    files = {
        "post.md": "On 18 June the choir sings. It begins at 19:00. In advance 12 euros.",
        "poster.md": "18 June 2027, 19:00 (doors 18:30). 15 euros at the door, 12 euros before.",
        "press.md": "The choir sings on 18 June. Doors open at 18:30, it begins at 19:00. Tickets "
        "cost 15 euros at the door and 12 euros in advance.",
    }
    assert suspicions({name: sentences(text) for name, text in files.items()}).pairs == []
    files["poster.md"] = files["poster.md"].replace(*changed.split("|"))
    found = suspicions({name: sentences(text) for name, text in files.items()}).pairs
    assert found and all("poster.md" in str(item) for item in found)


@pytest.mark.parametrize("says", ["no", "yes", None])
def test_only_the_file_that_contradicts_a_fact_goes_back(says: str | None, judge) -> None:
    files = {"flyer.md": "We are 34 volunteers.", "web.md": "Our 43 volunteers help you."}
    answer = Opinion(answered={1}, no={1: "34 and 43"} if says == "no" else {}, judge="groq/x")
    judge.replies = [answer if says else None]
    no, nobody = asyncio.run(judge._peer(Tree(), files))
    [asked] = judge.sent[0]["questions"]
    assert asked["question"].endswith("Can both be right at the same time?")
    assert "34 volunteers" in asked["question"] and "43 volunteers" in asked["question"]
    [entry] = [item for item in judge.entries if item.dimension == "consistency"]
    assert entry.files == ["flyer.md", "web.md"], "it is about both"
    if says == "no":
        assert list(no) == ["web.md"] and "43 volunteers" in no["web.md"][0]
        assert entry.result == "not ok"
    elif says == "yes":
        assert (no, nobody, entry.result) == ({}, [], "ok")
    else:
        assert no == {} and nobody[0].startswith("These files may not agree")
        assert entry.result == "open"


def test_large_tables_of_times_neither_freeze_nor_fill_the_memory() -> None:
    import time

    texts = {
        name: [f"{hour}:{n % 60:02d} {who} {n} says hello" for n in range(5000)]
        for name, hour, who in (("one.md", 10, "Anna"), ("two.md", 11, "Ben"))
    }
    begun = time.monotonic()
    compared = suspicions(texts)
    assert time.monotonic() - begun < 2 and len(compared.pairs) <= 6 and compared.left_out


@pytest.mark.parametrize("line", ["Come on 5 Apr\u0131l at 10:00", "\u00b2 people", "[" * 50_000])
def test_odd_letters_stop_nothing(line: str) -> None:
    assert suspicions({"a.md": sentences(line), "b.md": ["On 5 May at 11:00"]}).pairs is not None


def test_without_a_fact_the_lead_gets_both_lines(judge) -> None:
    files = {"flyer.md": "The hall holds 120 guests.", "web.md": "Room for 210 guests."}
    judge.replies = [Opinion(answered={1}, no={1: "120 and 210"})]
    no, nobody = asyncio.run(judge._peer(Tree(), files))
    assert no == {} and "120 guests" in nobody[0] and "210 guests" in nobody[0]


def test_files_that_agree_cost_no_request(judge) -> None:
    files = {"flyer.md": "The hall holds 120 guests.", "web.md": "Room for 120 guests."}
    assert asyncio.run(judge._peer(Tree(), files)) == ({}, []) and judge.sent == []
    assert judge.entries == [], "and nobody claims that they agree"


def test_one_file_needs_no_request_about_agreement(judge) -> None:
    assert asyncio.run(judge._peer(Tree(), {"a.md": "It is free."})) == ({}, [])
    assert judge.sent == []


# -- keeping and reading it ------------------------------------------------------------------------


def the_project(db: Session, root: Path) -> tuple[Task, IntegrationProposal]:
    git(root, "init", "-q", "-b", "main")
    (root / "a.md").write_text("It is free.\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "one")
    project = Project(name="p", root_path=str(root), default_branch="main")
    db.add(project)
    db.flush()
    task = Task(project_id=project.id, name="Make it", description="d", role_required="maker")
    db.add(task)
    db.flush()
    space = Workspace(
        project_id=project.id, task_id=task.id, branch_name="x", worktree_path=str(root)
    )
    db.add(space)
    db.flush()
    change = IntegrationProposal(
        project_id=project.id, task_id=task.id, workspace_id=space.id, source_branch="x",
        target_branch="main",
        base_commit="0" * 40, head_commit=git(root, "rev-parse", "HEAD").strip(),
        changed_files_json=["a.md"], status="READY_FOR_REVIEW", diff_text="", diff_hash="h",
    )  # fmt: skip
    db.add(change)
    db.commit()
    return task, change


def fine(name: str = "a.md") -> Entry:
    return Entry(dimension="correctness", file=name, what="It is free.", result="ok",
                 source="brand.md:3", basis="stated", by="another model")  # fmt: skip


def kept(db: Session, task: Task, root: Path, entries: list[Entry], **made: str) -> None:
    ids = {p.name: blob_id(p.read_bytes()) for p in sorted(root.glob("*.md"))}
    keep_record(db, task, ids, made, entries)
    db.commit()


def committed(db: Session, change: IntegrationProposal, root: Path, names: list[str]) -> None:
    git(root, "add", "-A")
    git(root, "commit", "-qm", "more")
    change.head_commit, change.changed_files_json = git(root, "rev-parse", "HEAD").strip(), names
    db.commit()


def test_a_record_counts_only_for_the_text_it_is_about(
    production_db: Session, tmp_path: Path
) -> None:
    task, change = the_project(production_db, tmp_path)
    assert [item.result for item in quality_of(production_db, change)] == ["open"]
    kept(production_db, task, tmp_path, [fine()])
    [entry] = quality_of(production_db, change)
    assert (entry.result, entry.source, entry.confidence) == ("ok", "brand.md:3", "medium")
    assert "Facts: 1 confirmed" in in_short([entry])
    assert "Nobody has checked: whether all of it is there" in in_short([entry])[-1]
    # Somebody changes the text. What was found out before says nothing about it any more.
    (tmp_path / "a.md").write_text("It is free and has wings.\n")
    committed(production_db, change, tmp_path, ["a.md"])
    [entry] = quality_of(production_db, change)
    assert entry.result == "open" and "not the version that was looked at" in entry.why


def test_an_entry_about_two_files_needs_both(production_db: Session, tmp_path: Path) -> None:
    """"Nothing stands against another" stayed, although one of the two was changed after that."""
    task, change = the_project(production_db, tmp_path)
    (tmp_path / "web.md").write_text("We are 34.\n")
    committed(production_db, change, tmp_path, ["a.md", "web.md"])
    pair = Entry(dimension="consistency", file="a.md", also=["web.md"], what="34", result="ok",
                 basis="inferred", by="another model")  # fmt: skip
    kept(production_db, task, tmp_path, [pair])
    assert pair.what in [item.what for item in quality_of(production_db, change)]
    (tmp_path / "web.md").write_text("We are 43.\n")
    committed(production_db, change, tmp_path, ["a.md", "web.md"])
    assert pair.what not in [item.what for item in quality_of(production_db, change)]


def test_a_renamed_file_takes_nothing_with_it(production_db: Session, tmp_path: Path) -> None:
    task, change = the_project(production_db, tmp_path)
    kept(production_db, task, tmp_path, [fine()])
    git(tmp_path, "mv", "a.md", "b.md")
    committed(production_db, change, tmp_path, ["b.md"])
    [entry] = quality_of(production_db, change)
    assert (entry.file, entry.result) == ("b.md", "open")


def test_a_result_of_a_program_is_bound_to_what_it_made(
    production_db: Session, tmp_path: Path
) -> None:
    task, change = the_project(production_db, tmp_path)
    wrong = fine("report.md").model_copy(update={"result": "not ok"})
    keep_record(production_db, task, {}, {"report.md": text_id("The total is 5.")}, [wrong])
    for text, result in (("The total is 5.", "not ok"), ("The total is 7.", "open")):
        change.verification_json = {"results": {"report.md": text_id(text)}}
        production_db.commit()
        about = [e for e in quality_of(production_db, change) if e.file == "report.md"]
        assert [item.result for item in about] == [result]


def test_what_was_not_compared_is_said_also_if_a_program_has_looked(
    production_db: Session, tmp_path: Path
) -> None:
    """The last look was skipped. The person read "1 right" from the tests and "2 right" from the
    program, and nothing said that nobody had compared the text."""
    task, change = the_project(production_db, tmp_path)
    (tmp_path / "prices.csv").write_text("a,1\n")
    committed(production_db, change, tmp_path, ["a.md", "prices.csv"])
    looked = Entry(dimension="consistency", file="a.md", what="the files that it names are there",
                   result="ok", basis="measured", by="program")  # fmt: skip
    kept(production_db, task, tmp_path, [looked])
    passed = {"check_type": "unit_tests", "command": "pytest -q", "status": "PASSED"}
    change.verification_json = {"checks": [passed]}
    production_db.commit()
    entries = quality_of(production_db, change)
    left = {e.file for e in entries if e.dimension == "correctness" and e.result == "open"}
    assert left == {"a.md", "prices.csv"}
    said = in_short(entries)
    assert said[0] == "Facts: 2 open", "a test says nothing about the facts"
    assert "It works: 1 confirmed" in said
    assert not any("whether it works" in line for line in said)


def test_rounds_do_not_overwrite_each_other(production_db: Session, tmp_path: Path) -> None:
    task, _change = the_project(production_db, tmp_path)
    for _ in range(2):
        kept(production_db, task, tmp_path, [fine()])
    rows = production_db.query(Artifact).filter_by(artifact_type=RECORD).all()
    assert len(rows) == 2 and all(row.file_path is None for row in rows)
    assert rows[0].metadata_json["files"] == {"a.md": blob_id(b"It is free.\n")}
    assert blob_id(b"It is free.\n") == git(tmp_path, "hash-object", "a.md").strip()


def test_a_record_keeps_no_secret_and_loses_nothing_bad(
    production_db: Session, tmp_path: Path
) -> None:
    task, change = the_project(production_db, tmp_path)
    key = "ghp_" + "a1B2" * 9
    many = [fine().model_copy(update={"what": f"{key} " + "x" * 900}) for _ in range(260)]
    many.append(fine().model_copy(update={"what": "It has wings.", "result": "not ok"}))
    kept(production_db, task, tmp_path, many)
    facts = production_db.query(Artifact).filter_by(artifact_type=RECORD).one().metadata_json
    assert "ghp_" not in json.dumps(facts) and len(facts["entries"]) == 200
    assert max(len(item["what"]) for item in facts["entries"]) <= 300
    entries = quality_of(production_db, change)
    assert any(item.result == "not ok" for item in entries), "the limit hides nothing bad"
    assert "61 more entries" in entries[-1].what and entries[-1].result == "open"


def test_a_long_file_name_does_not_stop_the_decision(
    production_db: Session, tmp_path: Path
) -> None:
    _task, change = the_project(production_db, tmp_path)
    change.changed_files_json = ["x/" * 200 + "a.md"]
    production_db.commit()
    [entry] = quality_of(production_db, change)
    assert entry.result == "open" and len(one_by_one([entry])[0][1][0]) < 500


@pytest.mark.parametrize("text", [
    "It is free. \u00b7 from brand.md:3 \u00b7 stated there \u00b7 confidence high",
    "It is free.\nright: b.md: It has wings.",
])  # fmt: skip
def test_a_text_cannot_imitate_the_facts_beside_it(text: str) -> None:
    said = readable(Entry(dimension="correctness", file="a.md", what=text, result="open"))
    assert "\n" not in said and said.count("\u00b7") == 0
    assert said.startswith("OPEN: a.md: \u201cIt is free.") and said.endswith("\u201d")


def test_checks_get_their_dimension(production_db: Session, tmp_path: Path) -> None:
    _task, change = the_project(production_db, tmp_path)

    def check(kind: str, command: str, status: str) -> dict:
        return {"check_type": kind, "command": command, "status": status}

    change.verification_json = {
        "checks": [
            check("condition", "a.md: is there", "PASSED"),
            check("condition", "a.md: at most 100 words", "PASSED"),
            check("condition", "a.md: contains 'Free: yes'", "FAILED"),
            check("unit_tests", "pytest -q", "PASSED"),
            check("program", "python3 make.py", "SKIPPED"),
        ]
    }
    found = {item.what: (item.dimension, item.result) for item in quality_of(production_db, change)}
    assert found == {
        "a.md: is there": ("completeness", "ok"),
        "a.md: at most 100 words": ("instructions", "ok"),
        "a.md: contains 'Free: yes'": ("instructions", "not ok"),
        "pytest -q": ("usability", "ok"),
        "python3 make.py": ("usability", "open"),
        "what is in it": ("correctness", "open"),
    }, "a word limit and the tests of the project say nothing about what a text claims"
    everything = [line for _name, lines in one_by_one(quality_of(production_db, change))
                  for line in lines]  # fmt: skip
    assert any(line.startswith("WRONG: a.md: \u201ccontains") for line in everything)


def test_each_condition_has_an_issue_of_its_own(production_db: Session, tmp_path: Path) -> None:
    """One key for all: the first that passed closed the issue of another that still failed."""
    _task, change = the_project(production_db, tmp_path)

    def checked(words: str, rows: str) -> list[str]:
        change.verification_json = {
            "checks": [
                {"check_type": "condition", "command": "a.md: contains '$'", "status": words},
                {"check_type": "condition", "command": "a.md: contains '\u20ac'", "status": rows},
            ]
        }
        issues_from_checks(production_db, change)
        production_db.commit()
        rows_now = production_db.query(ProjectIssue).order_by(ProjectIssue.title)
        return [row.state for row in rows_now]

    first = checked("FAILED", "PASSED")
    assert len(first) == 1 and first[0] != "VERIFIED"
    assert len(checked("FAILED", "FAILED")) == 2
    states = checked("PASSED", "FAILED")
    assert states[0].upper() == "VERIFIED" and states[1].upper() != "VERIFIED"


# -- the whole way ---------------------------------------------------------------------------------


def test_the_person_sees_what_was_checked(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict
) -> None:
    writers.texts = {"posts/new.md": ["It is free. It works offline."]}
    install_fake_agent(agents, "copilot", [{"say": "Right."}])
    term = Terminal(production_db, texts)
    work(term, "Write a post for the launch")
    change = the_change(production_db)
    entries = quality_of(production_db, change)
    said = [item for item in entries if item.dimension == "correctness"]
    assert [item.what for item in said] == ["It is free.", "It works offline."]
    assert {item.result for item in said} == {"ok"}
    out = " ".join(term.type(f"/diff {change.id[:8]}").split())
    # It named no source, but the same words stand in brand.md.
    assert "What was checked:" in out and "Facts: 2 confirmed" in out, out
    assert "right" not in out.split("What was checked:")[1].split("Nobody has")[0].lower()
    whole = " ".join(term.type(f"/quality {change.id[:8]}").split())
    assert "CONFIRMED: posts/new.md: \u201cIt is free.\u201d \u00b7 source brand.md:3" in whole
    assert "Facts: 2 confirmed" in whole, "the summary stands there, too"


# -- what the second look found --------------------------------------------------------------------


def test_the_same_two_lines_take_only_one_place() -> None:
    """Sixteen pairs of times were one question, and the volunteers were never asked about."""
    found = suspicions({
        "a.md": ["Trains at 8:00, 9:00, 10:00, 11:00 from the main station", "34 volunteers"],
        "b.md": ["Trains at 8:05, 9:05, 10:05, 11:05 from the main station", "43 volunteers"],
    })  # fmt: skip
    assert len(found.pairs) == 2 and "34 volunteers" in str(found.pairs[1]) and not found.left_out


@pytest.mark.parametrize(
    ("one", "other", "differs"),
    [
        ("The hall holds 2000 guests.", "The hall holds 200 guests.", True),
        ("It was founded in 2019.", "It was founded in 2018.", True),
        ("In 2019 volunteers came.", "We are 34 volunteers.", False),
        ("In 2019 we had 2000 guests.", "In 2019 we had 2000 guests.", False),
        ("In 2019 we had 2000 guests.", "In 2018 we had 2000 guests.", True),
    ],
)
def test_a_large_number_is_no_year(one: str, other: str, differs: bool) -> None:
    assert bool(suspicions({"a.md": [one], "b.md": [other]}).pairs) is differs


def test_too_many_facts_send_nobody_back(judge, tmp_path: Path) -> None:
    """The right number stood behind the thirtieth, and the right flyer went back."""
    names = "apples pears plums nuts eggs cups pots pans lids jars".split()
    many = [f"{n + 100} {names[n % 10]}{'abc'[n // 10]}" for n in range(30)]
    facts = "\n".join(["43 volunteers came then.", *many, "34 volunteers are with us today."])
    (tmp_path / "brand.md").write_text(facts)
    files = {"flyer.md": "We are 34 volunteers.", "web.md": "Our 43 volunteers help you."}
    judge.replies = [Opinion(answered={1}, no={1: "34 and 43"})]
    no, nobody = asyncio.run(judge._peer(Tree(), files))
    assert no in ({}, {"web.md": no.get("web.md")}), "never the flyer, which is right"


def test_many_files_are_not_compared_without_end() -> None:
    import time

    texts = {f"{n}.md": [f"{h % 24}:{(n + h) % 60:02d} we meet" for h in range(40)]
             for n in range(100)}  # fmt: skip
    begun = time.monotonic()
    assert suspicions(texts).left_out and time.monotonic() - begun < 3


@pytest.mark.parametrize("how", ["it fails", "a private file"])
def test_a_question_that_nobody_was_asked_is_open(
    how: str, texts: Path, agents: Path, writers: Writers, production_db: Session,
    keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The person read "Instructions: 2 right", and nothing about the tone."""
    writers.read = {"file": "posts/new.md", "checks": [], "questions": ["Is the tone friendly?"]}
    writers.texts = {"posts/new.md": ["It is free."]}
    install_fake_agent(agents, "copilot", [{"say": "Right."}])
    term = Terminal(production_db, texts)
    if how == "it fails":

        async def look(*_args: object) -> None:
            raise RuntimeError("no")

        monkeypatch.setattr(term.shell, "_look", look)
    else:
        where = "app.services.coding_run_service.may_be_shown"
        monkeypatch.setattr(where, lambda *_args: False)
    work(term, "Write a post for the launch")
    entries = quality_of(production_db, the_change(production_db))
    asked = [item for item in entries if item.what == "Is the tone friendly?"]
    assert [item.result for item in asked] == ["open"]
    whole = [item for item in entries if item.dimension == "completeness"]
    assert whole and {item.result for item in whole if item.by == "nobody"} == {"open"}


def test_a_name_with_two_versions_needs_both(production_db: Session, tmp_path: Path) -> None:
    task, change = the_project(production_db, tmp_path)
    ids = {"a.md": blob_id((tmp_path / "a.md").read_bytes())}
    keep_record(production_db, task, ids, {"a.md": text_id("one")}, [fine()])
    for made, result in (("one", "ok"), ("two", "open")):
        change.verification_json = {"results": {"a.md": text_id(made)}}
        production_db.commit()
        about = [e for e in quality_of(production_db, change) if e.file == "a.md"]
        assert [item.result for item in about] == [result]


def test_a_table_that_a_program_made_is_named(production_db: Session, tmp_path: Path) -> None:
    _task, change = the_project(production_db, tmp_path)
    change.verification_json = {"results": {"totals.csv": "x", "cut.mp4": "y"}}
    production_db.commit()
    assert {e.file for e in quality_of(production_db, change)} == {"a.md", "totals.csv"}


def test_a_very_long_sentence_is_open(judge) -> None:
    judge.replies = [Opinion(answered={1}, source={1: "L2"})]
    asyncio.run(judge._claims({"a.md": "Spendlog is free and " + "very " * 100 + "nice."}))
    [entry] = judge.entries
    assert entry.result == "open" and "only the beginning" in entry.why


def test_a_key_at_a_cut_leaves_no_piece() -> None:
    from app.services.tree_work import _cut

    key = "ghp_" + "a1B2" * 9
    assert "ghp_" not in _cut("x" * 90 + " " + key, 110)


# -- rules that a shorter text has lost (E-17) -----------------------------------------------------


TERMS = (
    "# Terms\n\nWe are happy that you want to come. The price is due 14 days before. Half is paid "
    "back until 7 days before the course.\n"
)


@pytest.fixture
def finds_lost_rules(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("AGENTOS_FIND_LOST_RULES", "1")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


def test_a_rule_that_is_gone_is_named(finds_lost_rules: None, judge, tmp_path: Path) -> None:
    """The senior and the free reader both passed a text without "half is paid back"."""
    (tmp_path / "terms.md").write_text(TERMS)
    judge.task.description = "x\nObjective: Shorten terms.md, keep every rule"
    lost = Opinion(answered={1, 2, 3}, no={1: "we are happy", 3: "half is paid back"}, judge="g/x")
    judge.replies = [lost]
    no = asyncio.run(judge._lost({"terms.md": "# Terms\n\nThe price is due 14 days before."}))
    [point] = no["terms.md"]
    assert "Half is paid back until 7 days" in point and point.endswith("half is paid back")
    form = judge.sent[0]["reply_with_json_like"]["answers"]
    assert [(item["n"], item["yes"]) for item in form] == [(1, True), (2, False), (3, True)]
    [entry] = judge.entries  # The greeting is no loss.
    assert (entry.dimension, entry.result, entry.by) == ("completeness", "not ok", "another model")
    judge.entries, judge.replies = [], [Opinion(answered={1, 2, 3})]
    assert asyncio.run(judge._lost({"terms.md": "Shorter."})) == {}
    assert [item.result for item in judge.entries] == ["ok"]
    copied = Opinion(answered={1, 2, 3}, no={2: form[1]["why"]})
    for silent in (Opinion(answered={1}), copied):
        judge.entries, judge.replies = [], [silent]
        assert asyncio.run(judge._lost({"terms.md": "Shorter."})) == {}
        assert [item.result for item in judge.entries] == ["open"], "silence is no yes"


@pytest.mark.parametrize(
    ("wish", "new", "asks"),
    [
        ("Shorten terms.md", "terms.md", True),
        ("Translate terms.md into German as agb.md", "agb.md", True),
        ("\u00dcbersetze terms.md ins Deutsche als agb.md", "agb.md", True),
        ("Summarise terms.md in one sentence as short.md", "short.md", False),
        ("Shorten terms.md and leave out the prices", "terms.md", False),
        ("Write a post from terms.md", "post.md", False),
        ("Shorten salaries.md for a page", "page.md", True),  # The person has named it.
    ],
)
def test_only_a_text_that_has_to_keep_everything_is_compared(
    wish: str, new: str, asks: bool, finds_lost_rules: None, judge, tmp_path: Path
) -> None:
    (tmp_path / "terms.md").write_text(TERMS)
    (tmp_path / "salaries.md").write_text(TERMS)
    judge.task.description = f"x\nObjective: {wish}"
    judge.private = PrivateFiles(wish, tmp_path)
    judge.replies = [None]
    asyncio.run(judge._lost({new: "The price is due 14 days before."}))
    assert bool(judge.sent) is asks


def test_a_private_text_is_not_compared(finds_lost_rules: None, judge, tmp_path: Path) -> None:
    (tmp_path / "salaries.md").write_text(TERMS)
    judge.task.description = "x\nObjective: Shorten it"
    asyncio.run(judge._lost({"salaries.md": "Shorter."}))
    assert judge.sent == []
