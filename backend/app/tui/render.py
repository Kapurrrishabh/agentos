"""Shared terminal output: console setup, safe text, and diffs."""

from __future__ import annotations

import os
import re
from typing import Any

from rich.console import Console
from rich.table import Table
from rich.text import Text

from app.security.display import visible
from app.security.redaction import REDACTED_MARKER, SecretRedactor

__all__ = [
    "PlainTable",
    "diff_stats",
    "make_console",
    "print_answer",
    "print_change",
    "print_diff",
    "visible",
]


def make_console(**options: Any) -> Console:
    """Create a console. With NO_COLOR set, output has no style codes at all, bold included."""
    if os.environ.get("NO_COLOR"):
        options.setdefault("color_system", None)
        options.setdefault("highlight", False)
    return Console(**options)


class PlainTable(Table):
    """A table that prints text as it is. Pass a ``Text`` for styled cells.

    Task names look like ``[workflow:step]``, which Rich would otherwise read as a style and drop.
    """

    def __init__(self, *headers: Any, title: str | None = None, **options: Any) -> None:
        super().__init__(*headers, title=Text(title) if title else None, **options)

    def add_row(self, *cells: Any, **options: Any) -> None:
        plain = [Text(visible(cell)) if isinstance(cell, str) else cell for cell in cells]
        super().add_row(*plain, **options)


_LANGUAGE = re.compile(r"[\w+#.-]{0,20}\Z")
_TABLE_MARKS = re.compile(r"[\s|>]|\\(?=\|)")


def _answer_parts() -> dict[str, Any]:
    """Headings, lists and tables that keep every word. Rich shortens or drops some."""
    from rich import box
    from rich.markdown import Heading, Markdown, TableElement

    class PlainHeading(Heading):
        """A bold line on the left. Rich would draw a box around the first one."""

        def __rich_console__(self, console: Any, options: Any) -> Any:
            self.text.justify = "left"
            self.text.stylize("bold")
            yield self.text

    class WholeTable(TableElement):
        """Long words are broken into lines. Rich would cut them."""

        def __rich_console__(self, console: Any, options: Any) -> Any:
            table = Table(box=box.SIMPLE_HEAVY)
            if self.header is not None and self.header.row is not None:
                for column in self.header.row.cells:
                    table.add_column(column.content, overflow="fold")
            for row in self.body.rows if self.body is not None else ():
                table.add_row(*(cell.content for cell in row.cells))
            yield table

    return {**Markdown.elements, "heading_open": PlainHeading, "table_open": WholeTable}


def _tables_are_whole(tokens: list[Any], lines: list[str]) -> bool:
    """Whether the cells hold every letter of the lines. Markdown drops cells that are too many."""
    written = kept = ""
    for token in tokens:
        if token.type == "table_open" and token.map:
            first, last = token.map
            written = "".join([lines[first], *lines[first + 2 : last]])  # The second is "|---|".
            kept = ""
        elif token.type == "inline":
            kept += token.content
        elif token.type == "table_close":
            if _TABLE_MARKS.sub("", written) != _TABLE_MARKS.sub("", kept):
                return False
    return True


def _keep_marks_inside_words(parts: list[Any]) -> None:
    """``5*3*2`` and ``src/**/x`` are no emphasis, and ``__init__`` is a name."""
    opened: list[int] = []
    for at, part in enumerate(parts):
        if part.type in {"em_open", "strong_open"}:
            opened.append(at)
        elif part.type in {"em_close", "strong_close"} and opened:
            start = opened.pop()
            before = parts[start - 1].content[-1:] if start else ""
            after = parts[at + 1].content[:1] if at + 1 < len(parts) else ""
            clean = (not before or before.isspace() or before in "([\"'") and (
                not after or after.isspace() or after in ".,;:!?)]\"'"
            )
            if part.markup.startswith("_") or not clean:
                for mark in (parts[start], part):
                    mark.type, mark.content = "text", mark.markup


def _shows_everything(text: str) -> list[Any]:
    """Parse the formatting that can be shown without dropping or changing any of the words.

    An answer may come from a file that somebody else wrote. HTML, link targets, notes, escaped
    and encoded characters would normally disappear or turn into something else.
    """
    from markdown_it import MarkdownIt

    parser = MarkdownIt("commonmark", {"html": False}).enable("table")
    parser.disable(["link", "image", "reference", "entity", "escape"])
    tokens = parser.parse(text)
    if not _tables_are_whole(tokens, text.split("\n")):
        tokens = parser.disable("table").parse(text)
    for token in tokens:
        if token.type == "fence" and not _LANGUAGE.match(token.info.strip()):
            token.content, token.info = f"{visible(token.info.strip())}\n{token.content}", ""
        for part in token.children or ():
            if part.type == "softbreak":
                part.type = "hardbreak"  # Findings and their fields stay on lines of their own.
        _keep_marks_inside_words(token.children or [])
    return tokens


# Models like to write narrow and fixed spaces. In prose they are spaces like any other; in a
# change they stay visible, because there they can be a mistake or a trick.
SPACES = dict.fromkeys([0xA0, *range(0x2000, 0x200B), 0x202F, 0x205F, 0x3000], " ")


def print_answer(console: Console, text: str) -> None:
    """Print an answer with its headings, lists, tables and code. Nothing in it is hidden."""
    text = visible(text.translate(SPACES))
    if not console.is_terminal:
        console.print(Text(text))
        return
    from rich.markdown import Markdown

    class Answer(Markdown):
        elements = _answer_parts()

    answer = Answer(text, hyperlinks=False, code_theme="ansi_dark")
    answer.parsed = _shows_everything(text)
    console.print(answer)


def diff_stats(diff_text: str) -> tuple[int, int, int]:
    """Return ``(files, added, removed)``. Lines inside a file starting with ++/-- still count."""
    files = added = removed = 0
    in_hunk = False
    for line in diff_text.rstrip("\n").split("\n"):
        if line.startswith("diff --git "):
            files += 1
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("+"):
            added += 1
        elif in_hunk and line.startswith("-"):
            removed += 1
    return files, added, removed


def _styled_diff(diff_text: str) -> Text:
    body = Text(no_wrap=False)
    for line in diff_text.rstrip("\n").split("\n"):
        style = ""
        if line.startswith(("diff --git ", "+++ ", "--- ", "index ")):
            style = "bold"
        elif line.startswith("@@"):
            style = "cyan"
        elif line.startswith("+"):
            style = "green"
        elif line.startswith("-"):
            style = "red"
        body.append(line + "\n", style=style)
    return body


_HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)")
_USUAL_HEADER = re.compile(
    # The mode of a link or a submodule says something, so its line stays.
    r"index [0-9a-f]+\.\.[0-9a-f]+(?: 100(?:644|755))?\Z|(?:---|\+\+\+) (?:[ab]/|/dev/null)"
)
_KEY_BEGINS = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_KEY_TEXT = re.compile(r"[A-Za-z0-9+/=\s\\]*\Z")


def _without_secrets(diff_text: str) -> tuple[str, int]:
    """Hide secrets line by line, so that no line and no ``+`` can disappear with one.

    The second value is how many lines hide something.
    """
    redactor, found, hidden, in_key = SecretRedactor(), [], 0, False
    for line in diff_text.split("\n"):
        mark, text = line[:1], line[1:]
        safe = redactor.redact_text(text)
        if _KEY_BEGINS.search(text):
            in_key = True
        elif in_key and text.strip() and _KEY_TEXT.match(text):
            safe = REDACTED_MARKER
        else:
            in_key = False
        hidden += safe != text
        found.append(mark + safe.replace("\n", " "))
    return "\n".join(found), hidden


def _usual_line_ends(diff_text: str) -> tuple[str, bool]:
    """Leave out the ``\\r`` of a file that has Windows line endings on both sides."""
    lines = [line for line in diff_text.split("\n") if line[:1] in {"+", "-"}]
    lines = [line for line in lines if not line.startswith(("+++ ", "--- "))]
    if lines and all(line.endswith("\r") for line in lines):
        return diff_text.replace("\r\n", "\n"), True
    return diff_text, False


def _warnings(diff_text: str, hidden: int, windows: bool) -> list[str]:
    found = []
    if hidden:
        found.append(
            f"{hidden} line(s) contain something that looks like a secret, and are shown with "
            "[REDACTED]. Look at them before you approve."
        )
    if binary := sum(line.startswith("Binary files ") for line in diff_text.split("\n")):
        found.append(
            f"The content of {binary} binary file(s) is not shown here. Look at them before you "
            "approve."
        )
    if windows:
        found.append("The changed lines have Windows line endings.")
    return found


def readable_change(diff_text: str, *, limit: int | None = None) -> tuple[Text, bool]:
    """A change with file names and line numbers. The second value is True if all is in it.

    Only the lines that repeat the file name are left out. Everything else that Git says, such as
    a new file mode or a rename, stays.
    """
    body, shown = Text(), 0
    old = new = 0  # Lines that the current part still has to contain.
    at_old = at_new = 0
    lines = diff_text.rstrip("\n").split("\n")
    for line in lines:
        if limit is not None and shown >= limit:
            return body, False
        if old > 0 or new > 0:
            mark, text = line[:1], line[1:]
            if mark == "+":
                body.append(f"{at_new:>5} + {text}\n", style="green")
                at_new, new = at_new + 1, new - 1
            elif mark == "-":
                body.append(f"{at_old:>5} - {text}\n", style="red")
                at_old, old = at_old + 1, old - 1
            elif mark == "\\":
                body.append(f"        {line[2:]}\n", style="dim")
            else:
                body.append(f"{at_new:>5}   {text}\n", style="dim")
                at_old, at_new, old, new = at_old + 1, at_new + 1, old - 1, new - 1
            shown += 1
            continue
        if part := _HUNK.match(line):
            at_old, at_new = int(part[1]), int(part[3])
            old, new = int(part[2] or 1), int(part[4] or 1)
            if body.plain.count("\n") and not body.plain.endswith(":\n"):
                body.append("      ⋮\n", style="dim")
        elif line.startswith("diff --git "):
            names = line.removeprefix("diff --git ")
            half = len(names) // 2
            same = names[:half].removeprefix("a/") == names[half + 1 :].removeprefix("b/")
            body.append("\n" if shown else "")
            body.append(f"{names[half + 3 :] if same else names}:\n", style="bold")
            shown += 1
        elif line.startswith("\\"):
            body.append(f"        {line[2:]}\n", style="dim")
        elif not _USUAL_HEADER.match(line):
            body.append(f"      {line}\n", style="yellow")
            shown += 1
    return body, True


def print_change(console: Console, diff_text: str, *, limit: int | None = None) -> bool:
    """Print a change for a decision, or only its first ``limit`` lines. True if it was all."""
    files, added, removed = diff_stats(diff_text)
    safe, hidden = _without_secrets(diff_text)
    safe, windows = _usual_line_ends(safe)
    body, complete = readable_change(visible(safe), limit=limit)
    console.print(body)
    for warning in _warnings(diff_text, hidden, windows):
        console.print(Text(warning, style="yellow"))
    plural = "" if files == 1 else "s"
    summary = f"{files} file{plural} changed, +{added} -{removed}"
    if not complete:
        summary += ". This is only the beginning of it."
    console.print(Text(summary, style="dim" if complete else "yellow"))
    return complete


def print_diff(console: Console, title: str, diff_text: str, *, page: bool = False) -> None:
    """Print a diff exactly as it is. Rich markup in the code is shown, never interpreted."""
    if not diff_text.strip():
        console.print(Text(f"{title}: no changes"))
        return
    files, added, removed = diff_stats(diff_text)
    safe, hidden = _without_secrets(diff_text)
    safe, windows = _usual_line_ends(safe)
    plural = "" if files == 1 else "s"
    header = Text(f"{visible(title)}\n{files} file{plural} changed, +{added} -{removed}\n")
    for warning in _warnings(diff_text, hidden, windows):
        header.append(f"{warning}\n", style="yellow")
    body = _styled_diff(visible(safe))
    if page and console.is_terminal and body.plain.count("\n") > console.height - 4:
        with console.pager(styles=console.color_system is not None):
            console.print(header)
            console.print(body)
        return
    console.print(header)
    console.print(body)
