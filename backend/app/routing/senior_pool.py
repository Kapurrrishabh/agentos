"""What the senior router needs to know about each agent: can it work now, and who did what.

Each agent has a quota of its own, so no single one may hold up the work. An agent that reported a
used-up quota or a missing sign-in is left out until the time it named.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.core.roles import READ_ONLY_ROLES
from app.database.models import Provider, ProviderTurn, Task, TaskDependency
from app.database.models import Session as SessionRow
from app.routing.quota import WORKED, note, quota_of, told

# Used when an agent does not say when it can work again.
DEFAULT_WAIT = timedelta(hours=1)
LONGEST_WAIT = timedelta(days=32)
# A broken connection says nothing about a quota, and may work again soon.
CONNECTION_WAIT = timedelta(minutes=1)
BALANCE_WINDOW = timedelta(hours=24)
_KEY = "unavailable"
_IN = re.compile(
    r"\b(?:resets?|again|available|retry|renews?|wait)\b.{0,20}?\b(?:in|after)\s+(\d.{0,40})", re.I
)
_CONNECTION = re.compile(
    r"\b(?:network|connect(?:ion)?|reach|offline|internet|timed out|"
    r"service unavailable|50[0234])\b",
    re.I,
)
_PART = re.compile(r"(\d{1,6})\s*(months?|[dhms])", re.I)
_AT = re.compile(r"\bresets?(?: at)?\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", re.I)
# Codex: "try again at Jan 18th, 2027 4:07 PM", in the time of this Mac.
_ON = re.compile(
    r"\b(?:again|resets?|until|available)\b\D{0,12}?\b"
    r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?"
    r"(?:,?\s+(\d{4}))?(?:,?\s+(?:at\s+)?(\d{1,2}):(\d{2})\s*(am|pm)?)?",
    re.I,
)
# Copilot: "You have exceeded your monthly quota". Such quotas are renewed on the first (UTC).
_MONTHLY = re.compile(
    r"\bmonthly\b[\w\s]{0,30}\b(?:quota|limit|allowance|credits?|requests?|usage)\b", re.I
)
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_UNIT = {"mo": 30 * 86_400, "d": 86_400, "h": 3_600, "m": 60, "s": 1}


def _on_a_date(notice: str, now: datetime) -> datetime | None:
    found = _ON.search(notice)
    if found is None:
        return None
    local = now.astimezone()
    month, day = _MONTHS.index(found[1].lower()) + 1, int(found[2])
    hour, minute, half = int(found[4] or 0), int(found[5] or 0), (found[6] or "").lower()
    if half:
        hour = hour % 12 + (12 if half == "pm" else 0)
    if (month, day) == (local.month, local.day) and not found[4]:
        return None  # Some time today. Nobody knows when, so it is asked again after a while.
    try:
        year = int(found[3] or local.year)
        at = datetime(year, month, day, hour, minute).astimezone()
        if at < local and not found[3]:
            at = datetime(year + 1, month, day, hour, minute).astimezone()
    except ValueError:  # Such as 31 February.
        return None
    return min(at.astimezone(UTC), now + LONGEST_WAIT) if at > local else None


def available_again(notice: str, now: datetime) -> datetime:
    """When the agent can work again. If it did not say so, after a while that AgentOS chooses."""
    named = when_it_said(notice, now)
    if named is not None:
        return named
    return now + (CONNECTION_WAIT if _CONNECTION.search(notice) else DEFAULT_WAIT)


def when_it_said(notice: str, now: datetime) -> datetime | None:
    """The time in what an agent said, such as "Resets in 100h42m4s". ``None`` if there is none."""
    if (on := _on_a_date(notice, now)) is not None:
        return on
    parts = _PART.findall(found.group(1)) if (found := _IN.search(notice)) else []
    if parts:
        seconds = sum(
            int(count) * _UNIT["mo" if len(unit) > 1 else unit.lower()] for count, unit in parts
        )
        wait = timedelta(seconds=min(seconds, int(LONGEST_WAIT.total_seconds())))
        return now + min(max(wait, timedelta(minutes=1)), LONGEST_WAIT)
    if found := _AT.search(notice):
        hour, minute, half = int(found[1]), int(found[2] or 0), (found[3] or "").lower()
        if half:
            hour = hour % 12 + (12 if half == "pm" else 0)
        if (half or found[2]) and hour < 24 and minute < 60:
            local = now.astimezone()
            at = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
            return (at if at > local else at + timedelta(days=1)).astimezone(UTC)
    if _MONTHLY.search(notice):
        first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return (first + timedelta(days=32)).replace(day=1)
    return None


class SeniorPool:
    def __init__(self, db: Session) -> None:
        self.db = db

    def _provider(self, agent: str) -> Provider | None:
        return self.db.query(Provider).filter_by(provider_type=agent).one_or_none()

    def unavailable_until(self, agent: str) -> datetime | None:
        provider = self._provider(agent)
        noted = (provider.capabilities_json or {}).get(_KEY) if provider is not None else None
        try:
            until = datetime.fromisoformat(str(noted["until"])) if noted else None  # type: ignore[index]
        except (KeyError, TypeError, ValueError):
            return None
        return until if until is not None and until > datetime.now(UTC) else None

    def mark_unavailable(
        self, agent: str, notice: str, *, wait: timedelta | None = None
    ) -> datetime:
        """Leave ``agent`` out until it can work again. Kept for later sessions too."""
        now = datetime.now(UTC)
        until = now + min(wait, LONGEST_WAIT) if wait is not None else available_again(notice, now)
        provider = self._provider(agent)
        if provider is not None:
            noted = {"until": until.isoformat(), "reason": notice[:300]}
            provider.capabilities_json = {**(provider.capabilities_json or {}), _KEY: noted}
            self.db.commit()
        return until

    def crashed_last(self, agent: str) -> bool:
        """Whether it rests because it crashed. Its quota says nothing about that."""
        provider = self._provider(agent)
        noted = (provider.capabilities_json or {}).get(_KEY) if provider is not None else None
        return isinstance(noted, dict) and bool(noted.get("crashes"))

    def mark_working(self, agent: str, why: str = WORKED) -> None:
        """Use it again, because it has worked, or because a person knows better."""
        if quota_of(self.db, agent).state == "zero":
            note(self.db, agent, told(None, source=why))
        provider = self._provider(agent)
        if provider is not None and _KEY in (provider.capabilities_json or {}):
            provider.capabilities_json = {
                key: value for key, value in provider.capabilities_json.items() if key != _KEY
            }
            self.db.commit()

    def crashed(self, agent: str, notice: str) -> datetime:
        """Longer each time it happens in a row. After a success it begins anew."""
        provider = self._provider(agent)
        noted = (provider.capabilities_json or {}).get(_KEY) if provider is not None else None
        before = noted.get("crashes") if isinstance(noted, dict) else None
        crashes = before if isinstance(before, int) and before > 0 else 0
        wait = min(CONNECTION_WAIT * 2 ** min(crashes, 6), DEFAULT_WAIT)
        until = self.mark_unavailable(agent, notice, wait=wait)
        if provider is not None:
            facts = dict(provider.capabilities_json or {})
            facts[_KEY] = {**facts[_KEY], "crashes": crashes + 1}
            provider.capabilities_json = facts
            self.db.commit()
        return until

    def signed_out(self, agent: str) -> bool:
        """Whether it could not work because nobody is signed in there. True until it has worked."""
        provider = self._provider(agent)
        noted = (provider.capabilities_json or {}).get(_KEY) if provider is not None else None
        return isinstance(noted, dict) and noted.get("signed_out") is True

    def mark_signed_out(self, agent: str, notice: str) -> datetime:
        """It waits for the person, not for a time. It is tried again now and then."""
        until = self.mark_unavailable(agent, notice, wait=DEFAULT_WAIT)
        provider = self._provider(agent)
        if provider is not None:
            facts = dict(provider.capabilities_json or {})
            facts[_KEY] = {**facts[_KEY], "signed_out": True}
            provider.capabilities_json = facts
            self.db.commit()
        return until

    def runs_low(self, agent: str) -> bool:
        """Whether little is left, so that another one goes first while there is one."""
        return quota_of(self.db, agent).low

    def forget_waits(self, beginning: str) -> None:
        """Use all agents again whose name begins like this, such as the models of one key."""
        for provider in self.db.query(Provider).filter(
            Provider.provider_type.startswith(beginning, autoescape=True)
        ):
            self.mark_working(provider.provider_type, "a new key was connected")

    def recent_turns(self, agent: str) -> int:
        return (
            self.db.query(ProviderTurn)
            .join(SessionRow, ProviderTurn.session_id == SessionRow.id)
            .join(Provider, SessionRow.provider_id == Provider.id)
            .filter(
                Provider.provider_type == agent,
                ProviderTurn.started_at > datetime.now(UTC) - BALANCE_WINDOW,
            )
            .count()
        )

    def authors(self, task: Task) -> set[str]:
        """Who worked on what ``task`` builds on, directly or through steps in between."""
        waiting, seen = [task.id], {task.id}
        while waiting:
            for row in self.db.query(TaskDependency).filter_by(task_id=waiting.pop()):
                if row.depends_on_task_id not in seen:
                    seen.add(row.depends_on_task_id)
                    waiting.append(row.depends_on_task_id)
        rows = (
            self.db.query(Provider.provider_type)
            .join(SessionRow, SessionRow.provider_id == Provider.id)
            .join(Task, SessionRow.task_id == Task.id)
            .filter(Task.id.in_(seen - {task.id}), Task.role_required.not_in(READ_ONLY_ROLES))
        )
        return {name for (name,) in rows}
