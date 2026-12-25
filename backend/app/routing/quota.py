"""What is known about the quota of a senior agent, and since when.

There are three answers, and they are never mixed up: it has told how much is left (``known``),
nothing is left until a certain time (``zero``), or nobody knows (``unknown``). An agent whose
quota is unknown can be used. An agent whose quota is used up cannot.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import ColumnElement, or_
from sqlalchemy.orm import Session

from app.database.models import Provider, ProviderTurn, ProviderUsage
from app.database.models import Session as SessionRow

ASKED = "asked the agent"
REFUSED = "it refused a task"
WORKED = "it has worked since then"
# So much is needed to begin a step. With less, the agent stops in the middle.
ENOUGH = 0.02
LOW = 0.15  # Another agent goes first while there is one.
ASK_AGAIN = timedelta(minutes=30)
FORGOTTEN = timedelta(hours=24)  # Then an old answer says nothing about today.
LEARNS_FROM = timedelta(days=14)
ENOUGH_TURNS = 3  # Fewer say more about one task than about an agent.
# Measured on 25 December 2026, on the plans of the owner: three turns took 12%, and eight took 1%.
# Only until an agent has shown here what it takes. The first tasks went to the dear one else.
STARTS_WITH = {"codex": 0.00125, "antigravity": 0.04}
LEAST_COST = 0.0005  # Quotas are told in whole percent, so a cheap turn can look like nothing.


class Quota(BaseModel):
    model_config = ConfigDict(frozen=True)

    state: Literal["known", "zero", "unknown"] = "unknown"
    share: float | None = None
    renewed: datetime | None = None
    at: datetime | None = None
    source: str = ""

    @property
    def enough(self) -> bool:
        """Unknown is no reason to leave an agent out."""
        return self.state == "unknown" or (self.share or 0.0) >= ENOUGH

    @property
    def low(self) -> bool:
        return self.state != "unknown" and (self.share or 0.0) < LOW

    def in_words(self) -> str:
        if self.state == "unknown" or self.share is None:
            return "unknown"
        when = f"{self.renewed.astimezone():%d %b %H:%M}" if self.renewed is not None else None
        if self.state == "zero":
            return f"used up until {when}" if when else "used up, nobody knows until when"
        left = f"{self.share:.0%} left" if self.enough else "less than 2% left"
        return left + (f", renewed {when}" if when else "")


def told(share: float | None, renewed: datetime | None = None, *, source: str = ASKED) -> Quota:
    """From what an agent said. ``None`` means that it said nothing about it."""
    now = datetime.now(UTC)
    if share is None or not math.isfinite(share) or share < 0:  # -1 often means "no limit".
        return Quota(at=now, source=source)
    renewed = _utc(renewed) if renewed is not None else None
    share = min(1.0, max(0.0, share))
    state: Literal["known", "zero"] = "known" if share > 0 else "zero"
    return Quota(state=state, share=share, renewed=renewed, at=now, source=source)


def note(db: Session, agent: str, quota: Quota) -> None:
    """Keep it. One row for each answer, so that the course of a quota can be seen later."""
    provider = db.query(Provider).filter_by(provider_type=agent).one_or_none()
    if provider is None:
        return
    renewed = quota.renewed.isoformat() if quota.renewed is not None else None
    asked = quota.source == ASKED and quota.state != "unknown"
    db.add(
        ProviderUsage(
            provider_id=provider.id,
            usage_source=quota.source,
            usage_value=json.dumps({"share": quota.share, "renewed": renewed}),
            quota_remaining=round(quota.share * 100) if quota.share is not None else None,
            quota_confidence="REPORTED" if asked else "UNKNOWN" if quota.share is None
            else "OBSERVED",
            quota_status=quota.state.upper(),
            observed_at=quota.at or datetime.now(UTC),
        )
    )  # fmt: skip
    db.commit()


def newest(db: Session, agent: str) -> Quota:
    """The newest answer as it was given, however old it is."""
    return _newest(db, agent) or Quota()


def _newest(db: Session, agent: str, *which: ColumnElement[bool]) -> Quota | None:
    row = (
        db.query(ProviderUsage)
        .join(Provider, Provider.id == ProviderUsage.provider_id)
        .filter(
            Provider.provider_type == agent,
            ProviderUsage.quota_status.in_(("KNOWN", "ZERO", "UNKNOWN")),
            # A clock that ran ahead would hold on to its last answer for days.
            ProviderUsage.observed_at <= datetime.now(UTC) + timedelta(minutes=5),
            *which,
        )
        .order_by(ProviderUsage.observed_at.desc(), ProviderUsage.id.desc())
        .first()
    )
    return _read(row) if row is not None else None


def _read(row: ProviderUsage) -> Quota:
    try:
        facts = json.loads(row.usage_value or "{}")
        found = Quota.model_validate(
            {
                "state": row.quota_status.lower(),
                "share": facts.get("share"),
                "renewed": facts.get("renewed"),
                "at": _utc(row.observed_at),
                "source": row.usage_source,
            }
        )
    except (ValueError, AttributeError):
        return Quota()
    if found.state != "unknown" and found.share is None:
        return Quota(at=found.at, source=found.source)
    ends = _utc(found.renewed) if found.renewed is not None else None
    return found.model_copy(update={"renewed": ends})


def quota_of(db: Session, agent: str) -> Quota:
    """What holds now. A quota that was renewed meanwhile, or an old answer, is unknown again.

    If the agent gave no answer the last time, what it said before still holds for its time.
    """
    now = datetime.now(UTC)
    said = or_(ProviderUsage.quota_status != "UNKNOWN", ProviderUsage.usage_source != ASKED)
    last = _newest(db, agent, said) or newest(db, agent)
    if last.state == "unknown" or last.at is None:
        return last
    over = last.renewed is not None and last.renewed <= now
    # Used up until next month holds that long. "80% left" holds for a day at most.
    old = now - last.at > FORGOTTEN and (last.state == "known" or last.renewed is None)
    return Quota(at=last.at, source=last.source) if over or old else last


CAN_TELL = frozenset({"antigravity", "codex"})  # These tell it without using up a turn.


def about_quota(db: Session, agent: str) -> str:
    """The same in words. "Nobody has asked" is something else than "it gave no answer"."""
    quota = quota_of(db, agent)
    if quota.state != "unknown":
        return quota.in_words()
    if agent not in CAN_TELL:
        return "unknown, it cannot be asked"
    last = _newest(db, agent, ProviderUsage.usage_source == ASKED)
    if last is None:
        return "not asked yet"
    return "asked, it gave no answer" if last.state == "unknown" else "unknown, not asked lately"


def says_the_same_as_before_it_refused(db: Session, agent: str, quota: Quota) -> bool:
    """It had told of the same quota, and refused the task all the same.

    An agent can have several limits and tell only of one. Asked again every half hour, it would
    be tried and refused each time. Another account, or a new period, looks different.
    """
    refused = _newest(db, agent, ProviderUsage.usage_source == REFUSED)
    if refused is None or refused.at is None:
        return False
    newer = ProviderUsage.observed_at > refused.at
    if _newest(db, agent, ProviderUsage.usage_source == WORKED, newer) or _newest(
        db, agent, ProviderUsage.usage_source == ASKED, ProviderUsage.quota_status == "ZERO", newer
    ):
        return False  # It has worked, or told itself that it was used up. That ended the story.
    past = _newest(
        db, agent, ProviderUsage.usage_source == ASKED, ProviderUsage.quota_status == "KNOWN",
        ProviderUsage.observed_at <= refused.at,
    )  # fmt: skip
    if past is None or past.at is None or (quota.share or 0.0) > (past.share or 0.0) + 0.01:
        return False
    if past.renewed is None or quota.renewed is None:
        return past.renewed is quota.renewed
    if abs(past.renewed - quota.renewed) < timedelta(hours=1):
        return True
    # "In five hours", whenever one asks, is no new period either.
    then, now = past.renewed - past.at, quota.renewed - datetime.now(UTC)
    return abs(then - now) < timedelta(minutes=10)


def turns_between(
    db: Session, agent: str, after: datetime | None, until: datetime | None = None
) -> int:
    if after is None:
        return 0
    return (
        db.query(ProviderTurn.id)
        .join(SessionRow, ProviderTurn.session_id == SessionRow.id)
        .join(Provider, SessionRow.provider_id == Provider.id)
        .filter(
            Provider.provider_type == agent,
            ProviderTurn.started_at > after,
            ProviderTurn.started_at <= (until or datetime.now(UTC)),
        )
        .count()
    )


def cost_of_a_turn(db: Session, agent: str) -> float | None:
    """The part of its quota that one turn uses up. ``None`` if nobody has ever measured it.

    Two agents with the same number of turns are not worn out alike: one lost 12% of its quota
    with three turns, and the other one 1% with eight.
    """
    rows = (
        db.query(ProviderUsage)
        .join(Provider, Provider.id == ProviderUsage.provider_id)
        .filter(
            Provider.provider_type == agent,
            ProviderUsage.usage_source == ASKED,
            ProviderUsage.quota_status == "KNOWN",
            ProviderUsage.observed_at > datetime.now(UTC) - LEARNS_FROM,
        )
        .order_by(ProviderUsage.observed_at, ProviderUsage.id)
    )
    told_before = [quota for row in rows if (quota := _read(row)).share is not None and quota.at]
    lost, turns = 0.0, 0
    for before, after in pairwise(told_before):
        drop = (before.share or 0.0) - (after.share or 0.0)
        if drop < -0.005:
            continue  # It was renewed in between, or it is another account.
        if (count := turns_between(db, agent, before.at, after.at)) == 0:
            continue  # The person used it directly. That says nothing about a turn here.
        turns += count
        lost += max(0.0, drop)
    if turns < ENOUGH_TURNS:
        return STARTS_WITH.get(agent)
    return max(lost / turns, LEAST_COST)


def turns_a_day(db: Session, agent: str) -> float | None:
    """How many turns a day are left until the quota is renewed. ``None`` if nobody knows."""
    quota, cost = quota_of(db, agent), cost_of_a_turn(db, agent)
    if quota.state != "known" or quota.share is None or cost is None:
        return None
    left = quota.renewed - datetime.now(UTC) if quota.renewed is not None else timedelta(days=7)
    return quota.share / cost / max(left / timedelta(days=1), 0.25)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value
