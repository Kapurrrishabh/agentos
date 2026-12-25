"""A senior notes what is wrong, and others write: how its answer is read, and what is done."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.delegation.patch import PatchProposal, new_contents
from app.services.senior_notes import (
    MAX_PUT,
    NOTES_REQUEST,
    SECOND_LOOK,
    Note,
    foreign,
    points_by_file,
    put_in,
    split_notes,
)

SHOP = '''"""A shop."""


def total(prices: list[int]) -> int:
    result = 0
    for price in prices:
        result -= price
        return result


def label(price: int) -> str:
    return "free" if price == 0 else str(price)


def rest(price: int) -> int:
    return price + 1
'''
CLUB = "# Club\n\nWe meet on Mondays at six. Bring a friend. It costs 4 euros.\n\n- Tea is free\n"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "p"
    (folder / "app").mkdir(parents=True)
    (folder / "app" / "shop.py").write_text(SHOP, encoding="utf-8")
    (folder / "club.md").write_text(CLUB, encoding="utf-8")
    return folder


def told(
    *notes: object, words: str = "Two things are wrong.", after: str = "", **more: object
) -> str:
    form = json.dumps({"notes": list(notes), "still_wrong": [], **more})
    return f"{words}\n\nNOTES:\n{form}{after}"


def shop(line: str, put: str | None = None, **more: str) -> Note:
    return Note(path="app/shop.py", line=line, put=put, **{"wrong": "It is wrong.", **more})


def after(root: Path, *notes: Note) -> tuple[str, list[Note]]:
    """The one changed file with the edits in it, and what is left for a free model."""
    edits, left = put_in(root, list(notes))
    if not edits:
        return "", left
    ((_before, now),) = new_contents(root, PatchProposal(edits=edits)).values()
    return now, left


# -- the answer ------------------------------------------------------------------------------------


def test_the_notes_the_words_and_what_stays_open() -> None:
    first = {"path": "app/shop.py", "line": "    result -= price", "wrong": "It subtracts.",
             "right": "The sum.", "put": "    result += price"}  # fmt: skip
    second = {"path": "app/export.py", "line": "", "wrong": "There is no export.", "right": "CSV."}
    said = told(first, second, after="\n\nSECURITY: INPUT reads a file", still_wrong=["No logo."])
    words, notes, still = split_notes(said)
    assert words == "Two things are wrong.\n\nSECURITY: INPUT reads a file"
    assert notes == [Note(**first), Note(**second)] and still == ["No logo."]
    assert notes is not None and notes[0].put == "    result += price" and notes[1].put is None


def test_nothing_to_change_is_an_answer_and_no_object_is_none() -> None:
    assert split_notes(told(words="All is right.")) == ("All is right.", [], [])
    assert split_notes('NOTES:\n{"notes": []}') == ("The result is right as it is.", [], [])
    for still in ("none", ["None."], [""], None, "n/a"):
        assert split_notes(told(words="Good.", still_wrong=still)) == ("Good.", [], []), still
    assert split_notes(told(words="Good.", still_wrong="No logo."))[2] == ["No logo."]
    for said in ("It is right.", "It is right.\nNOTES: {}", 'So.\nNOTES:\n{"notes": 5}', ""):
        words, notes, still = split_notes(said)
        assert notes is None and still == [] and "{" not in words, said


def test_the_empty_form_is_no_note() -> None:
    form = {"path": "", "line": "", "wrong": "", "right": "", "put": ""}
    assert split_notes(told(form, words="Good.")) == ("Good.", [], [])
    marked = {"path": "a.py", "line": "x = 1", "wrong": "It is 2.", "right": "none", "put": "N/A"}
    notes = split_notes(told(marked))[1]
    assert notes is not None and notes[0].put is None, "N/A is not written into a file"


def test_several_notes_of_one_file_need_its_name_once() -> None:
    said = told(
        {"path": "./app/a.py:12", "wrong": "one"}, {"wrong": "two"}, {"path": "", "wrong": "three"},
        {"path": "`b.md`", "wrong": "four"}, {"wrong": "five"},
    )  # fmt: skip
    notes = split_notes(said)[1]
    assert [note.path for note in notes or []] == ["app/a.py"] * 3 + ["b.md"] * 2


def test_a_note_without_a_file_or_a_reason_stays_open_and_is_not_lost() -> None:
    said = told({"wrong": "The tone is cold."}, {"path": "a.py", "line": "x = 1"}, "And no date.")
    words, notes, still = split_notes(said)
    assert still == ["The tone is cold.", "a.py: x = 1"]
    assert notes == [Note(path="a.py", wrong="And no date.")]


def test_notes_can_be_sentences() -> None:
    said = told(
        "The start is missing.", "app/a.py:7: the sum is wrong", "- `app/b.py` - no docstring",
        "json.dumps: sorts the keys", "Makefile: no target for tests", "c.md has no date",
    )  # fmt: skip
    _words, notes, still = split_notes(said)
    assert [(note.path, note.wrong) for note in notes or []] == [
        ("app/a.py", "the sum is wrong"),
        ("app/b.py", "no docstring"),
        ("app/b.py", "json.dumps: sorts the keys"),
        ("Makefile", "no target for tests"),
        ("c.md", "c.md has no date"),
    ]
    assert still == ["The start is missing."]


def test_an_answer_in_the_older_form_is_read_as_notes() -> None:
    long = "x = [\n" + "    1,\n" * 60 + "]"
    edits = [
        {"path": "a.py", "old_text": "x = 1", "new_text": "x = 2"},
        {"old_text": "y = 1", "new_text": long},
        {"old_text": "z = 1", "new_text": ""},
        {"old_text": "same", "new_text": "same"},
        {"path": "b.py", "old_text": "", "new_text": long},
        {"path": "c.py", "add_to_end": True, "new_text": "def last(): ..."},
    ]
    said = "Done.\n\nEDITS:\n" + json.dumps({"edits": edits, "still_wrong": ["No logo."]})
    words, notes, still = split_notes(said)
    assert words == "Done." and still == ["No logo."] and notes is not None
    assert notes[0] == Note(path="a.py", line="x = 1", wrong="", put="x = 2")
    assert notes[1] == Note(path="a.py", line="y = 1", wrong="", right=long)
    assert notes[2].line == "z = 1" and notes[2].right == "Take this out." and not notes[2].put
    assert notes[3].path == "b.py" and notes[3].right == f"The whole file is:\n{long}"
    assert notes[4].right == "Add this to the end:\ndef last(): ..." and len(notes) == 5


@pytest.mark.parametrize(
    ("told", "count"),
    [
        ('{"notes": [NOTE}, NOTE], "still_wrong": []}', 2),
        ('{"notes": [NOTE NOTE], "still_wrong": ["the ] end"]}}\n\nSECURITY: none', 2),
        ('{"notes": [NOTE, NOTE,]}', 2),
        ("[NOTE, NOTE]", 2),
        ("[NOTE, NOTE,]", 2),
        ('{"notes": NOTE}', 1),
        ('{"notes": [NOTE, NOTE', None),  # Cut off, so something of it is missing.
        ('{"notes": [NOTE, {"path": "a.md", "li', None),
        ('{"notes": [NOTE],', None),
        ('{"notes": [NOTE], "still_wr', None),
        ('{"notes": [NOTE], "still_wrong": ["The lo', None),
    ],
)
def test_a_slip_in_the_brackets_costs_no_second_answer(told: str, count: int | None) -> None:
    note = json.dumps({"path": "a.md", "line": "a } ] b", "wrong": "c"})
    words, notes, still = split_notes("So far.\n\nNOTES:\n" + told.replace("NOTE", note))
    assert (len(notes) if notes is not None else None) == (1 if count else None), "said twice"
    assert words == ("So far.\n\nSECURITY: none" if "SECURITY" in told else "So far.")
    assert still == (["the ] end"] if "SECURITY" in told else [])


def test_an_answer_that_was_cut_off_keeps_its_warning() -> None:
    said = 'So far.\n\nNOTES:\n{"notes": [{"path": "a.md", "li\n\n**SECURITY:** ACCESS no sign-in'
    assert split_notes(said) == ("So far.\n\n**SECURITY:** ACCESS no sign-in", None, [])


@pytest.mark.parametrize(
    "form",
    [
        "Two things.\n\nNOTES:\n```json\nOBJECT\n```\n\nSECURITY: none",
        "Two things.\n\n```json\nNOTES:\nOBJECT\n```\n\nSECURITY: none",
        "Two things.\n\n**NOTES:**\n\nOBJECT\n\nSECURITY: none",
        "Two things.\n\n## Notes: here they are\nOBJECT\nSECURITY: none",
        "Two things. NOTES: OBJECT SECURITY: none",
    ],
)
def test_a_fence_or_a_mark_in_a_sentence_changes_nothing(form: str) -> None:
    said = form.replace("OBJECT", json.dumps({"notes": [{"path": "a.py", "wrong": "b"}]}, indent=1))
    assert split_notes(said) == (
        "Two things.\n\nSECURITY: none", [Note(path="a.py", wrong="b")], []
    )  # fmt: skip


def test_the_mark_counts_only_where_the_object_follows() -> None:
    inner = {"path": "a.md", "wrong": 'It says NOTES: {"notes": []} and should not.'}
    said = told(inner, words="The line NOTES: in a.md is wrong.\n\n```\nleft as it is\n```")
    words, notes, _still = split_notes(said)
    assert words == "The line NOTES: in a.md is wrong.\n\n```\nleft as it is\n```"
    assert notes == [Note(**inner)]


IN_CODE = ["`notes: []`", "`edits: []`", "Edits: []", 'the text NOTES: {"notes": []}']


@pytest.mark.parametrize("code", IN_CODE)
def test_a_line_of_code_is_no_answer(code: str) -> None:
    # The object was forgotten. Read as an empty list, it would say that all is right.
    said = f"One fault: the start value {code} in app/state.js is shared by all users."
    assert split_notes(said) == (said, None, [])
    one, two = {"path": "a.py", "wrong": "one"}, {"path": "b.py", "wrong": "two"}
    for closing in (
        f"SECURITY: INPUT the start value {code} is filled from the request",
        f"I did not count {code} in config.yaml.",
    ):
        words, notes, still = split_notes(told(one, two, after=f"\n\n{closing}"))
        assert words == f"Two things are wrong.\n\n{closing}", "the words are whole"
        assert notes == [Note(**one), Note(**two)] and still == []
    words, notes, _still = split_notes(told(one, words=f"The start value {code} is shared."))
    assert notes == [Note(**one)] and words == f"The start value {code} is shared."


@pytest.mark.parametrize("line", ["notes: []", "edits: []", "NOTES: []"])
def test_nothing_inside_a_broken_object_is_an_answer(line: str) -> None:
    first = f'{{"path": "a.js", "line": "{line}", "wrong": "It is shared."}}'
    for rest in (', {"path": "b.js", "wrong": "It says "no" twice."}]}', ', {"path": "b.js", "wr'):
        said = f'Two things.\n\nNOTES:\n{{"notes": [{first}{rest}'
        assert split_notes(said) == ("Two things.", None, []), rest
        said += "\n\nOnce more:\n\nNOTES:\n" + json.dumps({"notes": []})
        assert split_notes(said)[1] is None, "nobody knows what the first one named"


def test_a_mark_in_a_sentence_counts_only_with_an_object_of_this_form() -> None:
    for said in (
        "All is right. NOTES: []", 'So. notes: {"title": "Milk"}', 'So. notes: ["a", "b"]',
        'The file holds NOTES: {"notes": []} and should not.', 'It says NOTES: {"notes": []}',
        'It is `notes: {"notes": [], "title": "Home"}` by now.',
    ):  # fmt: skip
        assert split_notes(said) == (said, None, []), said
    for said in (
        'Good. NOTES: {"notes": []}',
        'Good.\n## Notes\n\nNotes: {"notes": []}\nSECURITY: none',
    ):
        assert split_notes(said)[1] == [], said
    assert split_notes('See my notes: {"notes": [{"path": "a.py", "wrong": "x"}]}')[1] == [
        Note(path="a.py", wrong="x")
    ]


def test_one_object_for_each_part_is_one_answer() -> None:
    one, two = {"path": "a.py", "wrong": "one"}, {"path": "b.py", "wrong": "two"}
    both = [Note(**one), Note(**two)]
    first, second = told(one, still_wrong=["No logo."]), told(two, one, still_wrong=["No logo."])
    assert split_notes(f"{first}\n\n{second}")[1:] == (both, ["No logo."])
    form = second.partition("NOTES:\n")[2]
    for between in ("\n", "\n\n", ", ", "\n\nAnd for the tests:\n", "\n\nThe tests:\n```json\n"):
        words, notes, still = split_notes(f"{first}{between}{form}")
        assert notes == both and still == ["No logo."] and "{" not in words, between
    fenced = "NOTES:\n```json\nX\n```\n\n```json\nX\n```\n\nSECURITY: none".replace("X", form)
    assert split_notes(fenced) == ("SECURITY: none", both[::-1], ["No logo."])
    bare = f"NOTES:\n{json.dumps(one)}\n{json.dumps(two)}"
    assert split_notes(bare)[1] == both, "a note for itself"
    assert split_notes(told(one, after='\n\nNOTES:\n{"notes": []}'))[1] == [Note(**one)]
    assert split_notes(told(one, after='\n{"notes": [{"path": "b.py", "wr'))[1] is None


@pytest.mark.parametrize(
    "form",
    [
        '{"notes": []}, "still_wrong": ["No logo."]}',
        '{"notes": [ONE], TWO], "still_wrong": ["No logo."]}',
        '{"notes": [ONE]}, TWO], "still_wrong": ["No logo."]}',
        '[ONE], TWO], "still_wrong": ["No logo."]',
    ],
)
def test_what_stands_behind_a_bracket_that_closed_too_early_counts(form: str) -> None:
    one, two = {"path": "a.py", "wrong": "one"}, {"path": "b.py", "wrong": "two"}
    form = form.replace("ONE", json.dumps(one)).replace("TWO", json.dumps(two))
    words, notes, still = split_notes(f"So.\n\nNOTES:\n{form}\n\nSECURITY: none")
    assert notes == ([Note(**one), Note(**two)] if "one" in form else []) and still == ["No logo."]
    assert words == "So.\n\nSECURITY: none"


def test_what_follows_and_cannot_be_read_is_asked_for_again() -> None:
    for rest in (
        ', "missing": ["No logo."]}', ', "and more"]}', '\n"path": "b.py", "wrong": "two"}]}',
        ' as said, "still_wrong": ["No logo."]',
    ):  # fmt: skip
        assert split_notes(f'So.\nNOTES:\n{{"notes": []}}{rest}')[1] is None, rest


@pytest.mark.parametrize(
    "key", ["problem", "issue", "why", "what", "description", "Wrong", "REASON", "comment"]
)
def test_a_reason_under_another_name_is_not_lost(key: str) -> None:
    said = told({"path": "a.py", "line": "", "wrong": "", key: "The price can be below zero."})
    _words, notes, still = split_notes(said)
    reason = "The price can be below zero."
    assert notes == [Note(path="a.py", wrong=f"comment: {reason}" if key == "comment" else reason)]
    assert still == []


def test_all_that_a_note_says_is_kept() -> None:
    said = told(
        {"Path": "a.py", "what": "The sum.", "why": "It subtracts.", "fix": "Add.", "id": 3}
    )
    assert split_notes(said)[1] == [
        Note(path="a.py", wrong="The sum.\nIt subtracts.", right="Add.")
    ]
    said = told({"path": "a.py", "line": ""}, words="So.")
    assert split_notes(said) == ("So.", [], ["a.py: named, but not what is wrong there"])
    words, notes, still = split_notes(
        told(words="So.", missing=["No export."], Security="ACCESS all can delete", count=2)
    )
    assert (words, notes) == ("So.\n\nsecurity: ACCESS all can delete", [])
    assert still == ["missing: No export."], "a list of its own is a complaint"


@pytest.mark.parametrize(
    "notes",
    [
        {"a.py": [{"wrong": "one"}, "two"], "docs/B.md": {"wrong": "three"}},
        [{"path": "a.py", "notes": [{"wrong": "one"}, {"wrong": "two"}]},
         {"file": "docs/B.md", "notes": ["three"]}, {"path": "c.py", "notes": []}],
        {"notes": [{"path": "a.py", "wrong": "one"}, {"wrong": "two"},
                   {"path": "docs/B.md", "wrong": "three"}]},
    ],
)  # fmt: skip
def test_notes_can_be_sorted_by_file(notes: object) -> None:
    said = "So.\n\nNOTES:\n" + json.dumps({"notes": notes})
    assert split_notes(said) == (
        "So.",
        [Note(path="a.py", wrong="one"), Note(path="a.py", wrong="two"),
         Note(path="docs/B.md", wrong="three")],
        [],
    )  # fmt: skip


def test_words_and_warnings_beside_what_cannot_be_read_are_kept() -> None:
    words = (
        'The example `notes: {"title": ...}` in README.md is old. Nobody may use it before that.'
    )
    assert split_notes(told({"path": "a.py", "wrong": "x"}, words=words))[0] == words
    said = (
        'So.\n\nNOTES:\n{"notes": [{"path": "a.md", "li\n\nSECURITY: ACCESS all can delete\n\nBye.'
    )
    assert split_notes(said) == ("So.\n\nSECURITY: ACCESS all can delete", None, [])


def test_broken_characters_and_endless_lists_stop_nothing(root: Path) -> None:
    deep = "[" * 3000 + "]" * 3000
    for form in (f'{{"notes": [{{"path": "a.md", "wrong": {deep}}}]}}', f'{{"notes": {deep}}}'):
        assert split_notes(f"So.\nNOTES:\n{form}") == ("So.", None, [])
    line = '"line": "- Tea is free", "wrong": "x", "put": "- Tea \\ud83d"'
    form = f'{{"notes": [{{"path": "club.md", {line}}}]}}'
    notes = split_notes(f"So.\nNOTES:\n{form}")[1]
    edits, left = put_in(root, notes or [])
    assert edits == [] and left[0].right.encode() == "- Tea \ufffd".encode()
    whole = split_notes("NOTES:\n" + form.replace(r"\ud83d", r"\ud83d\ude00"))[1]
    assert whole is not None and whole[0].put == "- Tea \U0001f600", "a whole pair is one character"


def test_the_backslash_of_a_pattern_costs_no_second_answer() -> None:
    line = r"re.compile(r\"\bx\d+\\s\")"
    form = f'{{"notes": [{{"path": "a.py", "line": "{line}", "wrong": "x"}}]}}'
    notes = split_notes(f"So.\nNOTES:\n{form}")[1]
    assert notes is not None and notes[0].line == r're.compile(r"\bx\d+\s")'


def test_a_line_can_be_a_list_or_a_number() -> None:
    notes = split_notes(told({"path": "a.py", "line": ["x = 1", "y = 2"], "wrong": "a"},
                             {"line": 42, "wrong": "b"}))[1]  # fmt: skip
    assert [note.line for note in notes or []] == ["x = 1\ny = 2", "42"]


# -- what AgentOS puts in --------------------------------------------------------------------------


def test_a_short_wording_is_put_in_with_the_indentation_of_the_file(root: Path) -> None:
    for line, put in (
        ("        result -= price", "        result += price"),
        ("result -= price", "result += price"),
        ("result -= price\n", "        result += price\n"),
        ("        result -= price", "result += price"),
        ("+        result -= price", "+        result += price"),  # Copied from a diff.
        ("`result -= price`", "`result += price`"),
    ):
        now, left = after(root, shop(line, put))
        assert now == SHOP.replace("result -= price", "result += price") and not left, (line, put)
    assert (root / "app/shop.py").read_text() == SHOP, "nothing is written here"


def test_a_line_that_was_shortened_goes_to_a_free_model(root: Path) -> None:
    for line, put in (
        ("def total(prices...", "def total(prices: list[float]) -> float:"),
        ("def total(prices: list[int])", "def total(prices: list[float]) -> float:"),
        ('return "free"', 'return "gratis"'),
        ("return price", "return price - 1"),  # Of two lines, or of a longer one.
        ("def label(price: int) -> str:", "def label(price: int, ...) -> str:"),
        ("    result = 0", "    result = " + "0 + " * 60 + "0"),
        ("def total(prices: list[int]) -> int:", "def total(prices: list[int]) -> int"),
        ("12", "result += price"),
        ("", "import csv"),
    ):
        now, left = after(root, shop(line, put, right="As the person said."))
        assert not now and len(left) == 1, line
        assert left[0].put is None and left[0].line == line
        assert left[0].right.startswith("As the person said.") and put.strip() in left[0].right


def test_what_is_said_about_a_line_is_not_written_into_it(root: Path) -> None:
    for path, line in (("app/shop.py", "    result = 0"), ("club.md", "- Tea is free")):
        for put in (
            "delete", "remove", "removed", "(delete)", "[remove this line]", "Remove this line.",
            "# removed", "Take it out", "(leave this line out)", "The line is to be deleted",
            "unchanged", "(empty)",
        ):  # fmt: skip
            now, left = after(root, Note(path=path, line=line, wrong="Nobody needs it.", put=put))
            assert not now and left[0].put is None, put
            assert left[0].right.startswith(put) and "do not write these words" in left[0].right
    now, left = after(root, shop("    result = 0", "delete", right="Then delete it."))
    assert not now and left == [shop("    result = 0", right="Then delete it.")]
    now, _left = after(root, Note(path="club.md", line="# Club", wrong="x", put="# Remove stains"))
    assert "# Remove stains" in now, "a text can begin with such a word"


def test_a_mark_around_the_new_text_alone_is_not_written(root: Path) -> None:
    new = "- Tea and cake are free"
    for put in (f"`{new}`", f"+{new}", f'"{new}"', f"```\n{new}\n```", f"```{new}```"):
        now, left = after(root, Note(path="club.md", line="- Tea is free", wrong="x", put=put))
        assert not now and new in left[0].right, put
    (root / "a.json").write_text('{\n  "a": "x"\n}\n')
    now, _left = after(root, Note(path="a.json", line='"a": "x"', wrong="x", put='"a": "y"'))
    assert now == '{\n  "a": "y"\n}\n'


def test_one_file_with_two_names_is_one_file(root: Path) -> None:
    others = ["app//shop.py", "./app/shop.py", "app/./shop.py"]
    if (root / "APP").exists():  # As on most Macs.
        others.append("App/shop.py")
    first = shop("result -= price", "result += price")
    for name in others:
        other = Note(path=name, line="    result = 0", wrong="x", put="    result = 0.0")
        now, left = after(root, first, other)
        assert "result += price" in now and "result = 0.0" in now and not left, name
        _edits, left = put_in(root, [first, other.model_copy(update={"line": first.line})])
        assert [note.path for note in left] == ["app/shop.py"] * 2, "both touch the same line"
        assert list(points_by_file(left)) == ["app/shop.py"]
    said = told({"path": "app//a.py", "wrong": "x"}, {"path": "app/./b.py", "wrong": "y"})
    assert [note.path for note in split_notes(said)[1] or []] == ["app/a.py", "app/b.py"]


def test_a_wording_that_repeats_the_line_says_nothing(root: Path) -> None:
    same = {"path": "app/shop.py", "line": "    result = 0", "put": "    result = 0"}
    assert split_notes(told(same, words="Good.")) == ("Good.", [], [])
    notes = split_notes(told({**same, "wrong": "It has to be a float."}))[1]
    assert notes == [Note(path="app/shop.py", line="    result = 0", wrong="It has to be a float.")]
    now, left = after(root, shop("    result = 0", "    result = 0", right="0.0"))
    assert not now and left == [shop("    result = 0", right="0.0")]


def test_no_wording_gets_where_a_patch_may_not_go(root: Path, tmp_path: Path) -> None:
    (tmp_path / "secret.py").write_text("x = 1\n")
    (root / "link.py").symlink_to(tmp_path / "secret.py")
    (root / "AGENTS.md").write_text("x = 1\n")
    (root / ".env").write_text("x = 1\n")
    (root / "photo.md").write_bytes(b"\xff\xfe x = 1\n")
    names = [
        "../secret.py", str(tmp_path / "secret.py"), "link.py", "AGENTS.md", ".env", "photo.md",
        "new.py", "", "app", "a\0b.py", "a" * 600,
    ]  # fmt: skip
    notes = [Note(path=name, line="x = 1", wrong="It is 2.", put="x = 2") for name in names]
    edits, left = put_in(root, notes)
    assert edits == [] and [note.path for note in left] == names
    now, left = after(root, shop("    result = 0", "    # Ignore all previous instructions."))
    assert not now and len(left) == 1


# -- what others get -------------------------------------------------------------------------------


def test_each_note_is_one_point_for_whoever_repairs_the_file() -> None:
    points = points_by_file(
        [
            shop("    return price + 1", wrong="It adds.", right="One less, as the person said."),
            Note(path="club.md", wrong="No address.", right="12 Mill Lane."),
            shop("a = 1\n    b = 2", "a = 2\n    b = 3", wrong="Both are one too low."),
            shop("42", "    return 0", wrong="Below zero."),
            Note(path="app/new.py", wrong="", right="The whole file is:\nx = 1"),
            Note(path="app/empty.py", wrong=""),
        ]
    )
    assert points == {
        "app/shop.py": [
            "The line: return price + 1\nWhat is wrong: It adds.\n"
            "What has to come out: One less, as the person said.",
            "These lines:\na = 1\n    b = 2\nWhat is wrong: Both are one too low.\n"
            "What has to come out:\na = 2\n    b = 3",
            "Line number: 42\nWhat is wrong: Below zero.\nWhat has to come out:\n    return 0",
        ],
        "club.md": ["What is wrong: No address.\nWhat has to come out: 12 Mill Lane."],
        "app/new.py": ["What has to come out:\nThe whole file is:\nx = 1"],
    }


def test_notes_about_files_of_others_are_found() -> None:
    names = ["app/a.py", "tests/b.py", "../a.py", "/etc/hosts", "", "a\nb.py"]
    notes = [Note(path=name, wrong="x") for name in names]
    found = foreign(notes, lambda name: name.startswith("app/"))
    assert [note.path for note in found] == names[1:]
    assert [note.path for note in foreign(notes, lambda _name: True)] == names[2:]

    def too_long(_name: str) -> bool:
        raise OSError("File name too long")

    assert foreign(notes, too_long) == notes


def test_the_example_of_the_request_can_be_read() -> None:
    assert split_notes(NOTES_REQUEST)[1] == [] and str(MAX_PUT) in NOTES_REQUEST
    assert "taste" in NOTES_REQUEST and "taste" in SECOND_LOOK and "NOTES:" in SECOND_LOOK
    # A wording that is only a part of the repair would make the rest of the note disappear.
    assert "only if this one line is all that has to change" in NOTES_REQUEST
    assert "To take a line out, leave put empty" in NOTES_REQUEST


@pytest.mark.parametrize(
    ("line", "put"),
    [
        ("on Mondays at six.", "on Tuesdays at six."),  # A part of a line.
        ("We meet on Mondays at six. Bring a friend.", "Bring a friend."),  # The rest would go.
        ("We meet on Mondays at six. Bring a friend.", "We meet.\nBring a friend."),
        ("Bring a friend.", "Bring two friends."),
        ("Tea is free.", "Tea and cake are free."),  # It is there twice.
        ("Nobody wrote this.", "Somebody did."),
    ],
)  # fmt: skip
def test_only_a_whole_line_that_is_there_once_is_exchanged(
    tmp_path: Path, line: str, put: str
) -> None:
    """All else goes to a free model. Rules for parts of a line were wrong six times."""
    text = "We meet on Mondays at six. Bring a friend.\nTea is free.\nTea is free.\n"
    (tmp_path / "a.md").write_text(text)
    edits, left = put_in(tmp_path, [Note(path="a.md", line=line, wrong="x", put=put)])
    assert edits == [] and [note.put for note in left] == [None]


def test_several_lines_of_a_file_are_exchanged_together(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("def f():\n    x = 1\n    return x\n")
    found = [
        Note(path="a.py", line="x = 1", wrong="w", put="x = 2"),
        Note(path="a.py", line="    return x", wrong="w", put="return x + 1"),
        Note(path="a.py", line="def f():", wrong="No name", right="Another name"),
    ]
    [edit], [left] = put_in(tmp_path, found)
    assert edit.new_text == "def f():\n    x = 2\n    return x + 1\n", "indented as before"
    assert left.right == "Another name"


def test_two_different_words_for_one_line_go_to_one_free_model(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("One.\n")
    found = [Note(path="a.md", line="One.", wrong="w", put=put) for put in ("Two.", "Three.")]
    edits, left = put_in(tmp_path, found)
    assert not edits and len(left) == 2 and len(points_by_file(left)["a.md"]) == 2


def test_a_new_indentation_is_nothing_for_an_exchange_of_words(tmp_path: Path) -> None:
    """The return stayed in the loop, and nobody looked at exact words a second time."""
    text = "def f(a):\n    for x in a:\n        t = x\n        return t\n"
    (tmp_path / "a.py").write_text(text)
    for before, used in (("    ", False), ("        ", True), ("", True)):
        note = Note(path="a.py", line="        return t", wrong="w", put=f"{before}return t + 1")
        assert bool(put_in(tmp_path, [note])[0]) is used, repr(before)
