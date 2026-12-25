"""May a free model get this text? One answer for every door.

The names of private files were checked in one place and forgotten in another: a remark of the
person, the job in a plan, the last line of a crash or an old issue carried the same salary out.

A file stays here if its name sounds private and the person has not named it. What a plan says
releases nothing. A text stays here too if it repeats what stands in such a file.
"""

from __future__ import annotations

import csv
import io
import itertools
import os
import re
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy.orm import Session

from app.core.media import MEDIA_SUFFIXES
from app.database.models import Project, Task
from app.orchestration.agreement import SMALL_WORDS, plain_number
from app.orchestration.outcome import is_code
from app.orchestration.sentences import WORD
from app.security.file_policy import is_sensitive_name
from app.security.git import run_git
from app.services.earlier import asked_before, wish_of
from app.services.surroundings import (
    is_named,
    is_refused,
    project_files,
    says_how_it_is_built,
    sounds_private,
)

MAX_BYTES = 2_000_000
MAX_READ = 60
MAX_PIECES = 20_000
MAX_OPEN_BYTES = 3_000_000
_NOT_OURS = frozenset(
    "node_modules .venv venv site-packages dist build target vendor __pycache__ .git "
    ".agentos".split()
)
_A_FILE = re.compile(r"(?<![\w@])\.?\w[\w./-]*\.[A-Za-z]\w{0,7}\b|(?<!\w)\.env\b")
_TABLES = frozenset(".csv .tsv .xlsx .xls .ods .numbers".split())
_LONG_NUMBER = re.compile(r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?!\d)|\d[\d.,']*\d")
_THREE_EACH = re.compile(r"\d{3}(?:,\d{3})+")
_ONE_NUMBER = re.compile(r"\d{1,2}(?:,\d{3})(?:\.\d+)?|\d{1,3}(?:\.\d{3})*,\d{1,2}")
# "At most 150 words" is about the text, not about anybody.
_OF_THE_TEXT = re.compile(
    r"\d[\d.,]*[ \t]*-?(?:words?|characters?|letters?|lines?|pages?|seconds?|minutes?|pixels?|px|"
    r"items?|rows?|w\u00f6rter|worte|zeichen|zeilen|seiten?|sekunden|minuten|punkte|tokens?|bytes?|"
    r"[km]b)\b",
    re.I,
)
# "In 2026" says nothing. "Ana gets 2000" can.
_A_YEAR = re.compile(
    r"(?:\b(?:in|im|since|seit|from|year|jahr|until|bis|by|name)\s+|"
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december|"
    r"januar|februar|m\u00e4rz|mai|juni|juli|oktober|dezember)\s+(?:\d{1,2},?\s+)?|\()"
    r"((?:19|20)\d\d)\b(?![.,]?\d)",
    re.I,
)
_MAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# Such a word is enough by itself, whatever the files are called.
_STRONG = re.compile(
    r"diar(?:y|ies)|\bsalar(?:y|ies)|payroll|payslip|\bwages?\b|confidential|medical|\bpatients?\b|"
    r"passwords?|tagebuch|geh[a\u00e4]lt(?!en)|\bl[o\u00f6]hne?\b|vertraulich|passw[o\u00f6]rt|krankenakte",
    re.I,
)
_KIND = re.compile(
    r"diar|journal|salar|payroll|payslip|wage|privat|personal|confiden|secret|medical|health|\btax|"
    r"\bbank|invoice|contract|resume|\bcv\b|applica|customer|client|password|intern(?:al)?\b|"
    r"employee|patient|gehalt|geh\u00e4lt|gehaelt|lohn|l\u00f6hne|vertrau|geheim|tagebuch|passwort|"
    r"kunde|vertrag|vertr\u00e4g|rechnung|steuer|bewerb|mitarbeiter|gesundheit",
    re.I,
)


_CAPITAL = r"[A-Z\u00c4\u00d6\u00dc][\w'\u2019-]+"
# "The address of Jane Doe". At the beginning of a sentence every word has a capital.
_SOMEBODY = re.compile(rf"(?<=[a-z\u00e4\u00f6\u00fc\u00df,] ){_CAPITAL} {_CAPITAL}")
_NAMES = re.compile(rf"(?:\d+[a-z]? )?{_CAPITAL}(?: {_CAPITAL})+")


@dataclass
class _Kept:
    name: str
    unread: bool = False
    numbers: set[str] = field(default_factory=set)
    pieces: set[str] = field(default_factory=set)
    words: set[str] = field(default_factory=set)
    names: set[str] = field(default_factory=set)  # Words that always have a capital in it.
    pairs: dict[str, set[str]] = field(default_factory=dict)  # A number, and who stands beside it.


def _numbers(text: str) -> set[str]:
    """Numbers with three digits and more, without years and lengths."""
    text = _OF_THE_TEXT.sub(" ", _A_YEAR.sub(" ", text))
    hits = [re.sub(r"[ \u00a0\u202f]", "", hit) for hit in _LONG_NUMBER.findall(text)]
    # "[4250,3900]" in a script and "Ana,4250,12" in a table are several numbers and not one. Only
    # what is written like one ordinary number is not taken apart as well.
    hits += [
        part for hit in hits
        if "," in hit and (_ONE_NUMBER.fullmatch(hit) is None or _THREE_EACH.fullmatch(hit))
        for part in hit.split(",")
    ]  # fmt: skip
    return {plain_number(hit) for hit in hits if sum(map(str.isdigit, hit)) >= 3}


def _plain(text: str) -> str:
    return " ".join(text.casefold().split())


def _words(text: str) -> set[str]:
    return {w.casefold() for w in WORD.findall(text) if len(w) > 3 or (w.isupper() and len(w) > 1)}


def _names(text: str) -> set[str]:
    """Words that have a capital wherever they stand, such as those of people and streets."""
    words = [word for word in WORD.findall(text) if len(word) > 2]
    small = {word for word in words if word[0].islower()}
    return {w.casefold() for w in words if w[0].isupper() and w.casefold() not in small}


def _pieces(name: str, text: str) -> Iterator[str]:
    """What nobody writes twice by chance: whole lines, cells of a table, mail addresses."""
    yield from (_plain(hit) for hit in _MAIL.findall(text))
    for line in text.splitlines():
        plain = _plain(re.sub(r"^\s*(?:[-*+>#]|\d+[.)])\s+", "", line)).strip("|- ")
        if len(plain) >= 15 and len(plain.split()) >= 3:
            yield plain
    kind, cells = PurePosixPath(name).suffix.lower(), []
    if kind in {".csv", ".tsv"}:
        try:
            mark = "\t" if kind == ".tsv" else ";" if ";" in text[:500] else ","
            cells = [cell for row in csv.reader(io.StringIO(text), delimiter=mark) for cell in row]
        except csv.Error:
            cells = re.split(r"[,;\t\n]", text)
    elif kind in {".json", ".yaml", ".yml", ".ipynb", ".sql"}:
        cells = [a or b or c for a, b, c in
                 re.findall(r"\"([^\"\n]+)\"|'([^'\n]+)'|:[ \t]+([^\n\"'{\[]+)$", text, re.M)]
    else:
        cells = [cell for line in text.splitlines() if "|" in line for cell in line.split("|")]
        # "Jane Doe", "14 Elm St": two and more words with a capital, or a number before them.
        cells += _NAMES.findall(text)
    for cell in map(_plain, cells):
        # "Germany" stands in many files, "Jane Doe" and "14 Elm St" do not.
        if len(cell) >= 6 and len(cell.split()) >= 2 and any(ch.isalpha() for ch in cell):
            yield cell


def _read(root: Path, name: str) -> _Kept:
    """What stands in it. Only compared here, never shown, logged or kept."""
    kept = _Kept(name, unread=True)
    try:
        handle = os.open(root / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return kept
    with os.fdopen(handle, "rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            return kept
        data = file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return kept
    if data[:2] in {b"\xff\xfe", b"\xfe\xff"}:
        text = data.decode("utf-16", errors="replace")
    elif b"\0" in data or data[:5] in {b"%PDF-", b"{\\rtf"}:
        return kept
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")  # As Excel saves a table.
    kept.numbers, kept.words, kept.names = _numbers(text), _words(text), _names(text)
    kept.pieces = set(itertools.islice(_pieces(name, text), MAX_PIECES + 1))
    kept.unread = len(kept.pieces) > MAX_PIECES
    for line in text.splitlines()[:MAX_PIECES]:
        people = _names(line) & kept.names
        for number in _numbers(line) if people else ():
            kept.pairs.setdefault(number, set()).update(people)
    return kept


def _all_files(root: Path) -> list[str]:
    """What is tracked, and what is not except for packages. Without Git, what lies there."""
    listed = run_git(root, "ls-files", "-z", "--cached", check=False)
    if listed.returncode == 0:
        tracked = [name for name in listed.stdout.split("\0") if name]
        others = run_git(root, "ls-files", "-z", "--others", check=False).stdout.split("\0")
    else:
        tracked, others = [], []
        for folder, folders, names in os.walk(root):
            folders[:] = [name for name in folders if name not in _NOT_OURS]
            others += [os.path.relpath(os.path.join(folder, name), root) for name in names]
            if len(others) > 20_000:
                break
    ours = [n for n in others if n and _NOT_OURS.isdisjoint(PurePosixPath(n).parts)]
    return list(dict.fromkeys([*tracked, *ours]))


class PrivateFiles:
    """The files of a project that stay here, for one request of the person."""

    def __init__(self, words: str, *roots: Path) -> None:
        self.words = words
        self.roots = list(dict.fromkeys(roots))

    @classmethod
    def of(cls, db: Session, task: Task, root: Path | None = None) -> PrivateFiles:
        """For ``task``. Only what the person has asked for counts, now and for the same files."""
        top = task
        while "\nObjective:" not in top.description and top.parent_task_id:
            if (above := db.get(Task, top.parent_task_id)) is None:
                break
            top = above  # The job of a worker is in the words of a plan.
        project = db.get(Project, task.project_id)
        roots = [root] if root is not None else []
        if project is not None and project.root_path:
            roots.append(Path(project.root_path))
        return cls(f"{wish_of(top)}\n{asked_before(db, top)}", *roots)

    def stays(self, name: str) -> bool:
        secret = is_sensitive_name(name) and not is_named(name, self.words)
        private = sounds_private(name, self.words) and not says_how_it_is_built(name)
        # "Fix the sorting in table.py. Do not use orders.csv": in a task about code as well.
        return private or secret or is_refused(name, self.words)

    @cached_property
    def kept(self) -> list[_Kept]:
        found = []
        for root in self.roots:
            # Also what Git ignores: people ignore files because they are private.
            for name in _all_files(root):
                if self.stays(name):
                    found.append((root, name))
        read = [_read(root, name) for root, name in found[:MAX_READ]]
        return read + [_Kept(name, unread=True) for _root, name in found[MAX_READ:]]

    @cached_property
    def _known(self) -> tuple[set[str], set[str], str]:
        """What stands in files that may be shown, or was said by the person."""
        texts, left = [self.words], MAX_OPEN_BYTES
        # Not the copy that is worked in: there a senior can have written it down just now.
        for root in self.roots[-1:]:
            for name in project_files(root):
                path = root / name
                table = PurePosixPath(name).suffix.lower() in _TABLES
                if self.stays(name) or (table and not is_named(name, self.words)):
                    continue  # A table that nobody named can hold the same as a private one.
                if path.is_symlink() or not path.is_file():
                    continue
                if (size := path.stat().st_size) > min(left, 200_000):
                    continue
                left -= size
                texts.append(path.read_bytes().decode("utf-8", errors="ignore"))
        text = "\n".join(texts)
        return _numbers(text), _words(text), _plain(text)

    def in_work(self, text: str) -> str | None:
        """The private file that a text repeats, if somebody wrote it who could read all files.

        Such as the job in a plan, the output of a program, or a file as a senior left it.
        """
        if not self.kept or not text.strip():
            return None
        if (name := self.word_for_word(text)) is not None:
            return name
        numbers = _numbers(text)
        for item in self.kept:
            if is_named(item.name, text, refusals=False):
                return item.name
            # What stands in a file that nobody can read here cannot be ruled out. A database or a
            # key is in many projects and says nothing about a number.
            unread = item.unread and self._could_be_read(item.name)
            if (numbers if unread else numbers & item.numbers) - (
                self._known[0] if numbers else set()
            ):
                return item.name
        return None

    def _could_be_read(self, name: str) -> bool:
        """Whether somebody could have read out of it: a picture holds no salary."""
        kind = PurePosixPath(name).suffix.lower()
        return sounds_private(name, self.words) and (kind == ".pdf" or kind not in MEDIA_SUFFIXES)

    def in_output(self, text: str) -> str | None:
        """``in_work`` for what a program printed. It can quote any row, also from Excel."""
        for item in self.kept if text.strip() else []:
            if item.unread and self._could_be_read(item.name):
                return item.name
        return self.in_work(text)

    def in_remark(self, text: str, *, tables: bool = True) -> str | None:
        """The same for what a person says about a result. A remark releases nothing.

        In doubt a senior does the correction. That costs a turn and tells nobody anything.
        With ``tables``, for all but code, one that nobody has named before counts as well.
        """
        for name in map(str, _A_FILE.findall(text)):
            table = tables and PurePosixPath(name).suffix.lower() in _TABLES
            if not is_code(name) and (
                self.stays(name) or (table and not is_named(name, self.words))
            ):
                return name
        strong = {hit[0].casefold() for hit in _STRONG.finditer(text)}
        if strong and not any(word[:5] in self.words.casefold() for word in strong):
            return "something private"
        if not self.kept:
            return None
        if (name := self.in_work(text)) is not None:
            return name
        capital = {w.casefold() for w in WORD.findall(text) if len(w) > 2 and w[0].isupper()}
        words, kinds = _words(text), {hit[0][:5].casefold() for hit in _KIND.finditer(text)}
        for item in self.kept:
            same = kinds & {hit[0][:5].casefold() for hit in _KIND.finditer(item.name)}
            if item.unread:
                # Without a number, a name or its kind, it is most likely about the text.
                told = same or _numbers(text) - self._known[0] or _SOMEBODY.search(text)
                if told and self._could_be_read(item.name):
                    return item.name
                continue
            # "Ana is pregnant" has no number, but a name that stands in no other file.
            rare = (words & item.words) | (capital & item.names)
            if rare and (len(rare - self._known[1]) >= 2 or (capital & rare & item.names)
                         - self._known[1]):  # fmt: skip
                return item.name
        return None

    def word_for_word(self, text: str) -> str | None:
        """The last look before anything leaves: a line, a cell, or a name with its number."""
        plain = _plain(text) if any(item.pieces for item in self.kept) else ""
        for item in self.kept if plain else []:
            for piece in item.pieces:
                if piece in plain and piece not in self._known[2]:
                    return item.name
        # "Ana,3500" is too short for a line. Both together are what the file says.
        numbers = _numbers(text) if any(item.pairs for item in self.kept) else set()
        for item in self.kept if numbers else []:
            for number in numbers & item.pairs.keys() - self._known[0]:
                if any(re.search(rf"(?<!\w){re.escape(who)}(?!\w)", text, re.I)
                       for who in item.pairs[number]):  # fmt: skip
                    return item.name
        return None

    def in_packet(self, packet: Any) -> str | None:
        """``word_for_word`` for everything that a request to a model holds."""
        return self.word_for_word("\n".join(_strings(packet))) if self.kept else None


def carries(remark: str, before: str, after: str) -> bool:
    """Whether a file has taken over anything of a remark: a word or a number that is new in it."""

    def told(text: str) -> set[str]:
        words = {word.casefold() for word in WORD.findall(text)} - SMALL_WORDS
        return words | {plain_number(hit) for hit in re.findall(r"\d[\d.,']*", text)}

    return bool((told(after) - told(before)) & told(remark))


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)
