"""A small menu for one decision: arrows, a number or a letter, Enter, and Esc for "not now"."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from app.security.display import columns, rows, visible


@dataclass(frozen=True)
class Choice:
    value: str
    label: str
    hint: str = ""
    key: str = ""  # A letter that picks it at once, besides its number.
    weighty: bool = False  # Its number only moves there. It takes Enter as well.


def terminal_style():  # noqa: ANN201
    """Colors of everything that is typed or picked. With NO_COLOR nothing has a style."""
    from prompt_toolkit.styles import Style

    if os.environ.get("NO_COLOR"):
        plain = "noreverse nobold nounderline noitalic"
        names = (
            "bottom-toolbar", "bottom-toolbar.text", "completion-menu",
            "completion-menu.completion", "completion-menu.completion.current",
            "completion-menu.meta.completion", "completion-menu.meta.completion.current",
            "completion-menu.multi-column-meta", "scrollbar.background", "scrollbar.button",
        )  # fmt: skip
        return Style.from_dict(dict.fromkeys(names, plain))
    return Style.from_dict(
        {
            "rule": "ansibrightblack",
            "mark": "ansicyan bold",
            "placeholder": "ansibrightblack",
            "question": "bold",
            "chosen": "ansicyan",
            "hint": "ansibrightblack",
            "mode": "ansicyan",
            "wide": "ansiyellow",
            "bottom-toolbar": "noreverse ansibrightblack",
            "bottom-toolbar.text": "noreverse",
            "completion-menu": "bg:default",
            "completion-menu.completion": "bg:default fg:default",
            "completion-menu.completion.current": "bg:default ansicyan bold noreverse",
            "completion-menu.meta.completion": "bg:default ansibrightblack",
            "completion-menu.meta.completion.current": "bg:default ansicyan noreverse",
            "scrollbar.background": "bg:default",
            "scrollbar.button": "bg:ansibrightblack",
        }
    )


def run_app(app):  # noqa: ANN001, ANN201
    """Run a prompt_toolkit application, also while an agent's own event loop is running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return app.run()
    return app.run(in_thread=True)


def wrapped(text: str, width: int) -> list[str]:
    """Break a line between words, and inside a word only if it is wider than the window.

    The indentation stays: in a change to a program it has a meaning.
    """
    found: list[str] = []
    row: str | None = None
    for word in text.split(" "):
        longer = word if row is None else f"{row} {word}"
        if columns(longer) <= width:
            row = longer
            continue
        if row and row.strip():
            found.append(row)
        *full, row = rows(word, width)
        found += full
    return [*found, row or ""]


def forget_typed_keys() -> None:
    """A key that was pressed or pasted before a question appeared is not an answer to it."""
    from prompt_toolkit.input import create_input
    from prompt_toolkit.input.typeahead import clear_typeahead

    try:
        import termios

        termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
        # What was read together with the last Enter waits here, and not in the terminal.
        clear_typeahead(create_input())
    except (ImportError, OSError, ValueError):
        pass


def print_question(question: str) -> None:
    """Print a question above its menu, where nothing of it can be cut off."""
    height = shutil.get_terminal_size().lines
    text = visible(question)
    width = max(20, shutil.get_terminal_size().columns)
    shown = [row for line in text.split("\n") for row in wrapped(line, width)]
    if len(shown) > height - 8:
        shown.append(f"(This question has {len(shown)} lines. Scroll up to read all of it.)")
    sys.stdout.write("\n".join(shown) + "\n")
    sys.stdout.flush()


# Nobody reads a question faster. Whatever arrives earlier was not meant for it.
TOO_SOON = 0.25


def choose(
    question: str,
    choices: Sequence[Choice],
    *,
    selected: int = 0,
    on_stop: Callable[[], None] | None = None,
) -> str | None:
    """Let a person pick one of ``choices``. ``None`` means Esc or Ctrl+C: nothing was decided.

    ``on_stop`` is called for Ctrl+C, which means more than a no to this question.
    ``selected`` is where Enter would land, so it has to be a harmless one. ``question`` is one
    short line; a longer one is printed above first, see ``print_question``.
    """
    from prompt_toolkit.application import Application, get_app
    from prompt_toolkit.data_structures import Point
    from prompt_toolkit.filters import Condition
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.output import ColorDepth

    at = selected
    opened = time.monotonic()
    ready = Condition(lambda: time.monotonic() - opened > TOO_SOON)
    keys = KeyBindings()
    asked = [visible(question)] if question else []
    typed, typed_at = "", 0.0

    def render() -> list[tuple[str, str]]:
        width = max(20, get_app().output.get_size().columns - 1)
        parts = [
            ("class:question", row + "\n") for line in asked for row in wrapped(line, width)
        ]
        for number, choice in enumerate(choices):
            mark = "❯" if number == at else " "
            lines = label_rows(number, width)
            style = "class:chosen" if number == at else ""
            parts.append((style, f" {mark} {number + 1}. {lines[0]}"))
            parts += [(style, f"\n      {line}") for line in lines[1:]]
            hint, room = visible(choice.hint), width - columns(lines[-1]) - 8
            # A hint is an extra. If it does not fit, it is left out instead of cut.
            fits = hint and columns(hint) <= room
            parts.append(("class:hint", f"  {hint}\n" if fits else "\n"))
        parts.append(("class:hint", rows(" ↑↓ choose · Enter confirms · Esc not now", width)[0]))
        return parts

    def label_rows(number: int, width: int) -> list[str]:
        return wrapped(visible(choices[number].label), max(10, width - 6))

    def cursor() -> Point:
        # In a low window the menu scrolls to the marked choice.
        width = max(20, get_app().output.get_size().columns - 1)
        above = sum(len(label_rows(number, width)) for number in range(at))
        return Point(0, above + sum(len(wrapped(line, width)) for line in asked))

    def step(by: int) -> None:
        nonlocal at
        at = (at + by) % len(choices)

    @keys.add("up")
    @keys.add("c-p")
    def _up(_event) -> None:  # noqa: ANN001
        step(-1)

    @keys.add("down")
    @keys.add("tab")
    @keys.add("c-n")
    def _down(_event) -> None:  # noqa: ANN001
        step(1)

    @keys.add("enter", filter=ready)
    @keys.add("c-j", filter=ready)
    def _enter(event) -> None:  # noqa: ANN001
        event.app.exit(result=choices[at].value)

    @keys.add("c-c")
    def _stop(event) -> None:  # noqa: ANN001
        if on_stop is not None:
            on_stop()
        event.app.exit(result=None)

    @keys.add("escape", eager=True)
    @keys.add("c-d")
    def _leave(event) -> None:  # noqa: ANN001
        event.app.exit(result=None)

    def pick(event, number: int) -> None:  # noqa: ANN001
        nonlocal at
        at = number
        if not choices[number].weighty:
            event.app.exit(result=choices[number].value)

    for digit in "0123456789":

        @keys.add(digit, filter=ready)
        def _number(event, digit: str = digit) -> None:  # noqa: ANN001
            """``1`` waits for another digit if there is a tenth choice."""
            nonlocal at, typed, typed_at
            now = time.monotonic()
            typed = typed + digit if now - typed_at < 1.5 else digit
            typed_at = now
            if not 1 <= int(typed) <= len(choices):
                typed = digit
            number = int(typed)
            if number < 1 or number > len(choices):
                typed = ""
            elif number * 10 <= len(choices):
                at = number - 1
            else:
                typed = ""
                pick(event, number - 1)

    for number, choice in enumerate(choices):
        for letter in filter(None, (choice.key, choice.key.upper())):

            @keys.add(letter, filter=ready)
            def _letter(event, number: int = number) -> None:  # noqa: ANN001
                pick(event, number)

    app: Application = Application(
        layout=Layout(
            Window(
                FormattedTextControl(
                    render, focusable=True, show_cursor=False, get_cursor_position=cursor
                ),
                dont_extend_height=True,
                wrap_lines=False,
            )
        ),
        key_bindings=keys,
        style=terminal_style(),
        color_depth=ColorDepth.MONOCHROME if os.environ.get("NO_COLOR") else None,
        erase_when_done=True,
    )
    forget_typed_keys()
    opened = time.monotonic()
    return run_app(app)
