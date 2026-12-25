"""Real terminal windows in processes of their own, on one database.

What one window remembers and another has changed cannot be seen with two sessions in one process
alone, and neither can a window that dies.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

PROGRAM = '''
import io, os, sys
from pathlib import Path
from rich.console import Console
from app.database.session import create_agentos_engine, create_session_factory
from app.core.resources import AdaptiveResourceManager
from app.services import coding_run_service
from app.tui import shell
# A full Mac is another test. Here it made three of them fail whenever something else was running.
AdaptiveResourceManager.free_memory_mb = lambda self: 8000.0
if os.environ.get("PATIENT"):
    coding_run_service.LOOKS_FOR_ROOM = 0.2
    shell.WAITS_FOR_ROOM = 20.0
    shell.TerminalPromptDriver.is_interactive = lambda self: True
shell.TerminalPromptDriver.confirm_ask = lambda self, q, *a, **k: True
db = create_session_factory(create_agentos_engine(cli_database=sys.argv[1]))()
buffer = io.StringIO()
it = shell.AgentOSTerminal(db, project_root=Path(sys.argv[2]),
                           console=Console(file=buffer, width=100))
it.guided = bool(os.environ.get("GUIDED"))
print("<<ready>>", flush=True)
for line in sys.stdin:
    buffer.seek(0); buffer.truncate()
    try:
        it.handle_line(line.rstrip("\\n"))
    except BaseException as exc:
        print("RAISED", type(exc).__name__, exc)
    print(" ".join(buffer.getvalue().split()))
    print("<<ready>>", flush=True)
'''


class Window:
    def __init__(self, database: Path, project: Path, *, guided: bool = False) -> None:
        backend = Path(__file__).resolve().parents[2]
        env = {**os.environ, "PYTHONPATH": str(backend), "GUIDED": "1" if guided else ""}
        self.process = subprocess.Popen(  # noqa: S603 - this Python and the text above
            [sys.executable, "-c", PROGRAM, str(database), str(project)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
        )
        self.read()

    def read(self) -> str:
        said = []
        assert self.process.stdout is not None
        for line in self.process.stdout:
            if line.strip() == "<<ready>>":
                break
            said.append(line.strip())
        return " ".join(line for line in said if line)

    def send(self, line: str) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()

    def type(self, line: str) -> str:
        self.send(line)
        return self.read()

    def kill(self) -> None:
        self.process.send_signal(signal.SIGKILL)
        self.process.wait(10)

    def close(self) -> None:
        if self.process.poll() is None:
            assert self.process.stdin is not None
            self.process.stdin.close()
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                self.kill()
