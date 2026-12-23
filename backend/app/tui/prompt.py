"""Terminal input: ``prompt_toolkit`` on a terminal, plain lines when input is piped.

- On a terminal: an input box with a menu for ``/`` and ``@``, a status line, history kept
  between sessions, editing and multi-line input.
- Piped or redirected input is read line by line and never waits for a person.
- ``confirm_ask()`` answers False for anything except a typed ``y`` or ``yes`` on a terminal.
"""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TextIO

from pydantic import BaseModel, ConfigDict

from app.security.display import columns, rows, visible

MAX_HISTORY_BYTES = 512 * 1024
PLACEHOLDER = "Say what you want done.  / for commands, @ for files"
MULTILINE_HINT = 'Multi-line input. Finish with """ or Ctrl+D, discard with Ctrl+C.'


class PromptResult(BaseModel):
    """Result of reading one turn of terminal input."""

    model_config = ConfigDict(extra="forbid")

    text: str = ""
    cancelled: bool = False
    eof: bool = False
    backend: str = "noninteractive"


def _has_prompt_toolkit() -> bool:
    try:
        import prompt_toolkit  # noqa: F401

        return True
    except ImportError:
        return False


def matching_files(typed: str, files: Iterable[str], limit: int = 40) -> list[str]:
    """Files whose name begins with what was typed come first, then all that contain it."""
    wanted = typed.lower()
    found = [name for name in files if wanted in name.lower()]
    found.sort(
        key=lambda name: (not name.rsplit("/", 1)[-1].lower().startswith(wanted), len(name), name)
    )
    return found[:limit]


def _completer(
    commands: Sequence[str],
    values: Callable[[str], Iterable[str]] | None,
    summaries: Mapping[str, str],
    files: Callable[[], Iterable[str]] | None,
):
    from prompt_toolkit.completion import Completer, Completion

    class TerminalCompleter(Completer):
        """Complete command names, the values a command takes, and files after ``@``."""

        def get_completions(self, document, complete_event):
            word = document.get_word_before_cursor(WORD=True)
            if word.startswith("@") and files is not None:
                for name in matching_files(word[1:], files()):
                    # A name with a space would end the reference too early.
                    shown = f'@"{name}"' if " " in name else f"@{name}"
                    yield Completion(f"{shown} ", start_position=-len(word), display=visible(name))
                return
            text = document.text_before_cursor.lstrip()
            if not text.startswith("/"):
                return
            command, space, rest = text.partition(" ")
            if not space:
                for name in commands:
                    if name.startswith(command.lower()):
                        yield Completion(
                            name,
                            start_position=-len(command),
                            display_meta=summaries.get(name, ""),
                        )
                return
            word = rest.rsplit(" ", 1)[-1]
            for value in values(command.lower()) if values is not None else ():
                if value.lower().startswith(word.lower()):
                    yield Completion(value, start_position=-len(word))

    return TerminalCompleter()


def _private_history(path: Path):
    """File history readable only by the user. Lines that contain a secret are not stored."""
    from prompt_toolkit.history import FileHistory

    from app.security.redaction import SecretRedactor

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise OSError("history path is a symlink")
    if path.exists() and path.stat().st_size > MAX_HISTORY_BYTES:
        kept = path.read_bytes()[-MAX_HISTORY_BYTES // 2 :]
        # Start at a record boundary: each record begins with a "# date" line.
        path.write_bytes(kept[max(kept.find(b"\n# "), 0) :])
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        path.chmod(0o600)
    redactor = SecretRedactor()

    class PrivateHistory(FileHistory):
        def store_string(self, string: str) -> None:
            if not redactor.contains_secret(string):
                super().store_string(string)

    return PrivateHistory(str(path))


class TerminalPromptDriver:
    """Unified prompt and confirmation driver for terminals, tests and piped input."""

    def __init__(
        self,
        *,
        slash_commands: Sequence[str] = (),
        complete_values: Callable[[str], Iterable[str]] | None = None,
        history_path: Path | None = None,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        input_fn: Callable[[str], str] | None = None,
        use_prompt_toolkit: bool | None = None,
        summaries: Mapping[str, str] | None = None,
        files: Callable[[], Iterable[str]] | None = None,
        status: Callable[[], list[tuple[str, str]]] | None = None,
        on_mode_key: Callable[[], None] | None = None,
    ) -> None:
        self.slash_commands = tuple(slash_commands)
        self._summaries = dict(summaries or {})
        self._files = files
        self._status = status
        self._on_mode_key = on_mode_key
        self._complete_values = complete_values
        self._history_path = history_path
        self._stdin = stdin
        self._stdout = stdout
        self._input_fn = input_fn
        self.history: list[str] = []
        self._pt_session: object | None = None
        self._use_pt = (
            _has_prompt_toolkit() if use_prompt_toolkit is None else bool(use_prompt_toolkit)
        )

    def _in_stream(self) -> TextIO:
        return self._stdin if self._stdin is not None else sys.stdin

    def _out_stream(self) -> TextIO:
        return self._stdout if self._stdout is not None else sys.stdout

    def is_interactive(self) -> bool:
        try:
            return bool(self._in_stream().isatty() and self._out_stream().isatty())
        except (OSError, ValueError):
            return False

    @property
    def backend_name(self) -> str:
        if self._input_fn is not None:
            return "injected"
        if not self.is_interactive():
            return "noninteractive"
        if self._use_pt:
            return "prompt_toolkit"
        return "tty_fallback"

    def _ensure_pt_session(self) -> object:
        if self._pt_session is None:
            from prompt_toolkit import PromptSession
            from prompt_toolkit.completion import CompleteEvent
            from prompt_toolkit.filters import Condition, has_completions
            from prompt_toolkit.history import InMemoryHistory
            from prompt_toolkit.key_binding import KeyBindings
            from prompt_toolkit.output import ColorDepth

            from app.tui.menu import terminal_style

            history: object = InMemoryHistory()
            if self._history_path is not None:
                try:
                    history = _private_history(self._history_path)
                except OSError:
                    pass  # Without a usable file, history lasts for this session only.
            bindings = KeyBindings()

            @bindings.add("escape", "enter")
            def _newline(event) -> None:
                event.current_buffer.insert_text("\n")

            completer = _completer(
                self.slash_commands, self._complete_values, self._summaries, self._files
            )

            @bindings.add("tab", filter=~has_completions)
            def _complete(event) -> None:
                """Complete at once if only one thing fits, also for somebody who types fast."""
                buffer = event.current_buffer
                asked = CompleteEvent(completion_requested=True)
                found = list(completer.get_completions(buffer.document, asked))
                if len(found) == 1:
                    buffer.apply_completion(found[0])
                elif found:
                    buffer.start_completion(select_first=False)

            if self._on_mode_key is not None:
                change_mode = self._on_mode_key

                @bindings.add("s-tab", filter=~has_completions)
                def _mode(event) -> None:
                    change_mode()
                    event.app.invalidate()

            self._pt_session = PromptSession(
                history=history,  # type: ignore[arg-type]
                completer=completer,
                key_bindings=bindings,
                # Also keeps the box small: it only makes room for a menu when there is one.
                complete_while_typing=Condition(self._wants_menu),
                reserve_space_for_menu=8,
                bottom_toolbar=self._toolbar if self._status is not None else None,
                style=terminal_style(),
                color_depth=ColorDepth.MONOCHROME if os.environ.get("NO_COLOR") else None,
            )
        return self._pt_session

    @staticmethod
    def _width() -> int:
        from prompt_toolkit.application import get_app

        return max(20, get_app().output.get_size().columns)

    @staticmethod
    def _wants_menu() -> bool:
        from prompt_toolkit.application import get_app

        document = get_app().current_buffer.document
        typed = document.text_before_cursor.lstrip()
        return typed.startswith("/") or document.get_word_before_cursor(WORD=True).startswith("@")

    def _toolbar(self) -> list[tuple[str, str]]:
        """The line under the input box, and the status line. Never wider than the window."""
        assert self._status is not None
        width = self._width()
        parts, used = [("class:rule", "─" * width + "\n")], 0
        for style, text in self._status():
            shown = rows(visible(text), max(1, width - 1 - used))[0]
            parts.append((style, shown))
            used += columns(shown)
            if used >= width - 1:
                break
        return parts

    def _placeholder(self) -> list[tuple[str, str]]:
        fits = len(PLACEHOLDER) + 4 < self._width()
        return [("class:placeholder", PLACEHOLDER if fits else "Say what you want done.")]

    def _boxed(self, prompt_text: str) -> Callable[[], list[tuple[str, str]]]:
        """The upper line of the input box and the mark in front of the text."""
        return lambda: [
            ("class:rule", "─" * self._width() + "\n"),
            ("class:mark", prompt_text),
        ]

    def _read_boxed(self, prompt_text: str) -> str:
        session = self._ensure_pt_session()
        first = prompt_text != "... "
        return session.prompt(  # type: ignore[attr-defined]
            self._boxed(prompt_text) if first and self._status is not None else prompt_text,
            placeholder=self._placeholder if first else "",
        )

    def _read_piped_line(self, _prompt: str) -> str:
        line = self._in_stream().readline()
        if line == "":
            raise EOFError
        return line.rstrip("\r\n")

    def read_turn(self, prompt_text: str = "agentos> ") -> PromptResult:
        """Read one logical turn, joining ``\"\"\"`` blocks and lines that end in ``\\``."""
        backend = self.backend_name
        reader: Callable[[str], str]
        if backend == "injected":
            assert self._input_fn is not None
            reader = self._input_fn
        elif backend == "noninteractive":
            reader = self._read_piped_line
        elif backend == "prompt_toolkit":
            reader = self._read_boxed
        else:
            reader = input
        hint = backend in {"prompt_toolkit", "tty_fallback"}
        try:
            raw = self._read_multiline_with(reader, prompt_text, self._show_hint if hint else None)
        except KeyboardInterrupt:
            return PromptResult(cancelled=True, backend=backend)
        except EOFError:
            return PromptResult(eof=True, backend=backend)

        if raw.strip():
            self.history.append(raw)
        return PromptResult(text=raw, backend=backend)

    def _show_hint(self) -> None:
        out = self._out_stream()
        out.write(MULTILINE_HINT + "\n")
        out.flush()

    @staticmethod
    def _read_multiline_with(
        reader: Callable[[str], str],
        prompt_text: str,
        show_hint: Callable[[], None] | None = None,
    ) -> str:
        raw = reader(prompt_text)
        lines: list[str] = []
        if raw.strip() == '"""':
            if show_hint is not None:
                show_hint()
            while True:
                try:
                    following = reader("... ")
                except EOFError:
                    break  # Ctrl+D ends the block; what was typed is kept.
                if following.strip() == '"""':
                    break
                lines.append(following)
            return "\n".join(lines)
        while raw.endswith("\\"):
            lines.append(raw[:-1])
            try:
                raw = reader("... ")
            except EOFError:
                return "\n".join(lines)
        return "\n".join([*lines, raw])

    def can_show_menu(self) -> bool:
        """A menu reads the real keyboard, so it is not for other streams or injected input."""
        try:
            real = os.isatty(sys.stdin.fileno()) and os.isatty(sys.stdout.fileno())
        except (AttributeError, OSError, ValueError):
            return False
        return (
            real
            and self.backend_name == "prompt_toolkit"
            and self._in_stream() is sys.stdin
            and self._out_stream() is sys.stdout
        )

    def confirm_ask(self, prompt_text: str) -> bool:
        """Ask a person to confirm. Anything but a chosen yes on a terminal means no."""
        if not self.is_interactive():
            return False
        if self.can_show_menu():
            from app.tui.menu import Choice, choose, print_question
            from app.tui.stopping import stop_the_run

            print_question(prompt_text)
            answers = [Choice("no", "No", key="n"), Choice("yes", "Yes", key="y")]
            answer = choose("", answers, on_stop=stop_the_run)
            out = self._out_stream()
            out.write(f"  → {'Yes' if answer == 'yes' else 'No'}\n")
            out.flush()
            return answer == "yes"
        try:
            out = self._out_stream()
            out.write(f"\n[ASK confirmation required] {prompt_text} [y/N]: ")
            out.flush()
            answer = self._in_stream().readline()
        except (KeyboardInterrupt, EOFError, OSError, ValueError):
            return False
        return answer.strip().lower() in {"y", "yes"}

    def ask_line(self, prompt_text: str, *, suggestion: str = "") -> str | None:
        """Read one short answer from a person, or ``None`` without a terminal or an answer.

        ``suggestion`` is already filled in, and Enter accepts it.
        """
        if not self.is_interactive():
            return None
        if self.can_show_menu():
            from prompt_toolkit import PromptSession

            from app.tui.menu import forget_typed_keys, terminal_style

            forget_typed_keys()
            try:
                session: PromptSession = PromptSession(style=terminal_style())
                return session.prompt(prompt_text, default=suggestion).strip() or None
            except (KeyboardInterrupt, EOFError):
                return None
        try:
            out = self._out_stream()
            out.write(prompt_text)
            out.flush()
            answer = self._in_stream().readline().strip()
        except (KeyboardInterrupt, EOFError, OSError, ValueError):
            return None
        return answer or None
