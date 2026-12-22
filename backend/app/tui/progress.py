"""Live progress for a running coding agent."""

from __future__ import annotations

import time
from collections.abc import Callable

from rich.console import Console
from rich.live import Live
from rich.spinner import Spinner
from rich.text import Text

from app.models.provider import ProviderEvent
from app.security.display import visible
from app.security.redaction import SecretRedactor

_LABELS = {
    "tool_requested": "tool",
    "file_changed": "edit",
    "command_started": "command",
    "command_completed": "command done",
    "permission_requested": "asks permission",
    "error": "error",
}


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


class RunProgress:
    """A spinner with elapsed time on a terminal; plain lines anywhere else."""

    def __init__(self, console: Console, title: str) -> None:
        self.console = console
        self.title = title
        self._started = time.monotonic()
        self._characters = 0
        self._last_line = ""
        self._redactor = SecretRedactor()
        self._live: Live | None = None
        self._spinner = Spinner("dots")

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
            get_renderable=self._status_line,
            console=self.console,
            refresh_per_second=8,
            transient=True,
        )
        self._live.start()

    def _stop_live(self) -> None:
        if self._live is not None:
            self._live.stop()
            self._live = None

    def _status_line(self) -> Spinner:
        elapsed = _elapsed(time.monotonic() - self._started)
        text = f" {self.title}  {elapsed}"
        if self._characters:
            text += f"  {self._characters:,} characters"
        # One line only: a wrapped status line cannot be redrawn in place.
        room = max(20, self.console.width - 3)
        ending = "  Ctrl+C stops"
        text = text if len(text) + len(ending) > room else text + ending
        self._spinner.update(text=Text(text[:room], no_wrap=True))
        return self._spinner

    def on_event(self, event: ProviderEvent) -> None:
        if event.payload.get("normalized_type") == "text_delta":
            self._characters += len(str(event.payload.get("delta") or "")) or len(
                str((event.payload.get("update") or {}).get("content") or "")  # type: ignore[union-attr]
            )
            return
        line = describe_event(event)
        if line is None or line == self._last_line:
            return
        self._last_line = line
        elapsed = _elapsed(time.monotonic() - self._started)
        self.console.print(Text(f"  [{elapsed}] {self._redactor.redact_text(line)}", style="dim"))

    def ask(self, question: str, confirm: Callable[[str], bool]) -> bool:
        """Pause the spinner while a person answers."""
        was_live = self._live is not None
        self._stop_live()
        try:
            return confirm(question)
        finally:
            if was_live:
                self._start_live()
