"""Which files a request wants written, and which it only wants read.

"Write a post from brand.md" must never write brand.md. A wrong guess destroys what the result is
made from, so a file that is there counts as something to read unless the request clearly says
otherwise. In doubt the result gets a file of its own.
"""

from __future__ import annotations

import re
from typing import Literal

_NAMED = re.compile(r"(?<![\w/.@-])[\w][\w./ -]{0,80}?\.(?:md|txt|csv|json|html|srt|vtt|rst)\b")
_THE = r"\s+(?:the\s+|my\s+|our\s+)?(?:file\s+)?[`'\"]?$"
# "Save it as a.md", "into a.md", "called a.md": the person says where the result goes.
_INTO = re.compile(r"\b(?:into|called|named|top of|end of|bottom of)" + _THE, re.I)
_AS = re.compile(r"\bas" + _THE, re.I)
# "In the same style as a.md" only reads it.
_SAVED_AS = re.compile(r"\b(?:save|store|export|keep)\b[^.!?\n]{0,60}?\bas" + _THE, re.I)
_ADDS = re.compile(
    r"\b(?:save|put|add|append|copy|export|insert)\b[^.!?\n]{0,60}?\bto" + _THE, re.I
)
_TAKES_OUT = re.compile(
    r"\b(?:remove|delete|cut|strike|take out)\b[^.!?\n]{0,60}?\bfrom" + _THE, re.I
)
_NEW_IN = re.compile(r"\b(?:in|to)" + _THE, re.I)
_WRITES = re.compile(r"\b(?:write|create|make|draft)\s+$", re.I)

_REPAIRS = (
    r"(?:shorten|improve|fix|finish|complete|continue|remove|delete|correct|proofread|polish|"
    r"rewrite|rephrase|reword|edit|simplify|(?:re)?format|tidy|clean up|sort|replace)"
)
_ALSO = r"(?:update|extend|expand|change|add|insert|make)"
# "Shorten a.md", "make a.md warmer", "make the tone of a.md warmer".
_OBJECT = re.compile(
    rf"\b(?:{_REPAIRS}|{_ALSO})(?:\s+the\s+(?:tone|style|wording|language|text|title|length|"
    rf"beginning|start|end)\s+of)?{_THE}",
    re.I,
)
# "Fix the typos in a.md". Not "improve my pitch with the facts in a.md".
_PART = re.compile(rf"\b{_REPAIRS}\s+((?:[\w'’,-]+\s+){{1,8}}?)(?:in|of){_THE}", re.I)
_MAYBE = re.compile(rf"\b{_ALSO}\s+((?:[\w'’,-]+\s+){{1,8}}?)(?:in|of){_THE}", re.I)
# What a file consists of. "Rewrite my speech in the tone of a.md" names none of it, so a.md may be
# only something to read.
_PARTS = frozenset(
    "typo typos spelling grammar punctuation wording formatting mistake mistakes error errors "
    "number numbers figure figures price prices date dates name names title titles heading "
    "headings headline intro introduction beginning start ending end conclusion sentence "
    "sentences paragraph paragraphs line lines word words section sections chapter chapters list "
    "table order layout".split()
)
_READS = re.compile(
    r"\b(?:with|from|using|based|like|about|for|out|style|according|as|by|into|per|facts?|are|is|"
    r"summary|post|email|version)\b|,",
    re.I,
)
_LEADS_AWAY = re.compile(r"\b(?:in|to|of|my|our|match)\b", re.I)
# A verb in another language, right before the file: "Kürze a.md".
_FIRST = re.compile(
    r"^\W*(?!read|see|use|open|summari|translate|compare|answer|turn|convert|from|with|about|like|"
    r"for|based|after|per|using|in\b|on\b)[^\W\d]+"
    r"\s+(?:\w{2,3}\s+)?[`'\"]?$",
    re.I,
)

# Something new is to come out as well, so a file that is there may be meant as its source.
_ASKS_FOR_NEW = re.compile(
    r"\b(?:write|create|draft|compose|prepare|produce|generate|give me|i need|i want|"
    r"(?:make|into)\s+an?\s)",
    re.I,
)

_WRITES_NEW = re.compile(r"\b(?:write|create|draft|compose|prepare|produce|generate)\b", re.I)
# "Make every post funnier" is about those that are there.
_ALL_OF_THEM = re.compile(
    r"\b(?:all|every|each)\s+(?:of\s+)?(?:the\s+|my\s+|our\s+)?(?:\w+\s+)?"
    r"(?:posts?|texts?|files?|pages?|chapters?|articles?|scripts?|documents?|notes?|emails?)\b",
    re.I,
)
_CHANGES_SOMETHING = re.compile(rf"\b(?:{_REPAIRS}|update|change|extend|expand|replace)\b", re.I)

Sure = Literal["yes", "maybe", "no"]


def _names(request: str) -> list[tuple[str, str]]:
    """Each file that the request names, with the words before it."""
    found = []
    for match in _NAMED.finditer(request):
        name = match.group(0).strip().split(" ")[-1]
        start = match.end() - len(name)
        found.append((name, request[max(0, start - 120) : start]))
    return found


def _is_written(before: str, *, there: bool | None, name: str, request: str) -> Sure:
    if there is not True:  # It is not there yet, so it is what comes out.
        new = _INTO.search(before) or _ADDS.search(before) or _AS.search(before)
        new = new or _NEW_IN.search(before) or _WRITES.search(before)
        if new or there is False:
            return "yes" if new else "no"
    if _TAKES_OUT.search(before):  # "Cut the best quotes from a.md into a post" only reads it.
        return "no" if _ASKS_FOR_NEW.search(request) else "yes"
    if _INTO.search(before) or _ADDS.search(before):
        return "maybe" if _ASKS_FOR_NEW.search(request) else "yes"
    if _SAVED_AS.search(before):
        return "yes"
    if _OBJECT.search(before):
        return "yes"
    if re.search(rf"\btranslate{_THE}", before, re.I) and "in place" in request.lower():
        return "yes"
    if part := _PART.search(before):
        words = part.group(1)
        # "The typos", not "the welcome text and keep the numbers".
        clear = words.casefold().split()[-1] in _PARTS and len(words.split()) <= 3
        clear = clear and not _READS.search(words) and not _LEADS_AWAY.search(words)
        return "yes" if clear else "maybe"
    if (part := _MAYBE.search(before)) and not _READS.search(part.group(1)):
        return "maybe"
    return "maybe" if _FIRST.search(before) else "no"


def _sorted(request: str, there: list[str] | None) -> list[tuple[str, Sure]]:
    found: list[tuple[str, Sure]] = []
    earlier: tuple[str, Sure] = ("", "no")
    for name, before in _names(request):
        known = [f for f in there or [] if f == name or f.endswith(f"/{name}")]
        # "Shorten a.md and b.md", "using a.md and b.md": the second one is like the first.
        listed = earlier[0] and re.search(
            rf"{re.escape(earlier[0])}[`'\"]?\s*(?:,|and|,\s*and)\s+(?:the\s+)?[`'\"]?$", before
        )
        is_there = None if there is None else bool(known)
        sure = (
            earlier[1]
            if listed
            else _is_written(before, there=is_there, name=name, request=request)
        )
        found.append((known[0] if len(known) == 1 else name, sure))
        earlier = (name, sure)
    return found


def written_files(request: str, there: list[str] | None = None) -> list[str]:
    """The files that come out, as far as the words show it. Without ``there`` all names count."""
    return list(dict.fromkeys(name for name, sure in _sorted(request, there) if sure != "no"))


def about_all(request: str) -> bool:
    return _ALL_OF_THEM.search(request) is not None


def wants_changes(request: str) -> bool:
    """Whether a request is about what is there, and not only about something new."""
    if _WRITES_NEW.search(request):
        return False  # "Write three new posts, each post at most 60 words."
    if _CHANGES_SOMETHING.search(request) or about_all(request):
        return True
    return _ASKS_FOR_NEW.search(request) is None


def target_file(request: str, there: list[str], proposed: str) -> str | None:
    """The file that the result belongs in, or ``None`` if it needs a new one.

    Where the words leave a doubt, a file that is there is only written if the free model that
    read the request (``proposed``) names it as well.
    """
    found = _sorted(request, there)
    new = [name for name, sure in found if sure == "yes" and name not in there]
    certain = [name for name, sure in found if sure == "yes"]
    if new or certain:
        return (new or certain)[0]
    return proposed if any(name == proposed and sure == "maybe" for name, sure in found) else None
