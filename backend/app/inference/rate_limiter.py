"""Per-provider/model rate-limit tracking, cooldowns, and SQLite event persistence."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.database.models import ModelProfile, Provider, RateLimitEvent
from app.inference.schemas.usage import RateLimitSnapshot


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class RateLimiter:
    def __init__(
        self, db: Session | None = None, *, default_cooldown_seconds: float = 30.0
    ) -> None:
        self.db = db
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

    def cooldown_until(self, provider_type: str, model_id: str | None = None) -> datetime | None:
        now = datetime.now(UTC)
        candidates = [
            _ensure_utc(self._cooldowns.get((provider_type, model_id))),
            _ensure_utc(self._cooldowns.get((provider_type, None))),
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
