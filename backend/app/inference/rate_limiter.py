"""Per-provider/model rate-limit tracking, cooldowns, and SQLite event persistence."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.database.models import ModelProfile, Provider, RateLimitEvent
from app.inference.schemas.usage import RateLimitSnapshot

_QUIET = timedelta(seconds=5)


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class RateLimiter:
    def __init__(
        self,
        db: Session | None = None,
        *,
        default_cooldown_seconds: float = 30.0,
        double_repeats: bool = True,
    ) -> None:
        self.db = db
        # Small jobs can go to another model. A senior in the middle of a step waits as long as
        # the provider says, and spreads its requests after that.
        self.double_repeats = double_repeats
        self.default_cooldown_seconds = max(1.0, default_cooldown_seconds)
        self._cooldowns: dict[tuple[str, str | None], datetime] = {}
        self._snapshots: dict[tuple[str, str | None], RateLimitSnapshot] = {}

    def record_snapshot(
        self,
        provider_type: str,
        snapshot: RateLimitSnapshot | None,
        *,
        model_id: str | None = None,
    ) -> None:
        if snapshot is None:
            return
        self._snapshots[(provider_type, model_id)] = snapshot
        self._snapshots[(provider_type, None)] = snapshot

    def record_rate_limit(
        self,
        *,
        provider_type: str,
        model_id: str | None = None,
        limit_type: str = "429",
        response_code: int | None = 429,
        retry_after_seconds: float | None = None,
        snapshot: RateLimitSnapshot | None = None,
    ) -> datetime:
        cooldown_secs = (
            retry_after_seconds
            if retry_after_seconds is not None and retry_after_seconds > 0
            else self.default_cooldown_seconds
        )
        # Retries already failed, so asking again within a second would only fail again.
        cooldown_secs = max(1.0, cooldown_secs)
        until = datetime.now(UTC) + timedelta(seconds=cooldown_secs)
        self._cooldowns[(provider_type, model_id)] = until
        if snapshot is not None:
            self.record_snapshot(provider_type, snapshot, model_id=model_id)

        if self.db is not None:
            provider = (
                self.db.query(Provider)
                .filter(Provider.provider_type == provider_type)
                .one_or_none()
            )
            profile = None
            if provider is not None and model_id is not None:
                profile = (
                    self.db.query(ModelProfile)
                    .filter(
                        ModelProfile.provider_id == provider.id,
                        ModelProfile.model_id == model_id,
                    )
                    .one_or_none()
                )
            self.db.add(
                RateLimitEvent(
                    provider_id=provider.id if provider else None,
                    model_profile_id=profile.id if profile else None,
                    provider_type=provider_type,
                    model_id=model_id,
                    limit_type=limit_type,
                    response_code=response_code,
                    retry_after_seconds=cooldown_secs,
                    snapshot_json=snapshot.model_dump(mode="json") if snapshot else {},
                    observed_at=datetime.now(UTC),
                )
            )
            self.db.commit()
        return until

    def _recorded(self, provider_type: str, model_id: str | None) -> datetime | None:
        """The pause that earlier steps and other windows wrote down.

        Two models of one provider at their limit mean that the account is, so all of its models
        pause. A limit that is there again right after its pause doubles it, because free plans
        count failed requests too.
        """
        if self.db is None:
            return None
        now = datetime.now(UTC)
        rows = (
            self.db.query(RateLimitEvent)
            .filter(
                RateLimitEvent.provider_type == provider_type,
                RateLimitEvent.observed_at > now - timedelta(hours=1),
            )
            .order_by(RateLimitEvent.observed_at)
            .all()
        )
        ends: dict[str | None, datetime] = {}
        seen: dict[str | None, int] = {}
        at_limit: set[str | None] = set()
        for row in rows:
            # A limit that comes back after a time without one is a new one, not a repeated one.
            last = ends.get(row.model_id)
            fresh = last is None or (_ensure_utc(row.observed_at) or now) > last + _QUIET
            seen[row.model_id] = 1 if fresh else seen[row.model_id] + 1
            limited = row.limit_type == "429"
            again = min(seen[row.model_id] - 1, 6) if self.double_repeats and limited else 0
            wait = (row.retry_after_seconds or 0.0) * 2**again
            observed = _ensure_utc(row.observed_at) or now
            ends[row.model_id] = observed + timedelta(seconds=min(wait, 3600.0))
            (at_limit.add if limited else at_limit.discard)(row.model_id)
        active = {model: end for model, end in ends.items() if end > now}
        # Two slow models say nothing about the account. Two models at their limit do.
        account = [end for model, end in active.items() if model is None or model in at_limit]
        if None in active or len(account) > 1:
            return max(account)
        return active.get(model_id)

    def cooldown_until(self, provider_type: str, model_id: str | None = None) -> datetime | None:
        now = datetime.now(UTC)
        candidates = [
            _ensure_utc(self._cooldowns.get((provider_type, model_id))),
            _ensure_utc(self._cooldowns.get((provider_type, None))),
            self._recorded(provider_type, model_id),
        ]
        active = [dt for dt in candidates if dt is not None and dt > now]
        return max(active) if active else None

    def is_available(
        self, provider_type: str, model_id: str | None = None
    ) -> tuple[bool, str | None]:
        until = self.cooldown_until(provider_type, model_id)
        if until is not None:
            return False, f"cooldown_until:{until.isoformat()}"
        snapshot = self._snapshots.get((provider_type, model_id)) or self._snapshots.get(
            (provider_type, None)
        )
        if snapshot is not None:
            if snapshot.rpd_remaining == 0:
                return False, "rpd_exhausted"
            if snapshot.rpm_remaining == 0:
                return False, "rpm_exhausted"
            if snapshot.tpm_remaining == 0:
                return False, "tpm_exhausted"
            if snapshot.tpd_remaining == 0:
                return False, "tpd_exhausted"
        return True, None
