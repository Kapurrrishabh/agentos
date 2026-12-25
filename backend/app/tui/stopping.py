"""Ctrl+C during a run: the first one stops it, and no later one cuts off the cleanup."""

from __future__ import annotations

import asyncio
import signal
import threading
import time
from collections.abc import Callable, Coroutine
from typing import Any

PATIENCE = 15.0  # Seconds. If the cleanup itself hangs, a later Ctrl+C ends the program's wait.
SAME_PRESS = 2.0  # Seconds in which further ones belong to the first.


class _Stop:
    def __init__(self, previous: Any) -> None:
        self.previous = previous
        self.at: float | None = None
        self.quiet_until = 0.0
        self.task: asyncio.Task[Any] | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.blocking = False  # A project's check runs, and nothing else can until it is over.

    def stop(self) -> None:
        if self.task is not None and self.loop is not None and self.at is None:
            if time.monotonic() < self.quiet_until:
                return
            self.at = time.monotonic()
            self.loop.call_soon_threadsafe(self.task.cancel)

    def __call__(self, signum: int, frame: Any) -> None:
        now = time.monotonic()
        if now < self.quiet_until:
            return  # Still the press that skipped something.
        if self.task is not None and self.loop is not None and not self.task.done():
            if self.at is None and self.blocking:
                self.at = now
                raise KeyboardInterrupt
            if self.at is None:
                self.stop()
            elif now - self.at > PATIENCE:
                raise KeyboardInterrupt
            return
        if self.at is not None and now - self.at < SAME_PRESS:
            return
        if callable(self.previous):
            self.previous(signum, frame)


_current: _Stop | None = None


def stop_the_run() -> None:
    """Ctrl+C at a question during a run. The terminal sends no signal while a menu is open."""
    if _current is not None:
        _current.stop()


def is_stopping() -> bool:
    """Whether the person stopped the run. An agent may still ask something until it has ended."""
    return _current is not None and _current.at is not None


def go_on() -> None:
    """The last Ctrl+C only skipped something small. The next one has to stop the run again."""
    if _current is not None and _current.at is not None:
        _current.quiet_until, _current.at = _current.at + SAME_PRESS, None


def now_blocking() -> None:
    """From here on, only an exception can end what is running."""
    if _current is not None:
        _current.blocking = True


def while_blocking[T](work: Callable[[], T]) -> T:
    """Something that holds up everything else for a while. Ctrl+C ends it at once."""
    stop = _current
    if stop is None:
        return work()
    stop.blocking = True
    try:
        return work()
    finally:
        stop.blocking = False


def run_to_the_end[T](work: Coroutine[Any, Any, T]) -> T:
    """``asyncio.run``, but an impatient second Ctrl+C does not leave a step half settled."""
    if threading.current_thread() is not threading.main_thread():
        return asyncio.run(work)
    global _current
    before = signal.getsignal(signal.SIGINT)
    _current = stop = _Stop(before.previous if isinstance(before, _Stop) else before)

    async def main() -> T:
        stop.loop, stop.task = asyncio.get_running_loop(), asyncio.current_task()
        return await work

    signal.signal(signal.SIGINT, stop)
    try:
        return asyncio.run(main())
    except asyncio.CancelledError:
        if stop.at is None:
            raise
        raise KeyboardInterrupt from None
    finally:
        _current = stop.task = None
        if stop.at is None:
            signal.signal(signal.SIGINT, before)
        # Otherwise it stays, so that a second press right now does not hit the settling.
