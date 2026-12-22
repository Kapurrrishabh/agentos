"""Terminal input: ``prompt_toolkit`` on a terminal, plain lines when input is piped.

- On a terminal: history kept between sessions, completion, editing and multi-line input.
- Piped or redirected input is read line by line and never waits for a person.
- ``confirm_ask()`` answers False for anything except a typed ``y`` or ``yes`` on a terminal.
"""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import TextIO

from pydantic import BaseModel, ConfigDict

MAX_HISTORY_BYTES = 512 * 1024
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


def _slash_completer(commands: Sequence[str], values: Callable[[str], Iterable[str]] | None):
    from prompt_toolkit.completion import Completer, Completion

    class SlashCompleter(Completer):
        """Complete command names, then the values the command takes."""

        def get_completions(self, document, complete_event):
            text = document.text_before_cursor.lstrip()
            if not text.startswith("/"):
                return
            command, space, rest = text.partition(" ")
            if not space:
                for name in commands:
                    if name.startswith(command.lower()):
                        yield Completion(name, start_position=-len(command))
                return
            word = rest.rsplit(" ", 1)[-1]
            for value in values(command.lower()) if values is not None else ():
                if value.lower().startswith(word.lower()):
                    yield Completion(value, start_position=-len(word))

    return SlashCompleter()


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
    ) -> None:
        self.slash_commands = tuple(slash_commands)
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
            from prompt_toolkit.history import InMemoryHistory
            from prompt_toolkit.key_binding import KeyBindings
            from prompt_toolkit.output import ColorDepth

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

            self._pt_session = PromptSession(
                history=history,  # type: ignore[arg-type]
                completer=_slash_completer(self.slash_commands, self._complete_values),
                key_bindings=bindings,
                complete_while_typing=False,
                color_depth=ColorDepth.MONOCHROME if os.environ.get("NO_COLOR") else None,
            )
        return self._pt_session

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
            session = self._ensure_pt_session()
            reader = session.prompt  # type: ignore[attr-defined]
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

    def confirm_ask(self, prompt_text: str) -> bool:
        """Ask a person to confirm. Anything but a typed yes on a terminal means no."""
        if not self.is_interactive():
            return False
        try:
            out = self._out_stream()
            out.write(f"\n[ASK confirmation required] {prompt_text} [y/N]: ")
            out.flush()
            answer = self._in_stream().readline()
        except (KeyboardInterrupt, EOFError, OSError, ValueError):
            return False
        return answer.strip().lower() in {"y", "yes"}

    def ask_line(self, prompt_text: str) -> str | None:
        """Read one short answer from a person, or ``None`` without a terminal or an answer."""
        if not self.is_interactive():
            return None
        try:
            out = self._out_stream()
            out.write(prompt_text)
            out.flush()
            answer = self._in_stream().readline().strip()
        except (KeyboardInterrupt, EOFError, OSError, ValueError):
            return None
        return answer or None
