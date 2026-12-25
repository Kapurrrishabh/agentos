"""Make untrusted text safe to print."""

from __future__ import annotations

import re

# Printable according to Unicode, but shown as nothing or as an empty space.
_LOOKS_BLANK = frozenset("\u115f\u1160\u2800\u3164\uffa0\u034f\u17b4\u17b5") | {
    chr(code) for code in (*range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0))
}
_MARKS = re.compile(r"[\u0300-\u036f\u0483-\u0489\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff]{3,}")


def visible(text: str) -> str:
    """Show control characters instead of sending them to the terminal.

    Text from an agent, a file name or a diff could otherwise move the cursor, hide what was
    printed before, or reverse the reading direction.
    """
    # More than two marks on one letter are not writing. They would cover the lines around it.
    text = _MARKS.sub(lambda run: run.group().encode("unicode_escape").decode(), text)
    return "".join(
        ch
        if (ch.isprintable() and ch not in _LOOKS_BLANK) or ch in "\n\t"
        else ch.encode("unicode_escape").decode()
        for ch in text
    )


def columns(text: str) -> int:
    """How many columns ``text`` takes at most.

    Terminals and width tables disagree about many characters. Counting too many only makes a row
    shorter; counting too few would let its end wrap to the start of the next line.
    """
    return sum(1 if ord(ch) < 0x1100 else 2 for ch in text)


def rows(text: str, width: int) -> list[str]:
    """Break one line into rows that no terminal shows wider than ``width`` columns."""
    # More than two marks on one letter are not writing. They would cover the lines around it.
    text = _MARKS.sub(lambda run: run.group().encode("unicode_escape").decode(), text)
    found, row, used = [], "", 0
    for ch in text:
        if row and used + columns(ch) > width:
            found.append(row)
            row, used = "", 0
        row, used = row + ch, used + columns(ch)
    return [*found, row]
