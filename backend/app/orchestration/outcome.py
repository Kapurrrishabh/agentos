"""What the result of a task has to be, whatever kind of work it is.

A post, a table, a video and a program have one thing in common: the person said some things
about them that a program can check. A senior names these conditions in its plan, or a free model
reads them out of the request. AgentOS then measures them itself, so nobody has to be believed.
"""

from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.media import MEDIA_SUFFIXES, READABLE, Media, read_media
from app.security.file_policy import is_sensitive_name, steers

MAX_CONDITIONS = 40
MAX_TEXT_BYTES = 20_000_000
MAX_PROGRAMS = 6
WORDS_PER_MINUTE = 150

# Every rule with the kind of value it takes, and how it is said to a person.
RULES: dict[str, tuple[str, str]] = {
    "exists": ("none", "is there"),
    "min_words": ("number", "at least {value} words"),
    "max_words": ("number", "at most {value} words"),
    "min_characters": ("number", "at least {value} characters"),
    "max_characters": ("number", "at most {value} characters"),
    "min_items": ("number", "at least {value} list entries"),
    "max_items": ("number", "at most {value} list entries"),
    "min_spoken_seconds": ("number", "at least {value} seconds when spoken"),
    "max_spoken_seconds": ("number", "at most {value} seconds when spoken"),
    "contains": ("texts", "contains {value}"),
    "not_contains": ("texts", "does not contain {value}"),
    "starts_with": ("text", "starts with {value}"),
    "ends_with": ("text", "ends with {value}"),
    "alphabet": ("text", "is written in {value} letters"),
    "valid_json": ("none", "is valid JSON"),
    "columns": ("texts", "has exactly the columns {value}"),
    "min_rows": ("number", "at least {value} rows"),
    "max_rows": ("number", "at most {value} rows"),
    "opens": ("none", "opens as the kind of file that its name says"),
    "min_seconds": ("number", "at least {value} seconds long"),
    "max_seconds": ("number", "at most {value} seconds long"),
    "width": ("number", "{value} pixels wide"),
    "height": ("number", "{value} pixels high"),
    "has_sound": ("none", "has sound"),
    "has_video": ("none", "has a picture"),
    "has_subtitles": ("none", "has a subtitle track"),
    "max_megabytes": ("number", "at most {value} MB"),
}
CODE_SUFFIXES = frozenset(
    ".py .js .jsx .mjs .cjs .ts .tsx .go .rs .rb .java .kt .swift .c .h .cc .cpp .hpp .cs .php "
    ".scala .r .jl .pl .zig .hs .clj .proto .ipynb .tf .hcl .ex .exs .lua .sh .bash .zsh .sql "
    ".vue .svelte .dart .m .mm .bat .ps1".split()
)


class Condition(BaseModel):
    model_config = ConfigDict(extra="ignore")

    file: str = Field(min_length=1, max_length=300)
    rule: str
    value: Any = None
    # The words of the person that ask for it.
    because: str = Field(default="", max_length=600)

    def __str__(self) -> str:
        value = self.value
        if isinstance(value, list):
            value = ", ".join(f"'{item}'" for item in value)
        elif isinstance(value, str):
            value = f"'{value}'"
        elif isinstance(value, float) and value == int(value):
            value = int(value)
        return f"{self.file}: {RULES[self.rule][1].format(value=value)}"


class Program(BaseModel):
    """One program that has to run to make the result, such as a script that cuts a video."""

    model_config = ConfigDict(extra="ignore")

    argv: list[str] = Field(min_length=1, max_length=60)
    needs: list[str] = Field(default_factory=list, max_length=40)
    creates: list[str] = Field(default_factory=list, max_length=40)
    why: str = Field(default="", max_length=400)

    def __str__(self) -> str:
        made = f" → {', '.join(self.creates)}" if self.creates else ""
        return " ".join(self.argv) + made


class Outcome(BaseModel):
    model_config = ConfigDict(extra="ignore")

    conditions: list[Condition] = Field(default_factory=list)
    programs: list[Program] = Field(default_factory=list)


@dataclass(frozen=True)
class Finding:
    condition: Condition
    # ``None``: it could not be measured here, which is said and never counted as passed.
    met: bool | None
    found: str

    def __str__(self) -> str:
        state = {True: "ok", False: "NOT MET", None: "not measured"}[self.met]
        return f"{self.condition} - {state}" + (f" ({self.found})" if self.found else "")


# -- reading conditions ------------------------------------------------------------------------


def sound_condition(raw: object) -> Condition | None:
    """A condition as a model wrote it, or ``None`` if it cannot be measured as it is."""
    try:
        condition = Condition.model_validate(raw)
    except ValidationError:
        return None
    if condition.rule not in RULES or not _inside(condition.file):
        return None
    if condition.rule in {"min_seconds", "max_seconds"} and not is_media(condition.file):
        # "A 60 second script" is about how long it takes to say it.
        spoken = condition.rule.replace("_", "_spoken_")
        condition = condition.model_copy(update={"rule": spoken})
    if condition.rule == "opens" and not is_media(condition.file):
        return None  # "Open with a question" is about the first line of a text.
    kind, value = RULES[condition.rule][0], condition.value
    if kind == "none":
        # "has_sound": false asks for the opposite, which no rule here can say.
        return None if value is False else condition.model_copy(update={"value": None})
    if kind == "number":
        if isinstance(value, str) and re.fullmatch(r"\s*\d+(?:\.\d+)?\s*", value):
            value = float(value)
        if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
            return None
        if value == 0:
            return None  # An empty field that was copied from an example, no wish of anybody.
        return condition.model_copy(update={"value": value})
    if kind == "texts":
        value = [value] if isinstance(value, str) else value
        if not isinstance(value, list) or not value or len(value) > 40:
            return None
        if not all(isinstance(item, str) and 0 < len(item.strip()) <= 300 for item in value):
            return None
        return condition.model_copy(update={"value": value})
    if not isinstance(value, str) or not 0 < len(value.strip()) <= 300:
        return None
    return condition


def sound_program(raw: object) -> Program | None:
    try:
        program = Program.model_validate(raw)
    except ValidationError:
        return None
    names = [*program.needs, *program.creates]
    fits = all(_inside(name) for name in names) and all(
        item and len(item) <= 2000 and item.isprintable() for item in program.argv
    )
    return program if fits and not any(map(_steers_tools, program.creates)) else None


_INTERPRETER = re.compile(r"(?:python|node|bash|sh|zsh|ruby|perl|rscript)[\d.]*", re.I)


def script_of(argv: list[str]) -> str | None:
    """The file that a command starts. Everything after it is only read by it."""
    program = argv[0]
    if _INTERPRETER.fullmatch(PurePosixPath(program).name):
        for part in argv[1:]:
            if not part.startswith("-"):
                return PurePosixPath(part).as_posix()
            if part not in {"-u", "-B", "-I", "-s", "-S", "-E", "-O", "-OO", "-q"}:
                return None  # Such as -c and -m: then no file is started.
        return None
    return PurePosixPath(program).as_posix()


def _steers_tools(name: str) -> bool:
    """Hidden files, and those that tell other tools or agents what to do, are no result."""

    hidden = any(part.startswith(".") for part in PurePosixPath(name).parts)
    return hidden or steers(name) or is_sensitive_name(name)


def _inside(name: str) -> bool:
    path = PurePosixPath(name)
    return bool(path.parts) and not (
        path.is_absolute() or ".." in path.parts or not name.isprintable()
    )


def read_block(plan: str, label: str) -> tuple[list[object], int, int]:
    """The JSON list after the last line ``label:``, with where its block starts and ends."""
    marks = list(re.finditer(rf"^\W*{label}\W*:", plan, re.M))
    start = plan.find("[", marks[-1].start()) if marks else -1
    if start < 0:
        return [], -1, -1
    try:
        raw, end = json.JSONDecoder(strict=False).raw_decode(plan, start)
    except ValueError:
        return [], -1, -1
    return (raw, marks[-1].start(), end) if isinstance(raw, list) else ([], -1, -1)


def read_outcome(plan: str) -> Outcome:
    """The conditions and programs that a plan names. What cannot be used is left out."""
    conditions = [sound_condition(item) for item in read_block(plan, "CHECKS")[0]]
    programs = [sound_program(item) for item in read_block(plan, "PROGRAMS")[0]]
    return Outcome(
        conditions=[item for item in conditions if item is not None][:MAX_CONDITIONS],
        programs=[item for item in programs if item is not None][:MAX_PROGRAMS],
    )


_ONE_SIDED = re.compile(
    r"\b(?:at most|at least|max(?:imum|\.)?|min(?:imum|\.)?|under|below|over|up to|less|fewer|more|"
    r"shorter|longer|within|no longer|not exceed\w*|limit\w*|"
    r"höchstens|maximal|mindestens|weniger|mehr|unter|über|bis zu|"
    r"au plus|au moins|moins de|plus de|como máximo|al menos|menos de|más de)\b|[<>≤≥]|"
    r"अधिकतम|न्यूनतम|कम से कम|ज़्यादा से ज़्यादा|से कम|से ज़्यादा|से अधिक",
    re.I,
)
_PLAIN_LIMIT = re.compile(
    r"\b(?:at most|max(?:imum|\.)?(?: of)?|up to|no more than|not more than|under|within|below)\s+"
    r"(\d{1,6})\s+(words|characters|seconds)\b",
    re.I,
)


# "Write a 60 second script", "cut talk.mp4 to a 30 second clip": the length that the result is to
# have. In "an invitation for my 30 minute talk" it belongs to something else.
_PLAIN_LENGTH = re.compile(
    r"\b(?:write|draft|create|make|prepare|produce|cut|trim|edit|shorten|turn|need|want|give)\b"
    r"(?:\s+(?:me|us|the|a|an|one|short|new|good|funny|script|text|voice-?over|for|of|to|into|down|"
    r"it|[\w/.-]+\.\w{2,4})){0,8}?\s+"
    r"(\d{1,3})[ -]?(sec(?:ond)?s?|min(?:ute)?s?)\b"
    r"(?=[^.!?\n]{0,40}\b(?:scripts?|shorts?|reels?|videos?|speech|spots?|ads?|talks?|podcasts?|"
    r"clips?|voice-?overs?|trailers?)\b)",
    re.I,
)


def plain_limits(request: str, file: str) -> list[Condition]:
    """The limits that need no model to be read."""
    rules = {"words": "max_words", "characters": "max_characters", "seconds": "max_seconds"}
    found = [
        sound_condition(
            {"file": file, "rule": rules[unit.lower()], "value": int(number), "because": whole}
        )
        for whole, number, unit in (
            (match.group(0), match.group(1), match.group(2))
            for match in _PLAIN_LIMIT.finditer(request)
        )
    ]
    if (length := _PLAIN_LENGTH.search(request)) and not any(
        item is not None and "seconds" in item.rule for item in found
    ):
        seconds = int(length.group(1)) * (60 if length.group(2).lower().startswith("min") else 1)
        before = request[max(0, length.start() - 20) : length.end()]  # "at most a 60 second ..."
        raw = {"file": file, "rule": "max_seconds", "value": seconds, "because": before}
        found.append(sound_condition(raw))
    return [item for item in found if item is not None]


def both_sides(conditions: list[Condition]) -> list[Condition]:
    """ "A 60 second script" is about 60 seconds long. One of 20 seconds is not what was asked."""
    found = list(conditions)
    there = {(item.file, item.rule) for item in conditions}
    for item in conditions:
        side, _, unit = item.rule.partition("_")
        exact = unit in {"words", "spoken_seconds", "seconds"} and side in {"min", "max"}
        if not exact or not item.because or _ONE_SIDED.search(item.because):
            continue
        other, share = ("min", 0.8) if side == "max" else ("max", 1.2)
        if (item.file, f"{other}_{unit}") not in there:
            limit = round(float(item.value) * share)
            found.append(item.model_copy(update={"rule": f"{other}_{unit}", "value": limit}))
    return found


def with_target(condition: Condition) -> str:
    """A limit for someone who writes. Models count badly, so they get a number below it."""
    unit = {"max_words": "words", "max_characters": "characters"}.get(condition.rule)
    if unit is None:
        return str(condition)
    return f"{condition} (aim for about {round(float(condition.value) * 0.85)} {unit})"


def with_room(conditions: list[Condition]) -> list[Condition]:
    """Speaking time is an estimate, so "30 to 30 seconds" gets some room on both sides."""
    limits = {
        (item.file, item.rule): float(item.value)
        for item in conditions
        if item.rule in {"min_spoken_seconds", "max_spoken_seconds"}
    }
    changed = []
    for item in conditions:
        low = limits.get((item.file, "min_spoken_seconds"))
        high = limits.get((item.file, "max_spoken_seconds"))
        close = low is not None and high is not None and high - low < 0.2 * high
        if close and item.rule == "min_spoken_seconds":
            item = item.model_copy(update={"value": round(high * 0.8)})  # type: ignore[operator]
        elif close and item.rule == "max_spoken_seconds":
            item = item.model_copy(update={"value": round(high * 1.1)})  # type: ignore[operator]
        changed.append(item)
    return changed


def asked_for(conditions: list[Condition], request: str) -> list[Condition]:
    """Only those whose reason the person really wrote. A free model may invent the others."""
    said = " ".join(request.split()).casefold()
    return [
        item
        for item in conditions
        if len(item.because.split()) >= 2 and " ".join(item.because.split()).casefold() in said
    ]


_QUOTED = re.compile(r"[\"“„«`]([^\"“”„«»`]{1,300})[\"”“»`]|(?<!\w)['‘]([^'‘’]{1,300})['’](?!\w)")


def word_for_word(
    conditions: list[Condition], request: str
) -> tuple[list[Condition], list[tuple[str, str]]]:
    """Split what has to be there literally from what only has to be said in some way.

    "Say that it works offline" is met by a Hindi text without the word "offline". Only what is
    quoted, or is a number, an address or a sign, has to be there letter by letter.
    """
    quoted = {
        " ".join((one or other).split()).casefold() for one, other in _QUOTED.findall(request)
    }

    def literal(value: str) -> bool:
        plain = " ".join(value.split()).casefold()
        return (
            plain in quoted
            or re.search(r"[\d@#/]", value) is not None
            or not (any(ch.isalpha() for ch in value))
        )

    kept: list[Condition] = []
    meant: list[tuple[str, str]] = []
    for item in conditions:
        if item.rule not in {"contains", "starts_with", "ends_with"}:
            kept.append(item)
            continue
        values = item.value if isinstance(item.value, list) else [item.value]
        exact = [value for value in values if literal(str(value))]
        meant += [(item.file, str(value)) for value in values if value not in exact]
        if exact:
            value = exact if isinstance(item.value, list) else exact[0]
            kept.append(item.model_copy(update={"value": value}))
    return kept, meant


# -- measuring ---------------------------------------------------------------------------------

Reader = Callable[[str], Path | str | None]


def count_words(text: str) -> int:
    """Words as a person counts them: marks of Markdown and addresses of links are none."""
    text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
    text = re.sub(r"\]\([^)\s]*\)", "]", text)
    # Not ``\w``: it knows no vowel signs, and Hindi words would count several times.
    return sum(any(ch.isalnum() for ch in part) for part in text.split())


def spoken_words(text: str) -> int:
    """Only what is said aloud. Titles and directions in [brackets] are not."""
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    return count_words(re.sub(r"\[[^\]]*\]", " ", "\n".join(lines), flags=re.S))


def _items(text: str) -> int:
    return len(re.findall(r"^\s{0,3}(?:[-*+]|\d{1,3}[.)])\s+\S", text, re.M))


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def _letters_of(name: str, text: str) -> float:
    letters = [ch for ch in text if ch.isalpha()]
    wanted = name.strip().upper()
    alike = sum(unicodedata.name(ch, "").startswith(wanted) for ch in letters)
    return alike / len(letters) if letters else 0.0


def measure(conditions: list[Condition], read: Reader) -> list[Finding]:
    """Measure each condition. ``read`` gives the text of a file, or its path, or ``None``."""
    found = []
    for item in conditions:
        try:
            finding = _measure(item, read(item.file))
        except (csv.Error, RecursionError):
            finding = Finding(item, None, "it could not be read")
        # What a file says must stay one short line, wherever this is shown.
        found.append(replace(finding, found=" ".join(finding.found.split())[:200]))
    return found


def _measure(condition: Condition, there: Path | str | None) -> Finding:
    rule, value = condition.rule, condition.value
    if there is None:
        return Finding(condition, False, "there is no such file")
    if rule == "exists":
        return Finding(condition, True, "")
    if rule in {"min_seconds", "max_seconds", "width", "height", "max_megabytes", "opens"} or (
        rule.startswith("has_")
    ):
        return _measure_media(condition, there)
    try:
        if isinstance(there, Path) and there.stat().st_size > MAX_TEXT_BYTES:
            raise ValueError("too large to be read as a text")
        # Excel puts a mark before the first letter that nobody sees.
        text = there if isinstance(there, str) else there.read_text(encoding="utf-8-sig")
    except (OSError, ValueError):
        return Finding(condition, None, "it is not a text file, or too large for one")
    counts = {
        "words": count_words,
        "characters": lambda body: len(body.strip()),
        "items": _items,
    }
    limit, _, unit = rule.partition("_")
    if unit == "spoken_seconds":
        return _measure_speech(condition, spoken_words(text), least=limit == "min")
    if unit in counts:
        number = counts[unit](text)
        met = number >= value if limit == "min" else number <= value
        return Finding(condition, met, f"it has {number}")
    if rule in {"contains", "not_contains"}:
        body = _plain(text)
        whole = rule != "contains"
        there_are = [
            item for item in value if _has(body, _plain(item), whole=whole or _is_short(item))
        ]
        if rule == "contains":
            absent = [item for item in value if item not in there_are]
            return Finding(condition, not absent, f"missing: {', '.join(absent)}" if absent else "")
        return Finding(
            condition, not there_are, f"found: {', '.join(there_are)}" if there_are else ""
        )
    if rule in {"starts_with", "ends_with"}:
        lines = [line.strip(" #*_>`\t") for line in text.strip().splitlines()]
        lines = [line for line in lines if line]
        body = _plain(" ".join(lines))
        met = (
            body.startswith(_plain(value))
            if rule == "starts_with"
            else body.endswith(_plain(value))
        )
        shown = (lines[0] if rule == "starts_with" else lines[-1]) if lines else ""
        return Finding(condition, met, "" if met else f"it is '{shown[-80:]}'")
    if rule == "alphabet":
        share = _letters_of(value, text)
        return Finding(condition, share >= 0.6, f"{share:.0%} of the letters are")
    if rule == "valid_json":
        try:
            json.loads(text)
        except ValueError as exc:
            return Finding(condition, False, str(exc)[:120])
        return Finding(condition, True, "")
    rows = list(csv.reader(io.StringIO(text), delimiter=_separator(condition.file, text)))
    if rule == "columns":
        head = [name.strip() for name in rows[0]] if rows else []
        return Finding(
            condition, head == value, "" if head == value else f"it has {', '.join(head)}"
        )
    number = max(0, sum(any(cell.strip() for cell in row) for row in rows) - 1)
    met = number >= value if rule == "min_rows" else number <= value
    return Finding(condition, met, f"it has {number}")


def _is_short(item: str) -> bool:
    """"AI" is in "said", and "5 euros" in "15 euros"."""
    return len(item.strip()) <= 3 or item.strip()[:1].isdigit()


def _separator(name: str, text: str) -> str:
    if name.lower().endswith((".tsv", ".tab")):
        return "\t"
    head = text.split("\n", 1)[0]
    # Excel separates with semicolons wherever a comma stands in numbers.
    return max(",;\t", key=lambda mark: (head.count(mark), mark == ","))


def _measure_speech(condition: Condition, words: int, *, least: bool) -> Finding:
    """Nobody speaks at exactly one speed, so a few words more or less are no fault."""
    seconds, wanted = words * 60 / WORDS_PER_MINUTE, float(condition.value)
    met = seconds >= wanted * 0.93 if least else seconds <= wanted * 1.07
    said = f"about {round(seconds)}, with {words} words"
    if not met:
        change = abs(round(wanted * WORDS_PER_MINUTE / 60) - words)
        said += f"; it needs about {change} {'more' if least else 'fewer'}"
    return Finding(condition, met, said)


def _has(body: str, item: str, *, whole: bool) -> bool:
    """``whole``: a word to avoid is no part of a longer one."""
    if not whole:
        return item in body
    # Only where the item itself begins or ends with a letter or digit: "€" stands at its number.
    left = r"(?<!\w)" if item[:1].isalnum() else ""
    right = r"(?!\w)" if item[-1:].isalnum() else ""
    return re.search(rf"{left}{re.escape(item)}{right}", body) is not None


def _measure_media(condition: Condition, there: Path | str) -> Finding:
    rule, value = condition.rule, condition.value
    if isinstance(there, str):
        return Finding(condition, None, "it is a text")
    if rule == "max_megabytes":
        size = there.stat().st_size / 1_000_000
        return Finding(condition, size <= value, f"it has {size:.1f}")
    facts: Media | None = read_media(there)
    if rule == "opens" or (facts is None and there.suffix.lower() in READABLE):
        # A picture that cannot be opened is no picture, whatever its size should be.
        return Finding(condition, facts is not None, "" if facts else "it cannot be opened")
    if facts is None:
        return Finding(condition, None, "this kind of file cannot be measured")
    if rule.startswith("has_"):
        met = {"sound": facts.audio, "video": facts.video, "subtitles": facts.subtitles}[rule[4:]]
        return Finding(condition, met, str(facts))
    number = facts.seconds if rule.endswith("seconds") else getattr(facts, rule)
    if number is None:
        return Finding(condition, None, "the file does not say it")
    if rule == "min_seconds":
        met = number >= value - 0.05
    elif rule == "max_seconds":
        met = number <= value + 0.05  # A picture lasts a moment, so no video ends exactly.
    else:
        met = number == value
    return Finding(
        condition, met, f"it has {number:g}" if rule in {"width", "height"} else f"{number:.1f}"
    )


# -- numbers that nobody gave ------------------------------------------------------------------

_NUMBERS = re.compile(
    r"(?:[$€£₹]\s?)?\d[\d.,]*(?:\s?(?:%|percent|million|billion|crore|lakh))?|\b(?:19|20)\d\d\b"
)


def unsupported_numbers(text: str, sources: str) -> list[str]:
    """Numbers in a text for people that neither the request nor the project's files contain.

    Small ones, such as "3 tips", are no claims. A senior and the person look at the others.
    """
    known = {re.sub(r"[^\d]", "", match.group(0)) for match in _NUMBERS.finditer(sources)}
    found = []
    for match in _NUMBERS.finditer(re.sub(r"https?://\S+", "", text)):
        word = match.group(0).strip(" .,")
        digits = re.sub(r"[^\d]", "", word)
        claims = len(digits) >= 3 or bool(re.search(r"[%$€£₹]|percent|illion|crore|lakh", word))
        if digits and claims and digits not in known and word not in found:
            found.append(word)
    return found[:12]


def is_media(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in MEDIA_SUFFIXES


def is_code(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in CODE_SUFFIXES
