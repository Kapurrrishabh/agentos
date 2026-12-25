"""A text for people, taken apart into what it says."""

from __future__ import annotations

import re

LONGEST_SENTENCE = 400
# Letters with the signs that belong to them: without these, a Hindi word falls into pieces.
WORD = re.compile(r"(?:[^\W\d_]|[\u0300-\u036f\u0900-\u0963\u0970-\u0dff])+(?:-[^\W\d_]+)*")
MONTHS = {
    name: number
    for number, names in enumerate(
        (
            "january januar jan जनवरी", "february februar feb फ़रवरी फरवरी", "march märz mar मार्च",
            "april apr अप्रैल", "may mai मई", "june juni jun जून", "july juli jul जुलाई",
            "august aug अगस्त", "september sep sept सितंबर सितम्बर",
            "october oktober oct okt अक्टूबर अक्तूबर", "november nov नवंबर नवम्बर",
            "december dezember dec dez दिसंबर दिसम्बर",
        ),
        1,
    )
    for name in names.split()
}  # fmt: skip

# "18. Juni", "St. Anne's", "z. B.": a dot that ends no sentence.
_NO_END = re.compile(
    r"(?:(?:^|\s)\d{1,2}|\b(?:St|Dr|Mr|Mrs|Ms|Prof|Nr|No|ca|bzw|inkl|usw|Str|Tel|approx|e\.g|i\.e|"
    r"z\.\s?B|d\.\s?h|u\.\s?a|z|d|u))\.$",
    re.I,
)


# A line that only divides: a rule, the line below the head of a table, the edge of a code block.
_DIVIDES = re.compile(r"`{3,}[\w+-]*|[-=*_]{3,}|[-\s:|]{3,}")


def _begins_with_month(text: str) -> bool:
    word = WORD.match(text)
    return word is not None and word[0].casefold() in MONTHS


def split_sentences(line: str) -> list[str]:
    """Where a sentence really ends."""
    found: list[str] = []
    for piece in re.split(r"(?<=[.!?।])\s+(?=\S)|(?<=[。！？])(?=\S)", line):
        before = found[-1][-40:] if found else ""  # Only its end matters.
        day = re.search(r"(?:^|\s)\d{1,2}\.$", before) is not None
        goes_on = _NO_END.search(before) is not None and (
            not day or _begins_with_month(piece) or piece[:1].islower()
        )
        if goes_on:
            found[-1] = f"{found[-1]} {piece}"
        else:
            found.append(piece)
    return found


def _is_claim(item: str) -> bool:
    """ "Only 5 euros!" claims something, "Hello there" and a bare "2." do not."""
    words, letters = item.split(), [ch for ch in item if ch.isalpha()]
    if item.endswith(":") and len(words) < 6 and not any(ch.isdigit() for ch in item):
        return False  # "Phone number:" names what stands beside it.
    short = len(words) < 3 and (len(letters) < 12 or len(words) < 2)
    unspaced = len(words) < 3 and sum(ch > "\u2e80" for ch in letters) >= 6
    return bool(letters) and (not short or unspaced or any(ch.isdigit() for ch in item))


def line_of_title(line: str) -> str:
    return line.lstrip("# ").replace("**", "").strip()


def sentences(text: str, passed_over: list[str] | None = None) -> list[str]:
    """What a text for people says, without links and directions for a speaker.

    ``passed_over`` gets what is no sentence for this purpose: short headings and lines like
    "Always open.". Nobody compares them, and that has to be said.
    """
    said = re.sub(r"\[[^\[\]\n]*\](?!\()", " ", text)
    said = re.sub(r"\[([^\[\]\n]*)\]\([^()\n]*\)", r"\1", said)
    found = []
    over = passed_over if passed_over is not None else []
    title = next((line for line in said.splitlines() if line.strip()), "")
    for line in said.splitlines():
        if _DIVIDES.fullmatch(line.strip()):
            continue
        heading = line.lstrip().startswith("#")
        line = line.lstrip("# ") if heading else line
        plain = re.sub(r"^\s*(?:[-*+>]|\d+[.)])\s+", "", line).replace("**", "").strip()
        if heading and not any(ch.isdigit() for ch in plain) and len(plain.split()) < 5:
            over += [plain[:LONGEST_SENTENCE]] if plain and line_of_title(title) != plain else []
            continue  # It only names what follows.
        for item in split_sentences(plain):
            if _is_claim(item):
                found.append(item.strip()[:LONGEST_SENTENCE])
            elif any(ch.isalpha() for ch in item) and not item.endswith(":"):
                over.append(item.strip()[:LONGEST_SENTENCE])
    return found


_NOTHING = (
    r"(?:is |are |still )*(?:missing|unknown|to be (?:added|confirmed)|tb[ad]|n/a|"
    r"please (?:add|fill in)(?: \w+){0,3}|fehlt|fehlen|unbekannt|noch (?:offen|unbekannt)|"
    r"bitte erg(?:\u00e4|ae)nzen|not (?:known|provided|given|available) yet)"
)
_NOT_GIVEN = r"not (?:known|provided|given|available)"
_CONTACT = r"(?:tele)?(?:phone|fon)(?: number)?|tel|e-?mail(?: address)?|fax|web ?site|contact"
# "Parking: not available" and "Restaurant: offen bis 22 Uhr" are facts, "Phone: not provided" and
# "Parking: (not available)" are gaps.
_GAP = re.compile(
    rf"[^:.!?]{{2,60}}:[\s*_]*(?:{_NOTHING}|[\[(]\s*(?:{_NOTHING}|{_NOT_GIVEN})\s*[\])])"
    r"(?: noch)?[\s*_.!]*"
    rf"|[\W_]*(?:{_CONTACT})[\s*_]*:[\s*_]*{_NOT_GIVEN}[\s*_.!]*",
    re.I,
)


def says_it_is_missing(line: str) -> bool:
    """ "Phone: (missing)" is no fact that could be compared. No source can hold it."""
    return _GAP.fullmatch(line.strip()) is not None
