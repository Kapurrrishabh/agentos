"""What was checked about a result: by whom, against which source, and what nobody looked at.

AgentOS kept only what went wrong. So nobody could tell a sentence that was compared with a fact
from one that nobody has read. Now each check leaves an entry. What was not looked at is ``open``.
It is never counted as right.
"""

from __future__ import annotations

import hashlib
import re
import textwrap
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from app.database.models import Artifact, IntegrationProposal, Project, Task
from app.orchestration.agreement import (
    DAYS,
    FOR_WHOM,
    KINDS,
    SMALL_WORDS,
    WORD,
    plain_number,
    values_of,
)
from app.orchestration.outcome import RULES, is_code
from app.orchestration.sentences import LONGEST_SENTENCE, MONTHS, split_sentences
from app.orchestration.tree import Question
from app.security.git import run_git
from app.security.redaction import SecretRedactor

RECORD = "quality_record"
MAX_ENTRIES = 200
MAX_TEXT = 300
NOT_ALL = "Directions in [brackets] are not compared."

Dimension = Literal[
    "correctness", "completeness", "instructions", "consistency", "presentation", "usability",
    "safety",
]  # fmt: skip
DIMENSIONS: tuple[Dimension, ...] = (
    "correctness", "completeness", "instructions", "consistency", "presentation", "usability",
    "safety",
)  # fmt: skip
Result = Literal["ok", "not ok", "open"]
Basis = Literal["measured", "stated", "inferred", "read", "no claim", "none"]
By = Literal["program", "another model", "the author", "nobody"]


class Entry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    dimension: Dimension
    file: str
    what: str
    also: list[str] = Field(default_factory=list)  # Other files that it is about, too.
    result: Result
    why: str = ""
    source: str = ""  # Such as "brand.md:4". Only if AgentOS has shown that line.
    basis: Basis = "none"
    by: By = "nobody"
    judge: str = ""  # Which model it was.
    minor: bool = False  # Only in the whole list: if something is always open, nobody reads it.

    @property
    def files(self) -> list[str]:
        return [name for name in (self.file, *self.also) if name]

    @property
    def confidence(self) -> str:
        """Worked out from who looked and what it rests on. No model rates itself."""
        if self.by == "nobody" or self.result == "open":
            return ""
        if self.by == "program":
            return "high"
        if self.by == "the author" or self.basis in {"none", "no claim"}:
            return "low"
        return "medium"  # Whatever a model says yes to: it misses about one mistake in ten.


class Looked(BaseModel):
    """What came out of the last look at the finished texts."""

    doubts: list[str] = Field(default_factory=list)
    entries: list[Entry] = Field(default_factory=list)
    heard: bool = False  # Else no model has looked, which is not the same as nothing found.


# -- sources with line numbers --------------------------------------------------------------------


_NAMED = re.compile(r"\bL([0-9]{1,5})\b")


@dataclass
class Shown:
    """The lines that a model gets to see, so that it can name one and AgentOS can look it up.

    Each line has a mark of its own over all sources, such as ``L12``. Asked for a file and a line,
    a small model copied the name of the file from the example.
    """

    lines: dict[int, tuple[str, int, str]] = field(default_factory=dict)  # File, line, text.

    def add(self, name: str, text: str) -> str:
        """The text with its marks. Keys are taken out before that."""
        clean = SecretRedactor().redact_text(text)
        rows = clean.splitlines()
        if len(rows) != len(text.splitlines()):
            return clean  # A key over several lines was in it, so no number would be right.
        said = []
        for number, row in enumerate(rows, 1):
            if row.strip():
                mark = len(self.lines) + 1
                self.lines[mark] = (name, number, row)
                said.append(f"L{mark}| {row}")
        return "\n".join(said)

    def find(self, said: str) -> list[tuple[str, str]]:
        """The sources that really exist among those a model named, with what stands there."""
        marks = [int(mark) for mark in _NAMED.findall(said)]
        if re.fullmatch(r"\s*[0-9]{1,5}\s*", said):
            marks = [int(said)]
        # Two at most: numbers from many lines prove nothing together.
        found = [self.lines[mark] for mark in dict.fromkeys(marks) if mark in self.lines][:2]
        return [(f"{name}:{number}", row) for name, number, row in found]


# A wish can hold a question, or what was right before the next wish changed it.
_NO_FACTS = frozenset({"request", "earlier_requests"})


def stated_in(sentence: str, shown: Shown) -> str | None:
    """The fact that says this in the same words, whatever source a model has named.

    A small model named the notes of an earlier step, or nothing, and "Address: 21 Station Street"
    was without proof, although that stands in a file of the project.
    """
    said = set(_tokens(sentence))
    for name, number, row in shown.lines.values():
        source = f"{name}:{number}"
        if name in _NO_FACTS:
            continue
        if said and said <= set(_tokens(row)) and not _WEAK.search(source):
            if basis_of(sentence, row) == "stated":
                return source
    return None


_NOT = re.compile(
    r"\b(?:not|no|never|none|without|n't|cannot|nicht|kein\w*|nie|niemals|ohne)\b|n['\u2019]t\b|"
    r"(?:\u0928\u0939\u0940\u0902|\u092e\u0924|\u092c\u093f\u0928\u093e)",
    re.I,
)
_NUMBER_WORDS = {
    word: str(number)
    for number, words in enumerate(
        (
            "zero null", "one eins", "two zwei", "three drei", "four vier", "five f\u00fcnf",
            "six sechs", "seven sieben", "eight acht", "nine neun", "ten zehn", "eleven elf",
            "twelve zw\u00f6lf", "thirteen dreizehn", "fourteen vierzehn",
            "fifteen f\u00fcnfzehn", "sixteen sechzehn", "seventeen siebzehn",
            "eighteen achtzehn", "nineteen neunzehn", "twenty zwanzig",
        )
    )
    for word in words.split()
}  # fmt: skip


# If the fact has one of these and the sentence has not, the sentence leaves out a condition.
_CONDITION = frozenset(
    "for if unless except but only least most minimum maximum that who which when while until some "
    "für wenn falls sofern außer aber nur mindestens höchstens bis solange manche".split()
)
# "Members can pay in cash" does not follow from "Members have to pay in cash".
_SENSE = frozenset(
    "can may must should have has shall or from to into before after kann k\u00f6nnen darf "
    "d\u00fcrfen muss m\u00fcssen soll sollen oder von nach vor".split()
)
# Passed over inside the fact, these change what it says: "Doors open at 18:30, the concert begins
# at 19:00" does not say that the doors open at 19:00.
_TELLING = {
    word[:6]
    for word in [
        *DAYS, *FOR_WHOM,
        *"open closed opens closes ge\u00f6ffnet geschlossen offen zu".split(),
        *(month for month in MONTHS if len(month) > 3),
        *"wrong false formerly former until unless when if falsch fr\u00fcher bisher wenn".split(),
        *"\u0916\u0941\u0932\u0940 \u092c\u0902\u0926".split(),
    ]
}  # fmt: skip
# Of these every value of the sentence has to stand in the fact, as the same kind of value.
_VALUES = frozenset("date weekday time duration money share phone mail year".split())


def _tokens(text: str) -> list[str]:
    """Its words that carry meaning and its numbers, in their order."""
    found = []
    for hit in re.finditer(rf"\d[\d.,]*|{WORD.pattern}", text):
        word = hit[0].casefold()
        if word[0].isdigit():
            found.append(plain_number(word))
        elif word in _NUMBER_WORDS:
            found.append(_NUMBER_WORDS[word])
        elif len(word) > 2 and word not in SMALL_WORDS or word in {"at", "up"}:
            found.append(word[:6])
    return found


# What a model or a web page said before, the old text itself and a draft are weaker than a fact.
_WEAK = re.compile(
    r"^(?:found_before|old .+|seen in .+):\d+$|"
    r"(?:^|[-_./ ])(?:old|draft|entwurf|alt|archive?|backup|previous)(?=[-_./ :\d])",
    re.I,
)


def basis_of(sentence: str, row: str) -> Basis:
    """``stated`` only if all its words and values stand there, in the same order and sense.

    "12 at the door, 15 before" has all words of "15 at the door, 12 before", and "it is free" is
    not all of "it is free for private use". Also then a reader has to say yes as well. A line that
    shares no word and no number with it is no source, whoever named it.
    """
    said, there = _tokens(sentence), _tokens(row)
    if not set(said) & set(there) - {"at", "up"}:
        return "none"
    # A row can be a whole paragraph. The sentence of it that says the same is the source.
    parts = [part for line in row.splitlines() for part in split_sentences(line)]
    best = max(parts, key=lambda part: _in_common(said, _tokens(part)), default=row)
    if _in_common(said, _tokens(best)) < len(said):
        return "inferred"
    if best.rstrip(" *_\"'").endswith("?") and not sentence.rstrip().endswith("?"):
        return "inferred"  # "Are dogs allowed?" does not say that they are.
    same_sense = (_NOT.search(sentence) is None) == (_NOT.search(best) is None)
    left_out = _CONDITION & _words(best) - _words(sentence)
    other = _SENSE & _words(sentence) - _words(best)
    values = _values_in(sentence) <= _values_in(best)
    sure = same_sense and values and not left_out and not other and _stands_together(said, best)
    return "stated" if sure else "inferred"


def _stands_together(said: list[str], fact: str) -> bool:
    """Whether the words stand in the fact with nothing between or around them that changes them.

    ``said`` has to be in it. "Parking is free" is less than "Parking is free after 18:00".
    """
    pieces = re.split(r"([;\u2013]|:(?!\d)|,\s|\b(?:and|und)\b)", fact)
    clauses, marks = [_tokens(part) for part in pieces[::2]], pieces[1::2]
    there = [(word, at) for at, clause in enumerate(clauses) for word in clause]

    def leads_in(at: int) -> bool:
        """ "Wrong in the old flyer: …", "In December, …": it changes what comes after it."""
        if at == 0 or not clauses[at - 1]:
            return False
        mark = marks[at - 1].strip()
        return mark == ":" or (mark == "," and len(clauses[at - 1]) <= 3)

    def tells(words: list[tuple[str, int]]) -> bool:
        return any(word[0].isdigit() or word in _TELLING for word, _at in words)

    for begin in range(len(there)):
        left, skipped, at = list(said), [], begin
        while at < len(there) and left:
            if there[at][0] == left[0]:
                left.pop(0)
            else:
                skipped.append(there[at])
            at += 1
        if left:
            return False  # Nor from any later word.
        if there[begin][0] != said[0] or tells(skipped):
            continue
        head = [item for item in there[:begin] if item[1] == there[begin][1]]
        rest = [item for item in there[at:] if item[1] == there[at - 1][1]]
        if not tells(head) and not rest and not leads_in(there[begin][1]):
            return True
    return False


def _words(text: str) -> set[str]:
    return {word.casefold() for word in WORD.findall(text)}


def _values_in(text: str) -> set[tuple[str, str]]:
    return {(fact.kind, fact.value) for fact in values_of(text) if fact.kind in _VALUES}


def _in_common(one: list[str], other: list[str]) -> int:
    """How many words stand in both in the same order."""
    row = [0] * (len(other) + 1)
    for left in one:
        before = 0
        for at, right in enumerate(other, 1):
            before, row[at] = row[at], before + 1 if left == right else max(row[at], row[at - 1])
    return row[-1]


def about_claim(
    file: str,
    sentence: str,
    *,
    yes: bool | None,
    said_source: str,
    why: str,
    shown: Shown,
    judge: str,
    own: bool,
    unheard: str = "no free model has answered",
) -> Entry:
    """The entry for one sentence that was, or was not, compared with the facts."""
    entry = Entry(dimension="correctness", file=file, what=sentence, result="open", why=unheard)
    if yes is None:
        return entry
    entry.by, entry.judge = ("the author" if own else "another model"), judge
    named = shown.find(said_source)
    entry.source, entry.why = ", ".join(name for name, _row in named), why
    if not yes:
        entry.result, entry.basis = "not ok", "inferred" if entry.source else "none"
        return entry
    entry.result = "ok"
    if len(sentence) >= LONGEST_SENTENCE:
        entry.result, entry.why = "open", "only the beginning of this sentence was compared"
    if named:
        # Only lines that are facts can prove it. A web page beside one lends it nothing.
        facts = "\n".join(row for name, row in named if not _WEAK.search(name))
        entry.basis = basis_of(sentence, facts)
        if entry.basis == "none" and basis_of(sentence, "\n".join(r for _n, r in named)) != "none":
            entry.basis = "inferred"
    elif said_source.strip().casefold() == "nothing" and not any(ch.isdigit() for ch in sentence):
        entry.basis = "no claim"  # With a number in it, it claims something.
    if entry.basis != "stated" and (source := stated_in(sentence, shown)) is not None:
        entry.basis, entry.source = "stated", source
    return entry


# -- keeping it -----------------------------------------------------------------------------------


def blob_id(data: bytes) -> str:
    """The name that Git gives to this content."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def text_id(text: str) -> str:
    """The hash that AgentOS keeps of what a program made."""
    return hashlib.sha256(text.encode()).hexdigest()


def keep_record(
    db: Session, task: Task, ids: dict[str, str], made: dict[str, str], entries: list[Entry]
) -> None:
    """Keep what was found out about the final files. The caller commits.

    ``ids`` are the files of the change with the name that Git gives to what was read. ``made`` are
    results of programs, with the hash that AgentOS keeps of them. The record has no file of its
    own: one with a fixed name would lose the earlier rounds.
    """
    clean, order = SecretRedactor(), {"not ok": 0, "open": 1, "ok": 2}
    rows = []
    for item in sorted(entries, key=lambda entry: order[entry.result])[:MAX_ENTRIES]:
        facts = item.model_dump()
        for key in ("what", "why", "source"):
            facts[key] = " ".join(clean.redact_text(facts[key]).split())[:MAX_TEXT]
        rows.append(facts)
    left_out = len(entries) - len(rows)
    db.add(
        Artifact(
            project_id=task.project_id,
            task_id=task.id,
            artifact_type=RECORD,
            metadata_json={"files": ids, "made": made, "entries": rows, "left_out": left_out},
        )
    )


def _newest_record(db: Session, change: IntegrationProposal) -> dict[str, Any]:
    row = (
        db.query(Artifact)
        .filter_by(task_id=change.task_id, artifact_type=RECORD)
        .order_by(Artifact.created_at.desc(), Artifact.id.desc())
        .first()
    )
    return dict(row.metadata_json or {}) if row is not None else {}


def _entries_of(facts: dict[str, Any]) -> list[Entry]:
    found = []
    for item in facts.get("entries") or []:
        try:
            found.append(Entry.model_validate(item))
        except ValidationError:
            continue
    return found


# -- reading it -----------------------------------------------------------------------------------

_BY_RULE: dict[str, Dimension] = {
    "exists": "completeness", "opens": "usability", "valid_json": "usability",
}  # fmt: skip
_TESTS = ("unit_tests", "integration_tests")
_NOT_COMPARED = "nobody has compared what it says with the facts"


def _rule_in(text: str) -> str | None:
    """Which rule a condition was, from its words. They are kept, the rule itself was not."""
    for rule, (_kind, words) in RULES.items():
        head, _, tail = words.partition("{value}")
        pattern = re.escape(head) + (".+" if "{value}" in words else "") + re.escape(tail)
        if re.search(rf": {pattern}$", text, re.S):
            return rule
    return None


def _from_check(check: dict[str, Any]) -> Entry:
    status, kind = str(check.get("status")), str(check.get("check_type"))
    said = str(check.get("command") or kind)
    result: Result = {"PASSED": "ok", "FAILED": "not ok"}.get(status, "open")  # type: ignore[assignment]
    entry = Entry(dimension="usability", file="", what=said[:MAX_TEXT], result=result)
    if result != "open":
        entry.by, entry.basis = "program", "measured"
    if kind == "condition":
        rule = _rule_in(said)
        entry.dimension = _BY_RULE.get(rule or "", "instructions")
        entry.file = said.partition(": ")[0]
        entry.why = str(check.get("found") or "")[:MAX_TEXT]
    # A test that passed says that it works. "The facts: 1 confirmed" was said about it, and beside
    # it "nobody has checked whether it works".
    if result == "open":
        entry.why = str(check.get("reason_code") or "it did not run")
    return entry


def quality_of(db: Session, change: IntegrationProposal) -> list[Entry]:
    """All that is known about this change. The one place that the terminal and the CLI read.

    An entry counts only if every file that it is about is still the one that was looked at.
    """
    facts = change.verification_json or {}
    entries = [_from_check(item) for item in facts.get("checks") or [] if isinstance(item, dict)]
    record = _newest_record(db, change)
    ids, made = _names(record.get("files")), _names(record.get("made"))
    results = _names(facts.get("results"))
    names = [str(name) for name in change.changed_files_json or []]
    now = _content(change, [*names, *ids], db)
    # A name can be a file of the change and a result of a program. Then both have to match.
    same = {
        name
        for name in {*ids, *made}
        if (name not in ids or now.get(name) == ids[name])
        and (name not in made or results.get(name) == made[name])
    }
    found = [
        item for item in _entries_of(record) if item.files and same.issuperset(item.files)
    ]
    entries += found
    if (left_out := record.get("left_out")) and found:
        entries.append(
            Entry(dimension="correctness", file="", what=f"{left_out} more entries", result="open",
                  why="there was no room to keep them")  # fmt: skip
        )
    tested = any(
        isinstance(check, dict)
        and check.get("check_type") in _TESTS
        and check.get("status") == "PASSED"
        for check in facts.get("checks") or []
    )
    # Without a readable commit nobody knows what is gone, so everything is listed.
    names = [name for name in names if not now or name in now or name in results]
    # A file with nothing but short lines was not compared.
    compared = {name for item in found if item.dimension == "correctness" and not item.minor
                for name in item.files}  # fmt: skip
    for name in dict.fromkeys([*names, *(name for name in results if _is_read(name))]):
        if name in compared:
            continue
        if PurePosixPath(name).suffix.lower() in {".html", ".htm"}:
            entries.append(_nobody(name, "nobody has compared what it shows with the facts"))
        elif is_code(name):
            if not tested:
                entries.append(_nobody(name, "no test has run for this change"))
            elif not _named_in_a_test(db, change, name):
                entries.append(_nobody(name, "tests have passed, but none of them names this file"))
        elif name in {*ids, *made} and name not in same:
            entries.append(_nobody(name, "it is not the version that was looked at"))
        else:
            entries.append(_nobody(name, _NOT_COMPARED))
    return entries


def _named_in_a_test(db: Session, change: IntegrationProposal, name: str) -> bool:
    """Whether a test speaks of this file. Else its passing says nothing about it."""
    path = PurePosixPath(name)
    if _is_test(name) or path.name == "__init__.py":
        return True
    project = db.get(Project, change.project_id)
    if project is None or not change.head_commit:
        return False
    root, commit = Path(project.root_path), change.head_commit
    listed = run_git(root, "ls-tree", "-r", "--name-only", "-z", commit, check=False).stdout
    tests = [item for item in listed.split("\0") if _is_test(item)][:300]
    if not tests:
        return False
    # Where all files of a folder belong together, a test brings nothing in: ``prices_test.go``.
    if path.suffix.lower() in {".go", ".java", ".kt", ".swift", ".cs", ".scala"}:
        plain = path.stem.casefold()
        alike = [PurePosixPath(item).stem.casefold() for item in tests]
        return any(re.sub(r"[_-]?tests?$|^tests?[_-]?", "", item) == plain for item in alike)
    # Brought in, not only a variable with the same name.
    stem = re.sub(r"[^\w]", ".", path.stem)
    brings = rf"(import|from|require|include|use|load|open|run|Popen).*(^|[^A-Za-z0-9_]){stem}"
    found = run_git(
        root, "grep", "-l", "-E", "-e", f"{brings}([^A-Za-z0-9_]|$)", commit, "--", *tests,
        check=False,
    )  # fmt: skip
    return bool(found.stdout.strip())


def _is_test(name: str) -> bool:
    path = PurePosixPath(name)
    stem = path.name.split(".")[0].lower()
    return is_code(name) and (
        stem.startswith("test_")
        or stem.endswith(("_test", "_spec"))
        or re.search(r"\.(?:test|spec)\.", path.name.lower()) is not None
        or not {"tests", "test", "__tests__", "spec"}.isdisjoint(path.parts[:-1])
        or path.name == "conftest.py"
    )


def _names(facts: object) -> dict[str, str]:
    """Names of files with a hash, whatever stands in the database."""
    return {str(k): str(v) for k, v in facts.items()} if isinstance(facts, dict) else {}


def _nobody(name: str, why: str) -> Entry:
    return Entry(dimension="correctness", file=name, what="what is in it", result="open", why=why)


def _content(change: IntegrationProposal, names: list[str], db: Session) -> dict[str, str]:
    """What the change holds now, as Git names it."""
    project = db.get(Project, change.project_id)
    if project is None or not change.head_commit or not names:
        return {}
    listed = run_git(
        Path(project.root_path), "ls-tree", "-r", "-z", change.head_commit, "--", *names,
        check=False,
    )  # fmt: skip
    found = {}
    for row in listed.stdout.split("\0"):
        facts, _, name = row.partition("\t")
        if name and len(facts.split()) >= 3:
            found[name] = facts.split()[2]
    return found


# How a person calls it.
LABELS: dict[str, str] = {
    "correctness": "Facts",
    "completeness": "Complete",
    "instructions": "What you asked for",
    "consistency": "Files agree",
    "presentation": "Looks",
    "usability": "It works",
    "safety": "Safety",
}


AGREES = "a free model agrees"


def _state(item: Entry) -> str:
    """What may be said about it. "Confirmed" needs a measurement, or the words of a fact."""
    if item.result != "ok":
        return "wrong" if item.result == "not ok" else "open"
    if item.basis == "no claim":
        return "claims nothing"
    if item.confidence == "low":
        # Its author has said yes, and the same words stand in a file. That is more than nothing.
        return AGREES if item.basis == "stated" else "without proof"
    return "confirmed" if item.basis in {"measured", "stated"} else AGREES


_STATES = ("confirmed", AGREES, "without proof", "wrong", "open")
_NOT_CHECKED = {
    "correctness": "the facts",
    "completeness": "whether all of it is there",
    "instructions": "your instructions",
    "consistency": "whether files agree",
    "presentation": "how it looks",
    "usability": "whether it works",
    "safety": "safety",
}


def in_short(entries: list[Entry]) -> list[str]:
    """One line for each dimension, and one for what nobody has looked at."""
    lines = []
    for dimension in DIMENSIONS:
        mine = [item for item in entries if item.dimension == dimension and not item.minor]
        states = [_state(item) for item in mine]
        parts = [f"{states.count(state)} {state}" for state in _STATES if state in states]
        if parts:
            lines.append(f"{LABELS[dimension]}: {', '.join(parts)}")
    seen = {item.dimension for item in entries if not item.minor}
    never = [_NOT_CHECKED[name] for name in DIMENSIONS if name not in seen]
    if never:
        lines.append(f"Nobody has checked: {', '.join(never)}")
    # The person asked for these, and decides right now. "1 open" can mean anything.
    left = [_plain(item.what) for item in entries if item.what.startswith("Not measured: ")]
    lines += [f"{item}. Please check it yourself." for item in dict.fromkeys(left[:2])]
    if len(left) > 2:
        lines.append(f"Not measured: {len(left) - 2} more")
    return lines


def wrong_ones(entries: list[Entry]) -> str:
    """What is wrong, and who says so."""
    measured = sum(item.result == "not ok" and item.by == "program" for item in entries)
    said = sum(item.result == "not ok" and item.by != "program" for item in entries)
    parts = [
        f"{measured} {'point is' if measured == 1 else 'points are'} wrong" if measured else "",
        f"a free model says that {said} {'point is' if said == 1 else 'points are'} wrong"
        if said
        else "",
    ]
    return " and ".join(part for part in parts if part)


def _plain(text: str) -> str:
    """One line, without the sign that separates the facts beside it: a text could imitate them."""
    plain = re.sub(r"[\u00b7\u2022\u2219\u22c5]", "-", re.sub(r"[\u201c\u201d]", '"', text))
    return " ".join(plain.split())[:MAX_TEXT]


_BY = {
    "program": "AgentOS measured it",
    "another model": "another free model",
    "the author": "only the model that wrote it",
}


def readable(item: Entry) -> str:
    """One entry for a person. What stands in a file is in quotes, so that it is no fact here."""
    file, what = _plain(item.file), _plain(item.what)
    if what.startswith("Does the page tell a visitor every fact"):
        what = "It tells a visitor every fact that they need"
    if what.startswith("Is everything still there that the request wants"):
        what = "Everything that was asked for is in it"  # The question to the model is longer.
    if what.startswith(f"{file}: "):
        what = what.removeprefix(f"{file}: ")
    basis = {"stated": "the same words stand there", "inferred": "it follows from that"}
    facts = [
        _plain(item.why),
        f"source {_plain(item.source)}" if item.source else "",
        basis.get(item.basis, ""),
        f"{_BY[item.by]}{f' ({_plain(item.judge)})' if item.judge else ''}"
        if item.by != "nobody"
        else "",
    ]
    files = ", ".join([file, *map(_plain, item.also)]) if file else ""
    shown = f"{files}: \u201c{what}\u201d" if files else f"\u201c{what}\u201d"
    return f"{_state(item).upper()}: {shown}" + "".join(f" · {fact}" for fact in facts if fact)


def indented(line: str, width: int) -> str:
    """Longer than the window, a line goes on below its own words, not below its mark."""
    return textwrap.fill(line, max(40, width - 1), initial_indent="  ", subsequent_indent="      ")


def one_by_one(entries: list[Entry]) -> list[tuple[str, list[str]]]:
    """All of it, by dimension. What is wrong or open comes first."""
    order = {"not ok": 0, "open": 1, "ok": 2}
    found = []
    for name in DIMENSIONS:
        rows = sorted((e for e in entries if e.dimension == name), key=lambda e: order[e.result])
        if rows:
            found.append((LABELS[name], [readable(item) for item in rows]))
    return found


def _is_read(name: str) -> bool:
    return is_text(name) or PurePosixPath(name).suffix.lower() in {".csv", ".tsv"}


def not_read_together(names: list[str], why: str = "") -> Entry:
    """What a program can say about several files is little, and it is called that."""
    looked = (
        f"AgentOS compared {', '.join(KINDS.values())}. It cannot see swapped values, names and "
        "some other ways of writing a value"
    )
    why = f"{looked}{f', and {why}' if why else ''}"
    return Entry(
        dimension="consistency",
        file=names[0],
        also=names[1:],
        what="everything in these files fits together",
        result="open",
        why=f"nobody has read them together. {why}",
    )


def not_asked(questions: list[Question], texts: list[str], found: list[Entry]) -> list[Entry]:
    """What nobody was asked, because the look was skipped or a file may not be shown."""
    known = {(item.file, item.what) for item in found}
    left = [
        Entry(dimension="instructions", file=item.file, what=item.ask, result="open",
              why="nobody was asked")  # fmt: skip
        for item in questions
        if (item.file, item.ask) not in known
    ]
    read = {item.file for item in found if item.dimension == "completeness"}
    left += [
        Entry(dimension="completeness", file=name, what="everything that was asked for is in it",
              result="open", why="nobody was asked")  # fmt: skip
        for name in texts
        if name not in read
    ]
    return left


def too_short(name: str, lines: list[str]) -> Entry:
    """Headings and lines like "Always open." can claim something, too."""
    shown = "; ".join(lines[:4]) + (f"; and {len(lines) - 4} more" if len(lines) > 4 else "")
    return Entry(dimension="correctness", file=name, what=shown, result="open",
                 why="too short to be compared", minor=True)  # fmt: skip


def is_text(name: str) -> bool:
    return not is_code(name) and PurePosixPath(name).suffix.lower() in {".md", ".txt"}
