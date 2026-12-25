"""Whether the files of one result agree with each other.

A flyer says "34 volunteers" and the web page "43 volunteers". Each text is right for itself, so
nobody who reads only one of them sees it. Asked about whole files, a small model overlooks it, or
takes what one file leaves out for a contradiction. So the program does the comparing: a value that
only one of two files has, while the other one has another value of that kind, is a suspicion.
Whether two lines are about the same thing is then a small question, and models are good at those.

What it cannot see: two values that are swapped, names, anything without a value, and some other
ways of writing one ("free" and "0 euros", "twelve" and "15").
"""

from __future__ import annotations

import csv
import heapq
import io
import re
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from app.orchestration.sentences import MONTHS, WORD, sentences

MAY_DISAGREE = "These files may not agree"
MAX_CLASHES = 6
MAX_FILES = 12
MAX_VALUES = 30  # Of one kind in one file. A table of times is not compared pair by pair.
MAX_ROWS = 60
KINDS = {
    "date": "dates",
    "weekday": "weekdays",
    "time": "times",
    "duration": "durations",
    "money": "prices",
    "share": "percentages",
    "year": "years",
    "phone": "phone numbers",
    "mail": "e-mail addresses",
    "place": "house numbers",
    "count": "numbers of things",
}
DAYS = {
    name: number
    for number, names in enumerate(
        (
            "monday mondays montag montags सोमवार", "tuesday tuesdays dienstag dienstags मंगलवार",
            "wednesday wednesdays mittwoch mittwochs बुधवार",
            "thursday thursdays donnerstag donnerstags गुरुवार",
            "friday fridays freitag freitags शुक्रवार",
            "saturday saturdays samstag samstags sonnabend शनिवार",
            "sunday sundays sonntag sonntags रविवार",
        ),
        1,
    )
    for name in names.split()
}  # fmt: skip
_END = r"(?![\w\u0900-\u0963])"
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
_DATE = re.compile(
    rf"(?<![\w.])(\d{{1,2}})(?:st|nd|rd|th|\.)?\s+(?:of\s+)?({_MONTH}){_END}"
    rf"|(?<!\w)({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?!:)"
    r"|\b\d{4}-(\d{2})-(\d{2})\b|(?<![\d.])(\d{1,2})\.(\d{1,2})\.(?:\d{2,4})?(?!\d)"
    r"|(?<![\d/])(\d{1,2})/(\d{1,2})/\d{4}(?!\d)",
    re.I,
)
_WEEKDAY = re.compile(rf"(?<!\w)({'|'.join(sorted(DAYS, key=len, reverse=True))}){_END}", re.I)
_NUMBER = r"\d(?:[\d.,'\u202f\u00a0]*\d)?"
_LOTS = r"lakhs?|crores?|millions?"
_MONEY = re.compile(
    rf"(?:[$€£₹]|\b(?:eur|usd|inr|rs\.?)\s)\s?({_NUMBER})(?:\s?({_LOTS})\b)?"
    rf"|(?<![\d.,'\u202f\u00a0])({_NUMBER})\s?(?:({_LOTS})\s)?"
    r"(?:[$€£₹]|(?:euros?|dollars?|pounds?|rupees?|eur|usd|inr)\b|रुपये|रुपए)",
    re.I,
)
_MANY = {"lakh": 100_000, "crore": 10_000_000, "million": 1_000_000}
_HALF = r"(?:(a|p)\.?\s?m\b\.?|(uhr)\b|(बजे))"
_TIME = re.compile(
    rf"(?<![\d.,:])(\d{{1,2}})(?::(\d{{2}})(?!\d)(?:\s*{_HALF})?|(?:\.(\d{{2}}))?\s*{_HALF})",
    re.I,
)
# "Stand 5 am Eingang" and "Hauptstraße 5 am Markt" are places and no times.
_NUMBERED = frozenset(
    "stand tisch raum saal halle platz gleis tor nummer nr haus stock zimmer reihe".split()
)
_A_STREET = re.compile(r"(?:stra(?:ß|ss)e|str|weg|platz|gasse|allee|markt|ufer|damm|ring|hof)$")
_IS_ENGLISH = frozenset(
    "the at from to of and open opens opening close closes is are we on every until starts begins "
    "daily".split()
)
_RANGE = re.compile(
    r"\b(\d{1,2})((?::\d{2})?)\s*(-|\u2013|to|until|till|bis)\s*(\d{1,2})((?:[:.]\d{2})?)\s*"
    r"(uhr|[ap]\.?\s?m\b\.?)",
    re.I,
)
_SHORT_DAYS = {
    short: name
    for names in ("Mon Mo monday", "Tue Tues Di tuesday", "Wed Mi wednesday",
                  "Thu Thur Do thursday", "Fri Fr friday", "Sat Sa saturday", "Sun So sunday")
    for *shorts, name in (names.split(),)
    for short in shorts
}  # fmt: skip
_DAY_RANGE = re.compile(
    rf"\b({'|'.join(_SHORT_DAYS)})\.?(\s*(?:-|\u2013|to|bis)\s*)({'|'.join(_SHORT_DAYS)})\b\.?"
)
_SHARE = re.compile(
    rf"(?<![\d.,'\u202f\u00a0])({_NUMBER})\s?(?:%|percent\b|per cent\b|prozent\b|प्रतिशत)",
    re.I,
)
_MAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<![\w.,/-])(?:\+|0|\((?=\d{2,5}\)))\d(?:[ ()/-]{0,3}\d){6,14}(?!\w)")
_DURATION = re.compile(
    r"(?<![\w.,:])(\d+(?:[.,]\d+)?)[ -]?(minutes?|mins?|minuten|hours?|stunden?|days?|tagen?|tage?|"
    r"weeks?|wochen?|months?|monate?n?|years?|jahren?|seconds?|sekunden?)\b",
    re.I,
)
_PLACE = re.compile(
    r"\b([^\W\d_]+(?:stra(?:ß|ss)e|str\.|weg|platz|gasse|allee))\s+(\d{1,4}[a-z]?)\b"
    r"|\b(\d{1,4}[a-z]?)\s+([A-Z][\w'’]+(?:\s[A-Z][\w'’]+)?\s(?:Street|Road|Lane|Avenue|Square))\b"
)
_YEAR = re.compile(r"(?<![\w.,:/-])((?:19|20)\d\d)(?![\w:/-]|[.,]\d)")
_COUNT = re.compile(rf"(?<![\w.,:/-])({_NUMBER})(?![\w:/-])")
# "The first 50 visitors" and "300 visitors" are two things.
_PART_OF = frozenset(
    "first last next another each every per about up least most than to from more less fewer over "
    "under ersten letzten weitere weiteren jede jeder jedes je mindestens höchstens maximal etwa "
    "über unter bis ab von".split()
)
_BEFORE_A_YEAR = frozenset(
    "in since of from until till by year around im seit von bis jahr ab vor nach after "
    "before".split()
)
_UNITS = frozenset(
    "minute minutes minuten hour hours stunde stunden day days tag tage week weeks woche wochen "
    "month months monat monate year years jahr jahre second seconds sekunden times mal km cm mm "
    "meter metres meters kg gram grams gramm liter litres percent prozent euro euros dollar "
    "dollars pound pounds rupees uhr page pages words wörter steps schritte point points of and "
    "or und oder the der die das in im at am bar grad degrees".split()
) | frozenset(MONTHS) | frozenset(DAYS)
SMALL_WORDS = frozenset(
    "the and for with that this from are was were has have will you your our their its they who "
    "can der die das und für mit ist sind wird von dem den des ein eine einer im zum zur auf at "
    "in is it on to of or we a an be by as wir sie uns unser unsere ihr ihre".split()
)


@dataclass(frozen=True)
class Clash:
    """Two lines of two files that may say the same with another value."""

    file: str
    line: str
    other: str
    other_line: str
    kind: str = field(default="", compare=False)
    value: str = field(default="", compare=False)
    other_value: str = field(default="", compare=False)
    alike: bool = field(default=False, compare=False)  # The lines have words in common.

    def __str__(self) -> str:
        return f'{self.file} says "{self.line[:140]}", {self.other} says "{self.other_line[:140]}"'


@dataclass(frozen=True)
class Compared:
    """What the program found. ``left_out`` says that there was more than it looked at."""

    pairs: list[Clash]
    left_out: bool = False


@dataclass(frozen=True)
class _Fact:
    kind: str
    value: str
    about: frozenset[str]
    line: str


def lines_of(name: str, text: str) -> list[str] | None:
    """What a file says, line by line. ``None`` for a table that is too long or no text at all."""
    kind = PurePosixPath(name).suffix.lower()
    if kind in {".md", ".txt"}:
        short: list[str] = []
        return [*sentences(text, short), *short]  # "Open Mon-Fri." is short, and has a value.
    if kind not in {".csv", ".tsv"}:
        return None
    try:
        rows = list(csv.reader(io.StringIO(text), delimiter="\t" if kind == ".tsv" else ","))
    except csv.Error:
        return None
    return [", ".join(cells)[:400] for cells in rows if cells] if len(rows) <= MAX_ROWS else None


def plain_number(number: str) -> str:
    """``1,200`` and ``1200`` are one number, ``1,50,000`` and ``150000`` too. ``1.5`` is not 15."""
    number = re.sub(r"['\u202f\u00a0]", "", number.strip(".,"))
    if re.fullmatch(r"\d{1,3}(?:,\d{2,3})*,\d{3}(?:\.\d+)?|\d{1,3}(?:\.\d{3})+(?:,\d+)?", number):
        dot = number.rfind(".") > number.rfind(",") if "," in number else False
        number = number.replace(",", "") if dot or "." not in number else number.replace(".", "")
    number = number.replace(",", ".")
    return re.sub(r"\.0+$", "", number) if number.count(".") <= 1 else number


def _stem(word: str) -> str:
    word = word.casefold()
    return word[:-1] if len(word) > 4 and word.endswith("s") else word


def _with_plain_digits(line: str) -> str:
    """Digits of other scripts mean the same: ₹५०० is ₹500."""
    return "".join(
        str(unicodedata.digit(ch)) if ch > "\x7f" and unicodedata.category(ch) == "Nd" else ch
        for ch in line
    )


def values_of(line: str) -> list[_Fact]:
    """Every value of a line, however many there are."""
    rest, found = _written_out(_with_plain_digits(line)), []

    def take(
        kind: str,
        pattern: re.Pattern[str],
        value: Callable[[re.Match[str]], str],
        unless: Callable[[str, re.Match[str]], bool] = lambda _line, _hit: False,
    ) -> None:
        nonlocal rest
        for hit in list(pattern.finditer(rest)):
            if unless(rest, hit):
                continue
            around = rest[max(0, hit.start() - 60) : hit.end() + 40]
            words = {_stem(w) for w in WORD.findall(around)}
            about = frozenset(w for w in words if w not in SMALL_WORDS and w not in _UNITS)
            if said := value(hit):
                found.append(_Fact(kind, said, about, line))
            # Of the same length, so that the other hits are still where they were found.
            rest = f"{rest[: hit.start()]}{' ' * len(hit[0])}{rest[hit.end() :]}"

    take("mail", _MAIL, lambda hit: hit[0].casefold().rstrip("."))
    take("phone", _PHONE, _at_home, unless=lambda _line, hit: bool(_DAY_AND_YEAR.match(hit[0])))
    take("money", _MONEY, _amount)
    take("share", _SHARE, lambda hit: plain_number(hit[1]))
    take("date", _DATE, _day)
    take("weekday", _WEEKDAY, lambda hit: str(DAYS.get(hit[1].casefold(), "")))
    rest = re.sub(r"\b12(?= noon\b)", "12:00", rest)
    take("time", _TIME, _clock, unless=_is_a_place)
    take("duration", _DURATION, _length)
    take("place", _PLACE, lambda hit: " ".join(g for g in hit.groups() if g).casefold())
    # "2000 guests" are a count, "in 2019 guests came" is a year.
    take("year", _YEAR, lambda hit: hit[1], unless=_counts_something)
    for hit in _COUNT.finditer(rest):
        before, after = WORD.findall(rest[: hit.start()]), WORD.findall(rest[hit.end() :])[:1]
        named = [_stem(w) for w in after if w.casefold() not in _UNITS | SMALL_WORDS]
        if named and not (before and before[-1].casefold() in _PART_OF):
            found.append(_Fact("count", plain_number(hit[1]), frozenset(named), line))
    return found


def _written_out(line: str) -> str:
    """Short forms as their long ones: "9 bis 17 Uhr", "Mon-Fri", "15,- €"."""

    def times(hit: re.Match[str]) -> str:
        """ "9 to 5 pm" begins in the morning, "1 to 5 pm" after noon, "10 to 12 pm" before it."""
        half = hit[6].lower()
        if half == "uhr":
            begins = "uhr"
        else:
            noon = 12 if half.startswith("p") else 0
            first, last = (
                int(hour) % 12 + noon + int(minute[1:] or 0) / 60
                for hour, minute in ((hit[1], hit[2]), (hit[4], hit[5]))
            )
            begins = half[0] + "m" if first < last else "am" if noon else "pm"
        return f"{hit[1]}{hit[2]} {begins} {hit[3]} {hit[4]}{hit[5]} {hit[6]}"

    line = re.sub(r"(\d),[-\u2013]{1,2}(?=\s|€|$)", r"\1", line)
    line = _DAY_RANGE.sub(
        lambda hit: f"{_SHORT_DAYS[hit[1]]}{hit[2]}{_SHORT_DAYS[hit[3]]}", line
    )
    return _RANGE.sub(times, line)


def _is_a_place(line: str, hit: re.Match[str]) -> bool:
    if not hit[0].lower().endswith("am"):
        return False
    before = [word.casefold() for word in WORD.findall(line[: hit.start()])]
    if before and (before[-1] in _NUMBERED or _A_STREET.search(before[-1])):
        return True
    after = re.match(r"\s+([A-ZÄÖÜ][a-zäöüß]+)", line[hit.end() :])
    if after is None or after[1].casefold() in DAYS or _IS_ENGLISH.intersection(before):
        return False
    return not _IS_ENGLISH.intersection(w.casefold() for w in WORD.findall(line[hit.end() :]))


_DAY_AND_YEAR = re.compile(r"^\d{1,2}[/-]\d{1,2}[/-]\d{4}\b")
_COUNTRIES = re.compile(
    r"1|7|2[07]|3[0-469]|4[013-9]|5[1-8]|6[0-6]|8[1246]|9[0-58]|\d{3}"
)


def _at_home(hit: re.Match[str]) -> str:
    """The number as it is dialled in its own country: +49 30 1234 and 030 1234 are the same."""
    digits = re.sub(r"\D", "", hit[0])
    if hit[0].startswith("+") or digits.startswith("00"):
        digits = digits.removeprefix("00")
        if code := _COUNTRIES.match(digits):
            digits = digits[code.end() :]
    return digits.lstrip("0")


def _amount(hit: re.Match[str]) -> str:
    number, many = plain_number(hit[1] or hit[3]), (hit[2] or hit[4] or "").lower().rstrip("s")
    try:
        return f"{float(number) * _MANY[many]:.0f}" if many else number
    except ValueError:
        return number


def _length(hit: re.Match[str]) -> str:
    """90 minutes are 1.5 hours, 14 days two weeks and 24 months two years."""
    unit, number = hit[2].casefold(), plain_number(hit[1])
    minutes = next(
        (count for names, count in (("sec sek", 1 / 60), ("min", 1), ("hou stu", 60),
                                    ("day tag", 1440), ("wee woc", 10_080))
         if unit[:3] in names.split()), None,
    )  # fmt: skip
    if minutes is None:
        return f"{float(number) * (1 if unit.startswith('mon') else 12):g} months"
    return f"{float(number) * minutes:g}"


def _counts_something(line: str, hit: re.Match[str]) -> bool:
    before = WORD.findall(line[: hit.start()])
    after = re.match(r"\s+([^\W\d_]{3,})", line[hit.end() :])
    named = after is not None and after[1].casefold() not in _UNITS | SMALL_WORDS
    return named and not (before and before[-1].casefold() in _BEFORE_A_YEAR)


def _clock(hit: re.Match[str]) -> str:
    hour, minute = int(hit[1]), hit[2] or hit[6] or "00"
    half = (hit[3] or hit[7] or "").lower()
    if hour > 24 or int(minute) > 59:
        return ""
    if half == "p" and hour < 12:
        hour += 12
    return f"{0 if half == 'a' and hour == 12 else hour}:{minute}"


def _day(hit: re.Match[str]) -> str:
    if hit[6]:
        return f"{int(hit[6])}.{int(hit[5])}"
    if hit[7]:
        return f"{int(hit[7])}.{int(hit[8])}"
    if hit[9]:
        day, month = int(hit[9]), int(hit[10])
        if day <= 12 and month <= 12 and day != month:
            return ""  # Written like this, it is another day in another country.
        return f"{day}.{month}" if month <= 12 else f"{month}.{day}"
    # Letters that only look like others match the pattern, too. They name no month.
    day, month = (hit[1], hit[2]) if hit[1] else (hit[4], hit[3])
    number = MONTHS.get(month.casefold())
    return f"{int(day)}.{number}" if number is not None else ""


def suspicions(
    texts: dict[str, list[str]], *, known: frozenset[str] = frozenset()
) -> Compared:
    """Pairs of lines whose values fit nothing in the other file. A reader has to judge them.

    If two files agree, each value of the shorter one stands in the longer one too, and nothing is
    left over on both sides. The pairs with the most words in common come first. Those in
    ``known``, as they are said, are left out.
    """
    left_out = len(texts) > MAX_FILES
    facts: dict[str, dict[str, dict[str, _Fact]]] = {}
    for name, lines in list(texts.items())[:MAX_FILES]:
        mine: dict[str, dict[str, _Fact]] = {kind: {} for kind in KINDS}
        for line in dict.fromkeys(lines):
            for fact in values_of(line):
                if fact.value in mine[fact.kind]:
                    continue
                if len(mine[fact.kind]) >= MAX_VALUES:
                    left_out = True
                    continue
                mine[fact.kind][fact.value] = fact
        facts[name] = mine

    def pairs() -> Iterator[tuple[int, int, Clash]]:
        order, names = 0, list(facts)
        for at, name in enumerate(names):
            for other in names[at + 1 :]:
                for kind in KINDS:
                    here, there = facts[name][kind], facts[other][kind]
                    only_there = [there[value] for value in there if value not in here]
                    for one in (here[value] for value in here if value not in there):
                        for two in only_there:
                            common = len(one.about & two.about)
                            if kind in {"count", "year", "duration"} and not common:
                                continue  # "12 seats" and "3 songs" are not even alike.
                            order += 1
                            clash = Clash(
                                name, one.line, other, two.line, kind, one.value, two.value,
                                common > 0,
                            )
                            if not known or str(clash) not in known:
                                yield common, -order, clash

    # Two lines with many times each give many pairs of values, and are still one question.
    best: dict[Clash, tuple[int, int]] = {}
    for common, order, clash in pairs():
        if clash not in best or best[clash] < (common, order):
            best.pop(clash, None)  # So that the values of the better pair are kept.
            best[clash] = (common, order)
    found = heapq.nlargest(MAX_CLASHES, best, key=lambda clash: best[clash])
    return Compared(found, left_out or len(best) > MAX_CLASHES)


_FORMER = re.compile(
    r"\b(?:last (?:year|month|week|time)|formerly|used to|in the past|draft|old|"
    r"letzte[srnm]? (?:jahr|monat|woche|mal)|fr\u00fcher|bisher|entwurf|alte[srnm]?)\b",
    re.I,
)


# For whom or when something holds. "Children pay 5 euros" says nothing about what adults pay.
FOR_WHOM = frozenset(
    "child children kid kids adult adults member members student students senior seniors guest "
    "guests visitor visitors family families group groups pupil pupils teacher teachers team "
    "company companies kind kinder erwachsene mitglied mitglieder schüler studenten senioren "
    "gäste besucher familie familien gruppe gruppen firma firmen summer winter spring autumn "
    "sommer fr\u00fchling herbst small large big little kleine kleiner kleinen gro\u00dfe "
    "gro\u00dfer gro\u00dfen dog dogs hund hunde bike bikes bicycle bicycles fahrrad "
    "fahrr\u00e4der car cars auto autos morning evening morgens abends indoor outdoor".split()
)


def _holds_for(line: str, kind: str) -> frozenset[str]:
    """The days and the people that a line is about."""
    days = {f.value for f in values_of(line) if f.kind == "weekday"} if kind != "weekday" else set()
    return frozenset(days | {_stem(w) for w in WORD.findall(line) if w.casefold() in FOR_WHOM})


def against(pair: Clash, known: list[str]) -> str | None:
    """Which of the two files says something else than ``known``, if that is certain.

    A fact speaks for a line only if it has the same value and is about the same, for the same
    people and days: that the room is cleaned at 11:00 does not mean that the workshop begins then.
    """
    lines = [line for line in dict.fromkeys(known) if not _FORMER.search(line)]
    facts = [fact for line in lines for fact in values_of(line)]

    def stands_there(line: str, value: str) -> bool:
        about = {w for f in values_of(line) if (f.kind, f.value) == (pair.kind, value)
                 for w in f.about}  # fmt: skip
        holds = _holds_for(line, pair.kind)
        return any(
            _holds_for(fact.line, pair.kind) == holds
            and len(fact.about & about) / min(len(fact.about), len(about)) >= 0.6
            for fact in facts
            if fact.kind == pair.kind and fact.value == value and fact.about and about
        )

    mine = stands_there(pair.line, pair.value)
    theirs = stands_there(pair.other_line, pair.other_value)
    if mine == theirs:
        return None
    return pair.other if mine else pair.file
