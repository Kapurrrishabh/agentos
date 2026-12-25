"""How many free workers can work side by side right now, without getting in each other's way.

Free plans count by the minute and by the account. Three requests at once to a single account that
has just refused one are three refusals, and some plans count these, too.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import re
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from weakref import WeakKeyDictionary

from sqlalchemy.orm import Session

from app.database.models import RateLimitEvent
from app.inference.rate_limiter import RateLimiter
from app.inference.router import can_work_now
from app.inference.schemas.model import ModelProfileInfo
from app.paths import resolve_app_paths

EACH = 2  # Requests at once to one account.
MOST = 3  # On a Mac with 8 GB, and by the owner's decision.
RECENTLY = timedelta(hours=1)
LONGEST_WAIT = 120.0  # Seconds for a place that another window holds.


def places_of(db: Session, provider_type: str) -> int:
    """How many requests one account takes at once: one if it was at its limit within the hour.

    The local model counts as one, because only one is loaded at a time.
    """
    if provider_type == "ollama":
        return 1
    since = datetime.now(UTC) - RECENTLY
    refused = (
        db.query(RateLimitEvent.id)
        .filter(
            RateLimitEvent.provider_type == provider_type,
            RateLimitEvent.limit_type == "429",
            RateLimitEvent.observed_at > since,
        )
        .first()
    )
    return EACH if refused is None else 1


def workers_beside(
    db: Session, models: list[ModelProfileInfo], limiter: RateLimiter | None = None
) -> int:
    """All places of the accounts that take requests now, never more than three.

    Never less than one: the pool itself says why nobody can work.
    """
    limiter = limiter or RateLimiter(db)
    able = {
        model.provider_type
        for model in models
        if can_work_now(model) and limiter.is_available(model.provider_type, model.model_id)[0]
    }
    return max(1, min(MOST, sum(places_of(db, name) for name in able)))


def _take_a_place(provider_type: str, many: int) -> int | None:
    """One of the places of an account, over all windows. ``None`` if each one is taken.

    Three windows had places of their own, and sent six requests at once to one account. The
    system lets go of a place when its process ends, however it ends.
    """
    folder = resolve_app_paths().data_dir / "places"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    name = re.sub(r"[^a-z0-9_-]", "_", provider_type.lower())
    for number in range(many):
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
        handle = os.open(folder / f"{name}-{number}.lock", flags, 0o600)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(handle)
        except BaseException:
            os.close(handle)
            raise
        else:
            return handle
    return None


class _Running:
    def __init__(self) -> None:
        self.wanted: dict[str, int] = {}  # Chosen for a request, also if that still waits.
        self.active: dict[str, int] = {}
        self.waiting: list[asyncio.Future[None]] = []


class Places:
    """Who is busy, over all pools of one run. Each worker has a pool and a database of its own.

    Without this, four requests went to one account at once while another one was free.
    """

    def __init__(self) -> None:
        self._runs: WeakKeyDictionary[asyncio.AbstractEventLoop, _Running] = WeakKeyDictionary()

    def _now(self) -> _Running:
        return self._runs.setdefault(asyncio.get_running_loop(), _Running())

    def is_full(self, db: Session, provider_type: str) -> bool:
        wanted, many = self._now().wanted.get(provider_type, 0), places_of(db, provider_type)
        if wanted >= many:
            return True
        try:
            place = _take_a_place(provider_type, many)
        except OSError:
            return False
        if place is None:
            return True  # Other windows have them all.
        os.close(place)
        return False

    @contextmanager
    def chosen(self, provider_type: str) -> Iterator[None]:
        """From the moment it is chosen, so that the next request can go to another account."""
        now = self._now()
        now.wanted[provider_type] = now.wanted.get(provider_type, 0) + 1
        try:
            yield
        finally:
            now.wanted[provider_type] -= 1

    @asynccontextmanager
    async def turn(self, db: Session, provider_type: str) -> AsyncIterator[None]:
        """Wait until the account has a place. ``places_of`` can change while one waits."""
        now = self._now()
        while now.active.get(provider_type, 0) >= places_of(db, provider_type):
            bell = asyncio.get_running_loop().create_future()
            now.waiting.append(bell)
            await bell
        now.active[provider_type] = now.active.get(provider_type, 0) + 1
        place: int | None = None
        try:
            try:
                until = asyncio.get_running_loop().time() + LONGEST_WAIT
                while (place := _take_a_place(provider_type, places_of(db, provider_type))) is None:
                    if asyncio.get_running_loop().time() > until:
                        break  # A window that was stopped with Ctrl+Z keeps its place for good.
                    await asyncio.sleep(0.2)  # Another window has it. Nobody rings a bell here.
            except OSError:
                pass  # Without a lock file one window works as before.
            yield
        finally:
            if place is not None:
                os.close(place)
            now.active[provider_type] -= 1
            bells, now.waiting = now.waiting, []
            for bell in bells:
                if not bell.done():
                    bell.set_result(None)


PLACES = Places()
