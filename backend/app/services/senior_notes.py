"""What a senior notes in its review, so that others do the writing.

Two fifths of what a review cost was text that the senior wrote itself, and a written word costs
five times as much as one that is read. Here it only says where something is wrong, why, and what
has to come out. A short exact wording AgentOS puts in by itself, and a free model repairs the rest,
file by file.

A note is the text of a model. It is taken apart and compared with the files, and never obeyed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path, PurePosixPath
from typing import Any
from unicodedata import normalize

from pydantic import BaseModel, ConfigDict

from app.delegation.patch import Edit, PatchProposal, new_contents
from app.orchestration.outcome import CODE_SUFFIXES, _inside
from app.services.security_flag import answered
from app.services.surroundings import text_of

MAX_PUT = 200
_LONGEST_OPEN = 300  # Characters of one thing that stays open. A person reads it.

NOTES_REQUEST = (
    "You review, and others write. That your folder is read-only is meant so: after you, each file "
    "is repaired by somebody who sees only this file and your notes about it, and then you see "
    "what changed. First say in a few sentences for the person how good the result is and what "
    "has to be put right. Then end with one JSON object after a line that says NOTES:\n"
    'NOTES:\n{"notes": [{"path": "", "line": "", "wrong": "", "right": "", "put": ""}], '
    '"still_wrong": []}\n'
    "Name each fault once, with the file where it has to be repaired. line: the one line that it "
    "is about, whole and copied exactly, or empty if something is missing. wrong: what is wrong "
    "there, and why. right: what has to come out, so precise that somebody who has read nothing "
    "else gets it right: the names, the values, the rule of the person. Write no code beyond a few "
    "words. put: the right text for exactly this line, only if this one line is all that has to "
    f"change and the text has at most {MAX_PUT} characters, else empty. To take a line out, leave "
    "put empty and say so in right. You can also name a file that does not exist yet. Matters of "
    "taste are no faults. If nothing has to change, give an empty list. still_wrong: what is wrong "
    "and no change of these files can put right, else empty."
)
SECOND_LOOK = (
    "Others have worked on your notes. Here is only what changed since you looked, all else is as "
    "you know it. Check for each of your notes whether it is settled, and whether the changes "
    "broke something else. Do not bring up new matters of taste. Answer in the same form as "
    "before: a few sentences for the person about the result as it is now, then the line NOTES: "
    "and the JSON object, with only what is still wrong, or an empty list if nothing is. Name the "
    "files as before, and copy a line without the + in front of it."
)


class Note(BaseModel):
    model_config = ConfigDict(extra="ignore")

    path: str
    line: str = ""
    wrong: str
    right: str = ""
    put: str | None = None


# -- reading the answer ----------------------------------------------------------------------------

# A program can have notes of its own, and "notes: []" is a line of code. So the mark counts as it
# was asked for, in capitals at the beginning of a line, and before no bare empty list. Any other
# mark needs an object in the right form.
_LINE = r"(?:\A|(?<=\n))[ \t#>*_`\d.)-]{0,12}"
_FENCE = r"(?:`{3,8}\w*\s*+)?"
_FORM = r"(?=(?:\[\s*+)?\{\s*+\"(?i:notes|edits|still_wrong|path|file|line|wrong|old_text)\"\s*+:)"
_IN_WORDS = rf"[*_`]*[ \t]*:[^\n{{\[]{{0,80}}\s*+{_FENCE}{_FORM}"
_MARK = re.compile(
    rf"{_LINE}(?:NOTES|EDITS)(?:[*_`]*[ \t]*:[*_`\s]*{_FENCE}"
    rf"(?=\{{\s*+(?:[\"}}]|\Z)|\[\s*+(?:[{{\"]|\Z))|{_IN_WORDS})"
)
_LOOSE_MARK = re.compile(rf"\b(?i:NOTES|EDITS){_IN_WORDS}")
# Another object further down, with or without a mark of its own.
_ANOTHER = re.compile(
    rf"{_MARK.pattern}|{_LINE}{_FENCE}{_FORM}"
    r"|(?=\{\s*+\"(?:notes|edits)\"\s*+:\s*+\[\s*+\{\s*+\"(?:path|file)\")"
)
_BEFORE_THE_MARK = re.compile(r"(?:\A|(?<=\n))[ \t#>*_`\d.)-]+\Z")
_AFTER_THE_OBJECT = re.compile(r"\A[\s}\]]*(?:`{3,}[ \t]*(?=\n|\Z))?[\s}\]]*")
_READER = json.JSONDecoder(strict=False)
_ESCAPE = re.compile(r'\\(?:(["\\/bfnrt]|u[0-9a-fA-F]{4})|)')
_LIST = re.compile(r'\s*\{\s*"(notes|edits)"\s*:\s*\[|\s*\[', re.I)
_NEXT = re.compile(r'[\s,}]*(?=[{"])')
_CLOSED = re.compile(r"[\s,}]*\]")
# What stands behind a bracket that was closed too early, or a second object right after the first.
_GOES_ON = re.compile(
    r"[\s,}\]]*+(?:`{3,8}\w*[\s,}\]]*+){0,2}"
    r'(?:"(notes|edits|still_wrong)"\s*:\s*|(?=\{\s*(?:"|\Z)|\[\s*\{))',
    re.I,
)
_MORE = re.compile(r'[\s}\]]*+(?:,\s*+(?:["{]|\Z)|"\w+"\s*:)')
_NAMES_MORE = re.compile(r'"still_wrong"\s*:')
_ENDS_HERE = re.compile(r"[\s}\]`.]*?(?:\n|\Z)|[\s}\]`.*_]*security\b", re.I)
_NOTHING = re.compile(r"\W*(?:none|nothing|no|n/?a)?\W*", re.I)
_LEFT_OUT = re.compile(r"\s*(?:none|null|n/a|empty|-)?\s*", re.I)
# "delete", "(remove this line)" or "unchanged" is about the line. It is no text for the file.
_ABOUT_THE_LINE = re.compile(
    r"[\W_]*(?:(?:the|this|whole|line|is|to|be|please)\s+)*"
    r"(?:delet\w*|remov\w*|omit\w*|drop(?:ped)?|cut|unchanged|no changes?|as (?:it )?is|empty|"
    r"blank|nothing|none|(?:take|taken|leave|left)\s+(?:(?:the|this|whole|line|it)\s+)*out)"
    r"(?:\s+(?:the|this|that|it|whole|entire|lines?|row|sentence|here|please))*[\W_]*",
    re.I,
)
_CHECKED = (".py", ".json", ".toml")  # Files that syntax_problem reads.
_TEXT_SUFFIXES = CODE_SUFFIXES | frozenset(
    ".md .txt .rst .csv .tsv .json .toml .yaml .yml .ini .cfg .html .css .xml .svg .srt".split()
)
# "app/a.py:12: the sum is wrong", or "app/a.py has no docstring".
_BEGINS = re.compile(
    r"[\s*`\"'-]*((?:[\w.@+-]+/)*(?:[\w.@+-]*\.[A-Za-z]\w*|Makefile|Dockerfile|LICENSE))"
    r"(?::\d+)?[*`\"']*(?:(?:\s*[:,\u2013\u2014]|\s+-(?=\s))\s*(\S.*)|\s+\S)",
    re.S,
)
_LINE_NUMBER = re.compile(r"(?::\d+(?:[:-]\d+)?|#L\d+(?:-L?\d+)?)\Z")
# The keys that were asked for, those of the older form, and what agents write instead.
_LISTS = ("notes", "edits")
_ASKED = (*_LISTS, "still_wrong")
_FILES = ("path", "file", "filename", "file_path")
_LINES = ("line", "old_text")
_WRONG = ("wrong", "what", "problem", "issue", "fault", "error", "description", "why", "reason")
_RIGHT = ("right", "fix", "solution", "expected", "suggestion")
_KNOWN = frozenset({*_FILES, *_LINES, *_WRONG, *_RIGHT, "put", "new_text", "add_to_end"})


def split_notes(said: str) -> tuple[str, list[Note] | None, list[str]]:
    """The words for the person, the notes, and what is wrong and nobody can put right.

    The notes are ``None`` if there is no such object. A complaint that names no file, or not what
    is wrong, is no work for anybody. It stays open instead of getting lost.
    """
    words, parts = _object(said)
    try:
        notes, still = _sorted(parts)
        beside = [  # Such as "security", that belongs below the object.
            f"{key}: {_said(value)}"
            for part in parts
            for key, value in part.items()
            if key not in _ASKED and isinstance(value, str) and value.strip()
        ]
        words = _together([words, *beside])
    except RecursionError:  # Lists in lists, thousands of them. Nobody can read that.
        return words, None, []
    if not words and notes is not None:
        right = not notes and not still
        words = "The result is right as it is." if right else "Something has to be put right."
    return words, notes, still


def _sorted(parts: list[dict[str, Any]]) -> tuple[list[Note] | None, list[str]]:
    """What somebody can work on, and what stays open."""
    still = [_said(item) for part in parts for item in _listed(part.get("still_wrong"))]
    still += [  # A list under a name of its own, such as "missing", is a complaint as well.
        f"{key}: {text}"
        for part in parts
        for key, value in part.items()
        if key not in _ASKED and isinstance(value, list | dict) and (text := _said(value))
    ]
    given = [part[key] for part in parts for key in _LISTS if part.get(key) is not None]
    notes: list[Note] = []
    path = ""
    for item in _each(given):
        if not isinstance(item, dict | str):
            return None, []
        note = _note(item, path)
        path = note.path  # Several notes about one file: agents name it once.
        if not (note.wrong or note.right or note.put):
            # The empty form, or a text that is replaced by itself. All else is a complaint.
            if isinstance(item, dict) and _first(item, *_FILES, *_LINES) and not _repeats(item):
                what = note.line or "named, but not what is wrong there"
                still.append(f"{note.path}: {what}".strip(": "))
        elif not note.path:
            still.append(" ".join(text for text in (note.line, note.wrong, note.right) if text))
        elif note not in notes:
            notes.append(note)
    still = [" ".join(text.split())[:_LONGEST_OPEN] for text in still]
    still = [text for text in dict.fromkeys(still) if not _NOTHING.fullmatch(text)]
    return notes if given else None, still


def _each(given: Any, path: str = "") -> Iterator[Any]:
    """Each note for itself. Some sort them by file, as a list below its name or inside a note."""
    if isinstance(given, list):
        for item in given:
            yield from _each(item, path)
        return
    if isinstance(given, str) and path:
        given = {"wrong": given}
    if not isinstance(given, dict):
        yield given
        return
    note = {str(key).strip().lower(): value for key, value in given.items()}
    if note and not note.keys() & {*_KNOWN, *_LISTS} and all(re.search(r"[./]", n) for n in given):
        for name, value in given.items():
            yield from _each(value, name)
        return
    if path and not _first(note, *_FILES):
        note["path"] = path
    inner = [note.pop(key) for key in _LISTS if isinstance(note.get(key), list | dict)]
    if not inner or any(_said(value) for key, value in note.items() if key not in _FILES):
        yield note
    for value in inner:
        yield from _each(value, _first(note, *_FILES))


def _object(said: str) -> tuple[str, list[dict[str, Any]]]:
    """The words around the answer, and all of its objects. None of them if one cannot be read.

    Some answer with one object for each part. What only one of them names must not get lost.
    """
    words: list[str] = []
    parts: list[dict[str, Any]] = []
    mark, rest = _start(said), said
    while mark is not None:
        words.append(_opened(rest[: mark.start()]))
        found, rest = _decoded(rest[mark.end() :])
        if found is None:
            # What cannot be read is not shown either, and nothing inside it is an answer. But a
            # warning is not lost with it.
            words += [line for line in rest.split("\n") if answered(line)]
            return _together(words), []
        parts += found
        rest = _AFTER_THE_OBJECT.sub("", rest, count=1)
        mark = _ANOTHER.search(rest)
    return _together([*words, rest]), parts


def _together(words: list[str]) -> str:
    return "\n\n".join(text.strip() for text in words if text.strip())


def _start(said: str) -> re.Match[str] | None:
    """Where the answer begins. A mark inside a sentence counts only if there is no clear one."""
    if (clear := _MARK.search(said)) is not None:
        return clear
    for mark in _LOOSE_MARK.finditer(said):
        found, rest = _decoded(said[mark.end() :])
        if found is None or any(part.get(key) for part in found for key in _ASKED):
            return mark
        # An empty one says that all is right. Quoted from a file it says nothing.
        before = said[: mark.start()].rstrip(" \t#>*_`-")
        if (not before or before[-1] in "\n.!?") and _ENDS_HERE.match(rest):
            return mark
    return None


def _opened(words: str) -> str:
    """The words without what was opened for the object: its fence, or a mark in bold."""
    words = _BEFORE_THE_MARK.sub("", words)
    if len(re.findall(r"^[ \t]*`{3,}", words, re.M)) % 2:
        words = re.sub(r"(?:\A|\n)[ \t]*`{3,}\w*\s*\Z", "", words)
    return words


def _decoded(text: str) -> tuple[list[dict[str, Any]] | None, str]:
    """All that is named at the beginning of this text, and what follows it."""
    # The \d of a pattern is no JSON, and a line of code is copied with it.
    repaired = _ESCAPE.sub(lambda found: found[0] if found[1] else r"\\", text)
    for tried in dict.fromkeys((text, repaired)):
        for read in (_whole, _one_by_one):
            with suppress(ValueError, RecursionError):
                parts, end = _to_its_end(tried, *read(tried))
                return parts, tried[end:]
    return None, text


def _to_its_end(text: str, raw: Any, end: int) -> tuple[list[dict[str, Any]], int]:
    """Also what stands behind a bracket that was closed too early, or in one more object."""
    parts = [_part(raw)]
    while (more := _GOES_ON.match(text, end)) is not None:
        raw, end = _READER.raw_decode(text, more.end())
        parts.append({more[1].lower(): raw} if more[1] else _part(raw))
    another = _ANOTHER.search(text, end)
    if _MORE.match(text, end) or _NAMES_MORE.search(
        text, end, another.start() if another is not None else len(text)
    ):
        raise ValueError("It names something that cannot be read.")
    return parts, end


def _part(raw: Any) -> dict[str, Any]:
    """An object with its lists, also if it is only a list, or only a note."""
    if isinstance(raw, list):
        return {"notes": raw}
    if isinstance(raw, dict):
        part = {str(key).strip().lower(): value for key, value in raw.items()}
        if part.keys() & {*_ASKED} and not part.keys() & {*_FILES}:
            return part
        if part.keys() & _KNOWN:
            return {"notes": [raw]}
    raise ValueError("This is no answer.")


def _whole(text: str) -> tuple[Any, int]:
    return _READER.raw_decode(text)


def _one_by_one(text: str) -> tuple[dict[str, Any], int]:
    """The notes of an object with a bracket too many or a comma at the end.

    A second answer would cost as much as the first, and each note is complete in itself. An answer
    that was cut off is refused: nobody knows what else was wrong.
    """
    listed = _LIST.match(text)
    if listed is None:
        raise ValueError("There is no list.")
    items, at = [], listed.end()
    while (following := _NEXT.match(text, at)) is not None:
        item, at = _READER.raw_decode(text, following.end())
        items.append(item)
    closed = _CLOSED.match(text, at)
    if not items or closed is None:
        raise ValueError("The list has no end.")
    return {listed[1] or "notes": items}, closed.end()


def _listed(given: object) -> list[Any]:
    """One note instead of a list of one means the same."""
    if given is None:
        return []
    return given if isinstance(given, list) else [given]


def _said(value: object) -> str:
    """The text of a value. Some give several lines as a list, or a number of a line."""
    if value is None:
        return ""
    if isinstance(value, dict | list):
        parts = value.values() if isinstance(value, dict) else value
        return ("\n" if isinstance(value, list) else ": ").join(filter(None, map(_said, parts)))
    # The \b of a pattern that was not written twice. Nobody means the control character.
    text = str(value).replace("\x08", r"\b").replace("\x0c", r"\f").strip("\n")
    # Half of an emoji is no character, and no file can be written with it.
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _first(item: dict[str, Any], *keys: str) -> str:
    """The first of these that says something. "none" stands for a field that is left empty."""
    found = (_said(item.get(key)) for key in keys)
    return next((text for text in found if not _LEFT_OUT.fullmatch(text)), "")


def _repeats(item: dict[str, Any]) -> bool:
    """Whether the new text is the old one, so that nothing has to be done."""
    line = _first(item, *_LINES)
    return bool(line) and _same(_first(item, "put", "new_text"), line)


def _same(one: str, other: str) -> bool:
    return one.strip("\n").rstrip() == other.strip("\n").rstrip()


def _path(said: str) -> str:
    """A path as it was meant: agents add a line number, quotes, or a dot in front."""
    name = _LINE_NUMBER.sub("", said.strip().strip("`'\"*").strip())
    return PurePosixPath(name).as_posix() if name else ""


def _note(item: dict[str, Any] | str, path: str) -> Note:
    """A note in the form that was asked for, as a sentence, or as an edit of the older form."""
    if isinstance(item, str):
        item = _said(item)
        found = _BEGINS.match(item)
        # "json.dumps: sorts the keys" does not begin with a file.
        if found and ("/" in found[1] or PurePosixPath(found[1]).suffix in {"", *_TEXT_SUFFIXES}):
            path, item = _path(found[1]), found[2] or item
        return Note(path=path, wrong=item.strip())
    path = _path(_first(item, *_FILES)) or path
    line, new = _first(item, *_LINES), _said(item.get("new_text"))
    # Whatever else it says may be the reason, under a name that nobody asked for.
    others = [
        f"{key}: {text}"
        for key, value in item.items()
        if key not in _KNOWN
        and isinstance(value, str | list | dict)
        and (text := _first(item, key))
    ]
    wrong = "\n".join(filter(None, [*(_said(item.get(key)) for key in _WRONG), *others])).strip()
    right = "\n".join(filter(None, (_said(item.get(key)) for key in _RIGHT))).rstrip()
    put = _first(item, "put") or None
    if put is None and "new_text" in item and not _same(new, line):
        if not new.strip():
            right = right or "Take this out."
        elif line and len(new) <= MAX_PUT:
            put = new
        elif line:
            right = f"{right}\n{new}".strip("\n")
        else:
            whole = "Add this to the end:" if item.get("add_to_end") else "The whole file is:"
            right = f"{right}\n{whole}\n{new}".strip("\n")
    if put is not None and line and _same(put, line):
        put = None
    return Note(path=path, line=line, wrong=wrong, right=right, put=put)


# -- what AgentOS does by itself -------------------------------------------------------------------


def put_in(root: Path, notes: list[Note]) -> tuple[list[Edit], list[Note]]:
    """The files with the exact words of the senior in them, and the notes for a free model.

    Only a whole line that is there once is exchanged. There were rules for parts of a line and for
    several lines first, and a review broke them six times. A free model costs nothing.
    """
    notes = _by_one_name(root, notes)
    edits: list[Edit] = []
    left: list[Note] = []
    for name in dict.fromkeys(note.path for note in notes):
        text = _text(root, name)
        mine = [_as_in_the_file(text, note) for note in notes if note.path == name]
        rows = (text or "").split("\n")
        wanted: dict[int, set[str]] = {}
        for note in mine:
            if (row := _row(rows, note)) is not None:
                wanted.setdefault(row, set()).add((note.put or "").strip())
        done = []
        for note in mine:
            row = _row(rows, note)
            # Two notes about one line belong together, and one model gets both.
            if row is None or len(wanted[row]) > 1 or (put := _exact(rows[row], note)) is None:
                continue
            done.append((note, row, put))
        for _, row, put in done:
            rows[row] = put
        if done:
            edit = Edit(path=name, old_text=text or "", new_text="\n".join(rows))
            try:
                new_contents(root, PatchProposal(edits=[edit]))
                edits.append(edit)
            except (ValueError, OSError):
                done = []
        used = [note for note, _, _ in done]
        left += [_for_a_model(note) for note in mine if note not in used]
    return edits, left


def _row(rows: list[str], note: Note) -> int | None:
    """The line that a note is about, if it is there exactly once. A bare number is no text."""
    words = note.line.strip()
    if not words or words.isdigit():
        return None
    places = [number for number, row in enumerate(rows) if row.strip() == words]
    return places[0] if len(places) == 1 else None


def _exact(row: str, note: Note) -> str | None:
    """The new line, as far to the right as the old one. ``None`` if somebody has to think."""
    given = (note.put or "").strip("\n")
    old, put = row.strip(), given.strip()
    if _blank(given) not in ("", _blank(row)):
        return None  # The indentation can be what was wrong, and in Python it means something.
    if not put or put == old or "\n" in put or len(put) > MAX_PUT:
        return None
    # It was shortened, and in Python three dots are even valid code. Or a character is broken.
    if any(sign in put and sign not in old for sign in ("...", "\u2026", "\ufffd", "```")):
        return None
    if _ABOUT_THE_LINE.fullmatch(put) or _marked(old, put):
        return None
    if len(put) * 2 < len(old):
        return None  # Perhaps only one sentence of a paragraph. The others would be lost.
    return _blank(row) + put + row[len(row.rstrip()) :]


def _blank(row: str) -> str:
    return row[: len(row) - len(row.lstrip())]


def _by_one_name(root: Path, notes: list[Note]) -> list[Note]:
    """Each file under one name. A Mac finds App/a.py and app/a.py in the same place."""
    names: dict[object, str] = {}
    same = []
    for note in notes:
        name = PurePosixPath(note.path).as_posix()
        if _inside(name):
            place: object = name
            with suppress(OSError):  # It may be new.
                found = (root / name).lstat()
                place = (found.st_dev, found.st_ino, normalize("NFC", name).casefold())
            note = note.model_copy(update={"path": names.setdefault(place, name)})
        same.append(note)
    return same


def _text(root: Path, name: str) -> str | None:
    with suppress(OSError, ValueError):  # A model can write a name that no file can have.
        return text_of(root, name)
    return None


def _as_in_the_file(text: str | None, note: Note) -> Note:
    """Without what was copied along with a line: the marks of a quote, or the plus of a diff."""
    line = note.line.strip()
    if text is None or line in text:
        return note
    for form in (r"`(.+)`", r"\+(.+)"):
        found = re.fullmatch(form, line)
        if found is not None and found[1].strip() and found[1].strip() in text:
            same = re.fullmatch(form, (note.put or "").strip())
            put = same[1] if same is not None else note.put
            return note.model_copy(update={"line": found[1], "put": put})
    return note


def _marked(words: str, put: str) -> bool:
    """Whether the new text stands in quotes, or behind the plus of a diff, and the old one not."""
    first = put[0]
    if first == "+":
        return words[0] != "+"
    quoted = first in "`\"'" and len(put) > 1 and put[-1] == first
    return quoted and not (words[0] == words[-1] == first)


# -- what a free model gets ------------------------------------------------------------------------


def _for_a_model(note: Note) -> Note:
    """The same note, with a wording that could not be put in as a part of what is right."""
    put = (note.put or "").strip("\n").rstrip()
    if not put.strip() or _same(put, note.line) or put.strip() in note.right:
        return note.model_copy(update={"put": None})
    right = f"{note.right.rstrip()}\n{_told('It has to read', put)}" if note.right.strip() else put
    if _ABOUT_THE_LINE.fullmatch(put):
        right += "\nIf that says what to do with the line, do it and do not write these words."
    return note.model_copy(update={"right": right, "put": None})


def _told(label: str, text: str) -> str:
    """Several lines, and an indentation, stay as they are. In Python they mean something."""
    text = text.strip("\n").rstrip()
    gap = "\n" if "\n" in text or text[:1].isspace() else " "
    return f"{label}:{gap}{text}"


def points_by_file(notes: list[Note]) -> dict[str, list[str]]:
    """One point for each note, for the free model that repairs this file and sees nothing else."""
    points: dict[str, list[str]] = {}
    for note in map(_for_a_model, notes):
        line = note.line.strip("\n")
        where = "These lines"
        if "\n" not in line.strip():
            line = line.strip()
            where = "Line number" if line.isdigit() else "The line"
        said = [
            _told(label, text)
            for label, text in (
                (where, line),
                ("What is wrong", note.wrong.strip()),
                ("What has to come out", note.right),
            )
            if text.strip()
        ]
        if said:
            points.setdefault(note.path, []).append("\n".join(said))
    return points


def foreign(notes: list[Note], allowed: Callable[[str], bool]) -> list[Note]:
    """The notes about files that this step may not change, whatever a pattern would let through."""

    def may(name: str) -> bool:
        with suppress(OSError, ValueError):  # Such as a name that is too long for a file.
            return _inside(name) and allowed(name)
        return False

    return [note for note in notes if not may(note.path)]
