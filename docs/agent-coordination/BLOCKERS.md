# Blockers

## Resolved in Gate 2 / Gate 2R1 (2026-12-21, pending Turn 13 Reviewer verdict)

- ~~`pip check` pin drift~~ → Fixed (`rich>=13.9,<16`, `pytest>=8.3,<10`); `pip check` exits `0`.
- ~~`alembic upgrade head --sql` failing~~ → Fixed via `context.is_offline_mode()` guards (33 `CREATE TABLE`s, exit `0`).
- ~~Installed wheel missing Alembic~~ → Bundled 14 files under `share/agentos/`.
- ~~`session_scope` absent~~ → Added transactional isolated `session_scope(...)`.
- ~~`DatabaseBackupService` / CLI backup & restore missing~~ → Implemented with stale `-wal`/`-shm` cleanup.
- ~~Silent runtime `create_all()`~~ → Removed (`no_runtime_create_all=OK`).
- ~~Turn 12 HIGH: `db_upgrade()` & `backup.restore()` lock bypass/TOCTOU~~ → Fixed via exclusive `DatabaseAccessLock` acquired before `backup_with_held_lock()` and held through migration/restore (`DESTINATION_IN_USE` on busy).
- ~~Turn 12 MEDIUM: Fresh `db upgrade` `0o644` DB + silent chmod errors~~ → Fixed via `ensure_private_db_file()`, `os.umask(0o077)`, and fail-closed `DATABASE_PERMISSION_ENFORCEMENT_FAILED`. Clean-room verified `BEFORE_DOCTOR home_mode=0o700 db_mode=0o600`.
- ~~Turn 12 MEDIUM (`G2-03`): `prompt_toolkit` & clean-room venv~~ → Owner-approved `prompt_toolkit>=3.0,<4` declared & installed (`3.0.53`); clean-room Python 3.13 venv outside `~/Desktop` verified (CLI + piped + real PTY).
- ~~Turn 12 MEDIUM (`G2-04`): Hash-verified lockfile & `pip-audit`~~ → Generated `backend/requirements.lock` (`32` SHA-256 hashed packages, dry-run exit `0`); `pip-audit`: `0` vulns.
- ~~Turn 13 HIGH (`G2R1-01`): `create_agentos_engine()` lock leak on permission failure~~ → Fixed in `backend/app/database/session.py:120-155`; regression test verifies `reason_code`, `Engine.dispose()`, and immediate nonblocking `LOCK_EX` acquisition.
- ~~Stage 3 / Gate 4 Owner Thresholds~~ → Owner approved all 5/5 recommended initial contract thresholds (`reviews/stage-3-threshold-review-01.md`).

## Open Blockers & Sequenced Work

- ~~**`B18 / G1-11` (Gate 1)**~~ → **`APPROVED` / CLOSED** (Turn 16, `reviews/gate-1-b18r1-review-01.md`, rev `c9d7e4f6a810`, 3 strict triggers incl. `BEFORE INSERT` anti-replace, no `IF NOT EXISTS`, `11/11` immutability tests). Non-DB Gate 1 items (`G1-12` SSRF in Stage 3, live `G1-02` in Gate 7) remain tracked.
- ~~**Stage 2 / Gate 3 (`G3-01..G3-09`)**~~ → **APPROVED**, independently rerun by Reviewer (see `reviews/gate-3-review-03.md`).
- ~~**Ruff warnings in migrations**~~ → fixed (2026-12-22); Ruff is clean for `app` and `alembic`.
- **Gate 7 (2026-12-22), waits for the owner:** free memory (a local model needs 3 GB), a hosted free account, and senior quota. Antigravity reported a reset in about 100 hours, so around 2026-12-26.
