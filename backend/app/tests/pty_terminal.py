"""Drive ``agentos`` in a real pseudo-terminal, as a person at a keyboard would."""

from __future__ import annotations

import fcntl
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
_CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[=>78]|[\r\x08]")


def _become_terminal_program() -> None:
    """Make the new terminal the controlling one, and Ctrl+C work as it does in a terminal."""
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    signal.signal(signal.SIGINT, signal.SIG_DFL)


class PtyTerminal:
    def __init__(self, cwd: Path, *args: str, columns: int = 80, **env: str) -> None:
        self.master, slave = pty.openpty()
        self.resize(columns, 30, signal_child=False)
        self.process = subprocess.Popen(
            [sys.executable, "-m", "app", *args],
            cwd=cwd,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env={
                **{k: v for k, v in os.environ.items() if k not in {"NO_COLOR", "COLUMNS"}},
                "PYTHONPATH": str(BACKEND),
                "TERM": "xterm-256color",
                **env,
            },
            start_new_session=True,
            preexec_fn=_become_terminal_program,
        )
        os.close(slave)
        self.raw = ""
        self._mark = 0

    def resize(self, columns: int, rows: int, *, signal_child: bool = True) -> None:
        self.rows = rows
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
        if signal_child:
            os.killpg(self.process.pid, signal.SIGWINCH)

    def _read(self, timeout: float) -> bool:
        ready, _, _ = select.select([self.master], [], [], timeout)
        if not ready:
            return False
        try:
            data = os.read(self.master, 65536)
        except OSError:
            return False
        text = data.decode("utf-8", errors="replace")
        self.raw += text
        if "\x1b[6n" in text:
            # "Where is the cursor?" On the last line.
            os.write(self.master, f"\x1b[{self.rows};1R".encode())
        return bool(data)

    @property
    def recent(self) -> str:
        """Plain text since the last thing typed."""
        return _CONTROL.sub("", self.raw[self._mark :])

    def expect(self, text: str, timeout: float = 20) -> str:
        deadline = time.monotonic() + timeout
        while text not in self.recent:
            if time.monotonic() > deadline:
                raise AssertionError(f"{text!r} did not appear in:\n{self.recent[-3000:]}")
            if not self._read(0.2) and self.process.poll() is not None and text not in self.recent:
                raise AssertionError(f"exited before {text!r}:\n{self.recent[-3000:]}")
        return self.recent

    def choose(self, question: str, key: str, timeout: float = 20) -> str:
        """Wait for a menu about ``question`` and press ``key``. Earlier keys would be dropped."""
        deadline = time.monotonic() + timeout
        while "Esc not now" not in self.recent.rpartition(question)[2] or question not in (
            self.recent
        ):
            if time.monotonic() > deadline or self.process.poll() is not None:
                raise AssertionError(f"no menu for {question!r} in:\n{self.recent[-3000:]}")
            self._read(0.2)
        shown = self.recent
        time.sleep(0.35)  # A menu ignores what arrives before anybody could have read it.
        self.type(key)
        return shown

    def ready(self, timeout: float = 20) -> str:
        """Wait until the prompt is shown and nothing more is being printed."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            quiet = not self._read(0.25)
            # The status line is drawn once, below a new input box.
            if quiet and (
                "(Shift+Tab)" in self.recent or self.recent.rstrip().endswith("...")
            ):
                return self.recent
        raise AssertionError(f"no prompt after:\n{self.recent[-3000:]}")

    def type(self, text: str) -> None:
        self._mark = len(self.raw)
        os.write(self.master, text.encode())

    def wait(self, timeout: float = 15) -> int:
        deadline = time.monotonic() + timeout
        while self.process.poll() is None and time.monotonic() < deadline:
            self._read(0.1)
        return self.process.wait(timeout=1)

    def close(self) -> None:
        if self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGKILL)
        # First: macOS keeps an exiting program waiting until its terminal output is read.
        os.close(self.master)
        self.process.wait()
