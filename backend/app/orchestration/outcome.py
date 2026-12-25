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
from contextlib import suppress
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
    "min_tests": ("number", "at least {value} tests"),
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
    r"\b(?:at most|at least|max(?:imum|\.)?|min(?:imum|\.)?|under|below|(?<!voice[- ])over|up to|"
    r"less|fewer|more|"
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


# Right in front of the number, or "or more" right behind it.
_LEAST_BEFORE = re.compile(
    r"\b(?:(?P<sure>at least|(?:no|not) (?:less|shorter) than|minimum(?: of)?|min\.|mindestens|"
    r"wenigstens|nicht (?:kürzer|weniger) als)|more than|longer than|over|above|länger als|über|"
    r"mehr als)(?:\s+(?:a|an|ein\w*))?\s*$",
    re.I,
)
# "Must not be longer than", "never more than".
_NOT = re.compile(r"\b(?:no|not|never|cannot|nicht|nie|kein\w*)\b|n['’]t\b", re.I)
_LEAST_BEHIND = re.compile(
    r"^\s*(?:or (?:more|longer)|and (?:more|up)|minimum|at least|oder (?:mehr|länger))\b", re.I
)


def _is_minimum(before: str, behind: str) -> bool:
    """Whether the words around a number ask for at least so much."""
    if _LEAST_BEHIND.search(behind):
        return True
    found = _LEAST_BEFORE.search(before)
    if found is None:
        return False
    near = " ".join(before[: found.start()].split()[-4:])
    return found.group("sure") is not None or _NOT.search(near) is None


# "80 to 120 words", "between 80 and 120 words", "an 80-120 word text".
_PLAIN_RANGE = re.compile(
    r"\b(?:between\s+)?(\d{1,6})(?:\s+words)?\s*(?:-|\u2013|to|and|bis|und)\s*(\d{1,6})"
    r"(?:\s+|-)(words?|characters|seconds)\b",
    re.I,
)
_PLAIN_LEAST = re.compile(
    r"\b(?:at least|no (?:fewer|less) than|not (?:fewer|less) than|a minimum of)\s+"
    r"(\d{1,6})\s+(words|characters)\b",
    re.I,
)
# Right beside the length: "each at most 40 words", "40 words each", "40 words per post".
_EACH_BEFORE = re.compile(r"\b(?:each|every one|apiece|je|jeweils)(?:\s+[\w-]+){0,2}\s*$", re.I)
_EACH_BEHIND = re.compile(
    r"^\s*(?:each\b|apiece\b|per\s+(?!cent\b)\w+|for each\b|jeweils\b|(?-i:pro)\s+\w+)", re.I
)
_A_FILE = re.compile(r"(?<![\w/.-])[\w/-][\w/.-]*\.[a-z][a-z0-9]{1,4}\b", re.I)
# What somebody can ask for besides: "press.md, a press text ..., and three posts about it".
_THING = (
    r"(?:posts?|e-?mails?|mails?|newsletters?|letters?|posters?|flyers?|scripts?|texts?|versions?|"
    r"summar(?:y|ies)|tweets?|captions?|headlines?|slogans?|articles?|pages?|notes?|messages?|"
    r"invitations?|releases?|announcements?|stor(?:y|ies)|descriptions?|titles?|teasers?|ads?|"
    r"abstracts?|intros?|threads?|briefe?|beitr\w+|texte?)"
)
_ANOTHER_THING = re.compile(
    r"(?:\band|\bplus|\bas well as|\balso|\bund|\bsowie|[&+])\s+(?:then |also |write |make )*"
    r"(?:an?|one|two|three|four|five|six|\d+|some|several|ein\w*|zwei|drei|vier|f\u00fcnf)\s+"
    rf"(?:[\w-]+\s+){{0,4}}?{_THING}\b",
    re.I,
)
# "Following style.md", "based on facts.md": a length after that is not one of this file.
_SOURCE = re.compile(
    r"\b(?:following|follow|based on|from|use|using|only what|see|like|as in|out of|according to|"
    r"with|in|of|read|nach|aus|laut|mit)\s+(?:only |the |the facts in |our |my )*$",
    re.I,
)


# "A headline of 5 to 8 words", "in sentences of", "ten tips of", "the intro at most": a part of the
# text. "A press text of", "post.md with" and "for students with" are not.
_NOUN_BEFORE = re.compile(
    r"(?P<before>.*?)(?P<noun>[^\s]+?)(?:\s+(?P<link>of|with|in|between|has|have|having|is|are|"
    r"may have|can have|should have|must have|gets))?\s*$",
    re.I | re.S,
)
_PART_OF_A_TEXT = re.compile(
    r"(?:head(?:line|ing)|title|subtitle|subject|line|teaser|slogan|tagline|caption|paragraph|"
    r"sentence|intro(?:duction)?|hook|section|bullet|answer|question|quote|tip|item|entry|stanza|"
    r"verse|abstract|outro|closing|greeting|description|[a-z-]{3,}(?<!s)s)",
    re.I,
)
_WHOLE = re.compile(r"(?:news|press|words|characters|seconds|this|its|us|is|has|was)", re.I)
# "A press text ... and three posts ..., all in opening.md": no length is one of the whole file.
_ALL_IN_ONE = re.compile(r"\b(?:all|both|together|everything)\s+(?:in|into|as|to)\b", re.I)


# "opening.md with a press text of 80 to 120 words and three posts": the file holds more than that.
_HOLDS = re.compile(
    r"\.[a-z][a-z0-9]{1,4}\s+(?:with|containing|including|has|having)\s+(?:an?|one)\s+.*\bof\s*$",
    re.I | re.S,
)


def _is_a_part(clause: str) -> bool:
    if _HOLDS.search(clause):
        return True
    found = _NOUN_BEFORE.search(clause)
    if found is None or _A_FILE.fullmatch(found["noun"]) or _WHOLE.fullmatch(found["noun"]):
        return False
    # "A post for students with at most 80 words", but "for kids in sentences of 8 to 12 words".
    far = 3 if (found["link"] or "").casefold() in {"with", "having"} else 0
    whom = rf"\b(?:for|about|to|by|from|on)\s+(?:[\w-]+\s+){{0,{far}}}$"
    if re.search(whom, found["before"], re.I):
        return False
    return _PART_OF_A_TEXT.fullmatch(found["noun"]) is not None


def is_a_part(request: str, start: int) -> bool:
    """Whether the length at ``start`` is one of a headline, a sentence, or of ten tips."""
    clause = re.split(r"[,;:!?\n()]|\.\s", request[:start])[-1]
    limit = r"\s*(?:at most|at least|(?:no|not) more than|up to|under|below|within|max\.?)\s*$"
    return _is_a_part(re.sub(limit, "", clause, flags=re.I))


def is_for_each(request: str, start: int, end: int) -> bool:
    """Whether a length is one of several things, and never of a file as a whole."""
    clause = re.split(r"[,;:!?\n()]|\.\s", request[:start])[-1]
    return bool(_EACH_BEFORE.search(clause) or _EACH_BEHIND.search(request[end:]))


def is_about(request: str, start: int, end: int, file: str) -> bool:
    """Whether a length at this place of the request is one of ``file`` as a whole.

    "press.md, 80 to 120 words, and three posts, each at most 40 words": the 40 words were measured
    at press.md, the senior obeyed, and the press text had 35 words. In doubt it is about the file:
    what a text has besides ("three stories and a closing note, at most 200 words") is a part of it.
    """
    clause = re.split(r"[,;:!?\n()]|\.\s", request[:start])[-1]
    if is_for_each(request, start, end) or _is_a_part(clause):
        return False
    if _ALL_IN_ONE.search(request) and len(_lengths_in(request)) > 1:
        return False
    named = [
        hit for hit in _A_FILE.finditer(request)
        if _same_file(hit[0], file) or _SOURCE.search(request[: hit.start()]) is None
    ]  # fmt: skip
    before = [hit for hit in named if hit.end() <= start]
    if not before and (after := [hit for hit in named if hit.start() >= end]):
        # "At most 80 words, as post.md".
        return _same_file(after[0][0], file) or not _names(request, file)
    since = _A_FILE.split(clause)[-1]  # "And an e-mail as mail.md with at most 120 words".
    if (other := _ANOTHER_THING.search(since)) and (before or other.start() > 0):
        return False  # "And a short e-mail of at most 50 words".
    return not before or _same_file(before[-1][0], file) or not _names(request, file)


def _same_file(said: str, file: str) -> bool:
    one, other = said.casefold().strip("./"), file.casefold()
    return one == other or other.endswith(f"/{one}")


def _names(request: str, file: str) -> bool:
    return any(_same_file(hit[0], file) for hit in _A_FILE.finditer(request))


def _lengths_in(request: str) -> list[tuple[int, int, int | None, int | None, str]]:
    """Each length in the words of a request: where it stands, from, to, and of what."""
    found: list[tuple[int, int, int | None, int | None, str]] = []
    for hit in _PLAIN_RANGE.finditer(request):
        low, high = sorted((int(hit[1]), int(hit[2])))
        found.append((hit.start(), hit.end(), low, high, hit[3].lower().rstrip("s") + "s"))
    taken = [(start, end) for start, end, *_rest in found]
    for form, least in ((_PLAIN_LIMIT, False), (_PLAIN_LEAST, True)):
        for hit in form.finditer(request):
            if not any(start < hit.end() and hit.start() < end for start, end in taken):
                value = int(hit[1])
                low, high = (value, None) if least else (None, value)
                found.append((hit.start(), hit.end(), low, high, hit[2].lower()))
    return sorted(found)


_CORRECTS = re.compile(
    r"\b(?:wait|actually|instead|rather|better|sorry|make (?:it|that)|cut it|shorten it)\b",
    re.I,
)


def not_about(request: str, file: str) -> list[str]:
    """Lengths in the request that nobody measures at ``file``, in the words of the person."""
    found = []
    for start, end, *_rest in _lengths_in(request):
        if not is_about(request, start, end, file):
            clause = re.split(r"[,;:!?\n()]|\.\s", request[:start])[-1]
            behind = re.match(r"(?:\s+(?:each|apiece|per)\b(?:\s+\w+)?)?", request[end:], re.I)
            said = [*clause.split()[-6:], request[start:end] + (behind[0] if behind else "")]
            found.append(" ".join(" ".join(said).split()))
    return found


def plain_limits(request: str, file: str) -> list[Condition]:
    """The limits that need no model to be read."""
    found = []
    mine = [item for item in _lengths_in(request) if is_about(request, item[0], item[1], file)]
    for number, (start, end, low, high, unit) in enumerate(mine):
        later = [item[0] for item in mine[number + 1 :] if item[4] == unit]
        if later and _CORRECTS.search(request[end : later[-1]]):
            continue  # "At most 100 words. No wait, at most 60 words."
        for side, value in (("min", low), ("max", high)):
            if value is not None:
                raw = {"file": file, "rule": f"{side}_{unit}", "value": value,
                       "because": request[start:end]}  # fmt: skip
                found.append(sound_condition(raw))
    if (length := _PLAIN_LENGTH.search(request)) and not any(
        item is not None and "seconds" in item.rule for item in found
    ):
        seconds = int(length.group(1)) * (60 if length.group(2).lower().startswith("min") else 1)
        before = request[max(0, length.start() - 20) : length.end()]  # "at most a 60 second ..."
        least = _LEAST_BEHIND.search(request[length.end(2) :])
        rule = "min_seconds" if least else "max_seconds"
        because = before + (least.group(0) if least else "")
        raw = {"file": file, "rule": rule, "value": seconds, "because": because}
        found.append(sound_condition(raw))
    return [item for item in found if item is not None]


_TIME_OF_A_FILE = re.compile(
    r"\b(\d{1,3})[ -]?(sec(?:ond)?s?|min(?:ute)?s?)\b[^,;!?\n]{0,40}?"
    r"\b(?:as|in|into|called|named)\s+[`'\"]?([\w][\w/-]*\.(?:md|txt))\b",
    re.I,
)


_SPOKEN = re.compile(r"\b(?:scripts?|voice-?overs?|narrations?|speech)\b", re.I)
# "Summarise my 30 minute talk as summary.md": the time belongs to what is there already.
_MADE_FROM = re.compile(
    r"\b(?:summar\w+|transcri\w+|translat\w+|turn|convert\w*|from|notes?|minutes of|about|my)\b",
    re.I,
)


def forgotten_times(request: str, files: list[str], known: list[Condition]) -> list[Condition]:
    """How long a script is to be when spoken, if the person said it and the plan does not.

    "A script for a 30 second video as scripts/launch.md" had 18 seconds, and nobody noticed.
    """
    there = {item.file for item in known if "seconds" in item.rule}
    found = []
    for match in _TIME_OF_A_FILE.finditer(request):
        number, unit, file = match.groups()
        if file not in files or file in there:
            continue
        # The same part of the sentence has to say that it is something to be spoken.
        clause = re.split(r"[,;!?\n]|\.\s", request[: match.start()])[-1]
        inside = request[match.start() : match.start(3)]
        if _SPOKEN.search(clause + inside) is None or _MADE_FROM.search(clause + inside):
            continue
        seconds = int(number) * (60 if unit.lower().startswith("min") else 1)
        before = request[max(0, match.start() - 20) : match.end()]
        least = _is_minimum(request[: match.start()], request[match.end(2) :])
        rule = "min_seconds" if least else "max_seconds"
        raw = {"file": file, "rule": rule, "value": seconds, "because": before}
        if (item := sound_condition(raw)) is not None:
            found.append(item)
    return both_sides(found)


def that_fit(conditions: list[Condition]) -> tuple[list[Condition], list[Condition]]:
    """Split off lengths that belong to a part of the text. Nobody shortens it to a wrong number.

    "At least 80" and "at most 40 words", or "at most 120" and "a headline of at most 8 words": the
    text as a whole has the larger limit.
    """
    out: list[Condition] = []
    for file, unit in {(c.file, c.rule.partition("_")[2]) for c in conditions}:
        lows = [c for c in conditions if (c.file, c.rule) == (file, f"min_{unit}")]
        highs = [c for c in conditions if (c.file, c.rule) == (file, f"max_{unit}")]
        if not highs:
            continue
        most = max(float(c.value) for c in highs)  # type: ignore[arg-type]
        out += [c for c in highs if float(c.value) < most]  # type: ignore[arg-type]
        if any(float(c.value) > most for c in lows):  # type: ignore[arg-type]
            out += [c for c in [*lows, *highs] if c not in out]  # Nobody knows which one is right.
    return [c for c in conditions if c not in out], out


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
        "tests": lambda body: len(re.findall(r"^\s*(?:async )?def test_", body, re.M)),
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


# -- names of files that are not there, and what stands there twice --------------------------------

_IN_A_CELL = re.compile(
    r"[\w][\w ./-]{0,160}"
    r"\.(?:md|txt|csv|tsv|json|html|pdf|png|jpe?g|gif|mp4|mov|mp3|wav|srt|vtt)",
    re.I,
)
_MEDIA_NAME = re.compile(r"\.(?:png|jpe?g|gif|mp4|mov|mp3|wav)$", re.I)
_CODE_BLOCK = re.compile(r"```.*?(?:```|\Z)|`[^`\n]*`", re.S)
_HOST = re.compile(r"(?:https?:)?//|[\w-]+(?:\.[\w-]+)+/", re.I)
TWICE = "this stands in the text twice"
_LINKED = re.compile(r"\]\(\s*<?([^)>\s]+)|\b(?:href|src)\s*=\s*[\"']([^\"']+)", re.I)


def absent_files(name: str, text: str, there: Callable[[str], bool]) -> list[str]:
    """Files that a table or a page names and that are not there.

    Only a cell that is nothing but a file name counts, and only links inside the project. In a
    sentence, a name can be about anything. A clip or picture in a table may still have to be made.
    """
    kind, folder = PurePosixPath(name).suffix.lower(), PurePosixPath(name).parent
    named: list[str] = []
    if kind in {".csv", ".tsv"}:
        with suppress(csv.Error):
            rows = csv.reader(io.StringIO(text), delimiter=_separator(name, text))
            named = [c.strip() for row in rows for c in row if _IN_A_CELL.fullmatch(c.strip())]
        named = [item for item in named if not _MEDIA_NAME.search(item)]
    elif kind in {".md", ".html", ".htm"}:
        shown = _CODE_BLOCK.sub(" ", text) if kind == ".md" else text
        links = [one or other for one, other in _LINKED.findall(shown)]
        links = [link.split("#")[0].split("?")[0] for link in links if ":" not in link]
        named = [link for link in links if _IN_A_CELL.fullmatch(link.lstrip("./"))]
    found = []
    for item in dict.fromkeys(named):
        if _HOST.match(item):
            continue  # An address of the web, also without "https".
        places = {_joined(folder, item), _joined(PurePosixPath(), item)} - {None}
        if places and not any(there(str(place)) for place in places):
            found.append(item)
    return found


def _joined(folder: PurePosixPath, name: str) -> str | None:
    """The path from the project folder, or ``None`` if it leads out of it."""
    parts: list[str] = []
    for part in (folder / name.lstrip("/")).parts:
        if part == ".." and not parts:
            return None
        if part == "..":
            parts.pop()
        elif part != ".":
            parts.append(part)
    return "/".join(parts)


def said_twice(name: str, text: str) -> str | None:
    """The first line of something in a text for people that stands there twice, else ``None``.

    Three rows of a table in a row with the same numbers, or a very long sentence. A chorus, a
    signature or the source under each table may well come back, so nothing else counts.
    """
    if PurePosixPath(name).suffix.lower() not in {".md", ".txt", ".html"}:
        return None
    lines = [" ".join(line.split()) for line in text.splitlines()]
    lines = [line for line in lines if any(ch.isalnum() for ch in line)]
    seen: set[tuple[str, ...]] = set()
    for at, line in enumerate(lines):
        if len(line) >= 120 and not re.match(r"\W*(?:sources?|notes?|quelle)\b", line, re.I):
            if (line,) in seen:
                return line
            seen.add((line,))
        block = tuple(lines[at : at + 3])
        if len(block) == 3 and all(_ROW_WITH_NUMBER.match(row) for row in block):
            if block in seen:
                return line
            seen.add(block)
    return None


_ROW_WITH_NUMBER = re.compile(r"\|.*[1-9].*\|\s*$")


def is_media(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in MEDIA_SUFFIXES


def is_code(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in CODE_SUFFIXES
