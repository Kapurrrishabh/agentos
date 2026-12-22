"""Shared terminal output: console setup, safe text, and diffs."""

from __future__ import annotations

import os
from typing import Any

from rich.console import Console
from rich.table import Table
from rich.text import Text

from app.security.display import visible
from app.security.redaction import SecretRedactor

__all__ = ["PlainTable", "diff_stats", "make_console", "print_diff", "visible"]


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


def print_diff(console: Console, title: str, diff_text: str, *, page: bool = False) -> None:
    """Print a diff exactly as it is. Rich markup in the code is shown, never interpreted."""
    if not diff_text.strip():
        console.print(Text(f"{title}: no changes"))
        return
    lines = [line for line in diff_text.split("\n") if line[:1] in {"+", "-"}]
    if all(line.endswith("\r") or line.startswith(("+++ ", "--- ")) for line in lines):
        # A file with Windows line endings on both sides: showing each one says nothing.
        diff_text = diff_text.replace("\r\n", "\n")
    files, added, removed = diff_stats(diff_text)
    plural = "" if files == 1 else "s"
    unseen = [line for line in diff_text.split("\n") if line.startswith("Binary files ")]
    header = Text(f"{visible(title)}\n{files} file{plural} changed, +{added} -{removed}\n")
    if unseen:
        header.append(
            f"The content of {len(unseen)} binary file(s) is not shown here. Look at them before "
            "you approve.\n",
            style="yellow",
        )
    body = _styled_diff(visible(SecretRedactor().redact_text(diff_text)))
    if page and console.is_terminal and body.plain.count("\n") > console.height - 4:
        with console.pager(styles=console.color_system is not None):
            console.print(header)
            console.print(body)
        return
    console.print(header)
    console.print(body)
