"""Live progress: the steps, who works on them, and the answer while it is being written."""

from __future__ import annotations

import re
import time
from collections import deque
from collections.abc import Callable

from rich.console import Console, Group
from rich.live import Live
from rich.spinner import Spinner
from rich.text import Text

from app.models.provider import ProviderEvent
from app.security.display import columns, rows, visible
from app.security.redaction import REDACTED_MARKER, SecretRedactor
from app.tui.board import Board, BoardRow
from app.tui.render import SPACES

_LABELS = {
    "tool_requested": "tool",
    "file_changed": "edit",
    "command_started": "command",
    "command_completed": "command done",
    "permission_requested": "asks permission",
    "error": "error",
}
_MARKS = {
    "done": ("✓", "green"),
    "working": ("●", "cyan"),
    "review": ("◆", "yellow"),
    "stopped": ("✗", "red"),
    "waiting": ("○", "dim"),
}
ANSWER_ROWS = 6  # Of an answer that is still being written. All of it is shown at the end.
_KEPT_LINES = 40
_LONGEST_LINE = 8_000
# The value may be a secret with spaces in it, so it waits for the end of its line.
_VALUE_BEGUN = re.compile(
    r"((?:passw|passphrase|secret|token|key)\w*[\"']?\s*[:=]).*\Z", re.I | re.S
)


def _elapsed(seconds: float) -> str:
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}m {rest:02d}s" if minutes else f"{rest}s"


def describe_event(event: ProviderEvent) -> str | None:
    """Return one short line for events worth showing, else ``None``."""
    label = _LABELS.get(str(event.payload.get("normalized_type")))
    if label is None:
        return None
    update = event.payload.get("update")
    data = update if isinstance(update, dict) else event.payload
    item = data.get("item")
    if isinstance(item, dict):
        data = item
    keys = ("title", "command", "path", "message")
    detail = next((data[key] for key in keys if data.get(key)), None)
    if detail is None:
        return None  # Such as "available_commands_update", which says nothing to a person.
    return visible(f"{label}: {' '.join(str(detail).split())[:120]}")


def _delta(event: ProviderEvent) -> str:
    """The new piece of an answer. Agents send it in different places."""
    said = event.payload.get("delta")
    if not said:
        update = event.payload.get("update")
        said = update.get("content") if isinstance(update, dict) else None
    if isinstance(said, dict):
        said = said.get("text")
    return said if isinstance(said, str) else ""


_FOR_AGENTOS = re.compile(r"\W*(?:EDITS|TREE|PARTS)\W*:\W*$")


class RunProgress:
    """What happens now, on a terminal redrawn in place; plain lines anywhere else."""

    def __init__(self, console: Console, title: str, *, board: Board | None = None) -> None:
        self.console = console
        self.title = title
        self._board = board
        self._started = time.monotonic()
        self._forget_answer()
        self._last_line = ""
        self._redactor = SecretRedactor()
        self._live: Live | None = None
        self._spinner = Spinner("dots", style="cyan")

    def __enter__(self) -> RunProgress:
        self._started = time.monotonic()
        if self.console.is_terminal:
            self._start_live()
        else:
            self.console.print(Text(f"{self.title}: started"))
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop_live()

    def stop(self) -> None:
        """Free the terminal for questions. The run is past the part worth animating."""
        self._stop_live()

    def _start_live(self) -> None:
        self._live = Live(
            get_renderable=self._picture,
            console=self.console,
            refresh_per_second=8,
            transient=True,
        )
        self._live.start()

    def _stop_live(self) -> None:
        if self._live is not None:
            self._live.stop()
            self._live = None

    def _picture(self) -> Group:
        width = max(20, self.console.width - 1)
        # A picture that is higher than the window could not be redrawn in place.
        room = max(1, self.console.height - 3)
        answer = self._answer_rows(width)[-ANSWER_ROWS:]
        steps = [self._step(row, width) for row in (self._board.rows() if self._board else [])]
        if len(steps) > max(1, room - len(answer)):
            steps = []
        lines = [*(Text(f"  {row}", style="dim", no_wrap=True) for row in answer[-room:]), *steps]
        return Group(*lines, self._status_line())

    def forget(self) -> None:
        self._forget_answer()

    def _forget_answer(self) -> None:
        self._lines: deque[str] = deque(maxlen=_KEPT_LINES)
        self._unfinished = ""
        self._in_key = False
        self._for_agentos = False

    def _hear(self, piece: str) -> None:
        """Keep the last lines. The text of a private key is dropped as soon as it begins."""
        *lines, self._unfinished = (self._unfinished + piece).split("\n")
        for line in lines:
            if _FOR_AGENTOS.match(line) and not self._in_key and not self._for_agentos:
                # What follows is code for a program. The files are shown when it is done.
                self._for_agentos = True
                self._lines.append("Writes it down for AgentOS ...")
            elif self._for_agentos:
                continue
            elif "-----BEGIN" in line and "PRIVATE KEY" in line:
                self._in_key = True
                self._lines.append(REDACTED_MARKER)
            elif not self._in_key:
                self._lines.append(line)
            elif "-----END" in line:
                self._in_key = False
        self._unfinished = self._unfinished[-_LONGEST_LINE:]

    def _answer_rows(self, width: int) -> list[str]:
        # A secret can arrive in pieces. The last word is shown when it is complete.
        begun = "" if self._in_key or self._for_agentos else re.sub(r"\S+\Z", "", self._unfinished)
        if "-----BEGIN" in begun:
            begun = ""
        begun = _VALUE_BEGUN.sub(r"\1", begun)
        text = "\n".join([*self._lines, begun])
        text = self._redactor.redact_text(text).translate(SPACES)
        text = visible(text).replace("\t", "    ")
        return [row for line in text.split("\n") if line.strip() for row in rows(line, width - 2)]

    @staticmethod
    def _step(row: BoardRow, width: int) -> Text:
        mark, style = _MARKS[row.state]
        lead = "    ↳ " if row.level else "  "
        about = f"  {row.who}" if row.who else ""
        if row.seconds is not None:
            about += f"  {_elapsed(row.seconds)}"
        about = rows(visible(about), max(8, width // 2))[0]
        name = rows(visible(row.name), max(8, width - len(lead) - 2 - columns(about)))[0]
        line = Text(lead, no_wrap=True)
        line.append(f"{mark} ", style=style)
        line.append(name, style="dim" if row.state == "waiting" else "")
        line.append(about, style="cyan" if row.state == "working" else "dim")
        return line

    def _status_line(self) -> Spinner:
        elapsed = _elapsed(time.monotonic() - self._started)
        text = f" {self.title}  {elapsed}"
        # One line only: a wrapped status line cannot be redrawn in place.
        room = max(20, self.console.width - 3)
        ending = "  Ctrl+C stops"
        text = text if len(text) + len(ending) > room else text + ending
        self._spinner.update(text=Text(text[:room], no_wrap=True))
        return self._spinner

    def on_event(self, event: ProviderEvent) -> None:
        if event.payload.get("normalized_type") == "text_delta":
            self._hear(_delta(event))
            return
        line = describe_event(event)
        if line is None or line == self._last_line:
            return
        self._last_line = line
        self._forget_answer()  # What was said before a tool is not the final answer.
        shown = self._redactor.redact_text(line)
        elapsed = _elapsed(time.monotonic() - self._started)
        if self.console.is_terminal:
            label, _, detail = shown.partition(": ")
            text = Text("⏺ ", style="green")
            text.append(label, style="bold")
            text.append(f"  {detail}", style="")
            text.append(f"  {elapsed}", style="dim")
        else:
            text = Text(f"  [{elapsed}] {shown}", style="dim")
        self.console.print(text)

    def ask(self, question: str, confirm: Callable[[str], bool]) -> bool:
        """Pause the picture while a person answers."""
        return self.paused(lambda: confirm(question))

    def paused[T](self, work: Callable[[], T]) -> T:
        was_live = self._live is not None
        self._stop_live()
        try:
            return work()
        finally:
            if was_live:
                self._start_live()
