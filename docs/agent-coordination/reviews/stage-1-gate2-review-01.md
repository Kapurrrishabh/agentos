# Stage 1 / Gate 2 Independent Review — Turn 12

**Source:** Persistent Codex Reviewer session `01a298a1-6891-7f72-99eb-0e25fe4adf5e`  
**Timestamp:** `2026-12-21T17:28:56.946Z`  
**Verdict:** **`CHANGES_REQUIRED — Gate 2 is not approved.`**  
**Delivery note:** Retrieved verbatim from rollout `rollout-2026-12-21T18-14-05-01a298a1-6891-7f72-99eb-0e25fe4adf5e.jsonl` (queued Turn 12 ID `01a2999e-1377-7013-acde-b9786c760a15`).

---

# Stage 1 / Gate 2 independent review

## Verdict

**CHANGES_REQUIRED — Gate 2 is not approved.**

The targeted and full suites pass, but independent checks found that `db upgrade` ignores the advisory DB lock and creates a fresh database with mode `0644` before `doctor` runs. In addition, G2-03 and G2-04 remain partial against the gate’s explicit criteria.

## Independent verification

| Check | Observed result | Exit |
|---|---|---:|
| `backend/.venv/bin/pip check` | `No broken requirements found.` (pip also warned its cache directory is not writable and disabled the cache) | 0 |
| `alembic -c alembic.ini upgrade head --sql` | Generated offline SQL; `create_table_count=33`, `verification_approval_matches=3`, `has_alembic_version=True` | 0 |
| Runtime `create_all()` search | `no_runtime_create_all=OK` | 0 |
| Migration count | 11 files | 0 |
| Ruff on app, Alembic env, and five edited migrations | `All checks passed!` | 0 |
| Targeted Stage 1/Gate 2 and related tests | `86 passed in 14.59s` | 0 |
| Full suite | `531 passed, 2 skipped in 64.36s`; skips were the documented opt-in real-provider and Ollama tests | 0 |
| Installed wheel from `/private/tmp` | `db upgrade` reached `b8c6d3e5f709`; `doctor` exited 0; `/private/tmp/agentos.db` absent | 0 |
| Installed DB immediately after upgrade, before `doctor` | Revision `b8c6d3e5f709`, integrity `ok`, mode **`0o644`**. After `doctor` opened it, mode was `0o600`. | — |
| Upgrade while shared DB lock held | `shared_lock_held=True`, `db_upgrade_exit=0`, DB reached `b8c6d3e5f709` | 0 |
| `git diff --check` | `git_diff_check_exit=0` | 0 |
| Live `backend/agentos.db`, read-only | SHA-256 `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`; 31 tables; revision `a7b5c2d4e608`; integrity `ok`; mode `0o644` | 0 |

The live DB hash and contents were unchanged. I did not alter its mode. That repo-local legacy DB remains `0644`; the Stage 1 policy requires preserving legacy DBs unless explicitly imported or otherwise authorized.

## Findings

### HIGH — Maintenance commands bypass the exclusive database lock

[cli.py](/Users/rishabhkapur/Desktop/agentos/backend/app/cli.py:212) creates a pre-upgrade backup and then calls Alembic directly without acquiring an exclusive `DatabaseAccessLock`. Alembic’s engine does not use the AgentOS engine lock hooks. I verified that an upgrade succeeds while a shared lock is held.

[backup.py](/Users/rishabhkapur/Desktop/agentos/backend/app/database/backup.py:137) has a related restore race: it backs up the current destination under a shared lock, releases that lock, and only then acquires the exclusive lock. A session can write between those operations, after which restore may replace the DB without the latest state being in the protective backup.

**Required correction:** Acquire the exclusive maintenance lock before backup and hold it through migration or restore. Use an internal “backup under held lock” operation so the maintenance path does not deadlock by reacquiring a shared lock. If the lock cannot be acquired, return `DESTINATION_IN_USE` before creating a backup or changing the DB.

**Regression tests:**

- `test_db_upgrade_refuses_when_shared_locked`
- `test_upgrade_holds_exclusive_lock_through_backup_and_migration`
- `test_restore_refuses_when_shared_locked_without_side_effects`
- `test_restore_snapshot_captures_latest_state`

### MEDIUM — Fresh `db upgrade` does not enforce restrictive file permissions

The installed-wheel upgrade created a database with mode `0644`. The mode became `0600` only after `doctor` opened it. `db_upgrade()` calls Alembic directly, bypassing `create_agentos_engine()`’s permission enforcement. In addition, [session.py](/Users/rishabhkapur/Desktop/agentos/backend/app/database/session.py:15) silently ignores chmod failures, so a permission failure can go unreported.

**Required correction:** Ensure the DB is created privately before migration, use a restrictive `umask` during Alembic work, and enforce `0600` on the DB and any WAL/SHM sidecars immediately after migration and on failure cleanup. Make inability to establish required permissions fail closed with a stable reason code such as `DATABASE_PERMISSION_ENFORCEMENT_FAILED`. Keep app-data directories at `0700`.

**Regression tests:**

- `test_db_upgrade_immediately_sets_private_modes`
- `test_db_upgrade_sets_wal_shm_modes_before_doctor`
- `test_permission_enforcement_failure_fails_closed`

### MEDIUM — G2-03 does not meet the locked packaging criterion

`prompt_toolkit` is absent from the venv and is not declared as a core dependency in `backend/pyproject.toml`. The clean-room Python 3.13 installation outside `~/Desktop` was not run. Gate 2’s G2-03 explicitly requires both the core dependency and clean-room installation. The current project decision also identifies it as a core CLI dependency.

**Required correction:** Once the required dependency artifact/network access is authorized, declare and install `prompt_toolkit` as a core dependency, build the wheel, then install it into a brand-new Python 3.13 venv outside `~/Desktop` and test from an unrelated working directory. Until then, mark G2-03 incomplete; do not claim Gate 2 approval.

**Regression checks:**

- `test_prompt_toolkit_declared_as_core_dependency`
- `test_cleanroom_wheel_install_has_prompt_toolkit`
- Clean-room CLI invocation from an unrelated CWD with interactive and non-TTY fallback checks.

### MEDIUM — G2-04 supply-chain evidence is incomplete

`pip check` passes, but no hash-verified lockfile is present and neither lockfile generation nor `pip-audit` was run. G2-04 requires a hash-verified lockfile and either a clean high/critical audit or a documented accepted exception.

**Required correction:** Produce a hash-verified lockfile and run `pip-audit` against the locked environment. Record its exact result, or document an owner-accepted CVE exception as permitted by the gate. Offline limitations are not passing evidence.

## Gate disposition and caveats

- **G2-01:** Pass based on canonical path/import tests.
- **G2-02:** Pass for offline SQL generation and removal of runtime `create_all()`; the offline run emitted 33 `CREATE TABLE` statements.
- **G2-03:** **Incomplete; blocks Gate 2.**
- **G2-04:** **Incomplete; blocks Gate 2.**
- **G2-05:** The round-trip test passes, but the maintenance-lock race remains a required correction.
- **G2-06:** **Fails:** fresh installed-wheel `db upgrade` produced a `0644` DB before `doctor`.
- **G2-07:** The isolated upgrade/restore test passes, but the lock bypass remains a required correction.

G1-11/B18 append-only audit triggers are outside Gate 2, so they do not independently block Gate 2. They remain required before Gate 1 closure. The two skipped live-provider tests are documented opt-in checks and do not block this Gate 2 verdict.

## Exact invariants

- Branch: `main`
- HEAD: `39acf93f35f25e9ccad4f5f6379704a0fe559c34`
- Rescue ref: `e157fd06c1a41d65db34badbbb3c516ebbe4164d`
- Live DB SHA-256: `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`
- Live DB: 31 tables, Alembic revision `a7b5c2d4e608`, integrity `ok`

I attempted to notify the existing Coder thread with this verdict and remediation plan, but the Codex TUI transport at `127.0.0.1:53094` was unavailable. Delivery was not confirmed; this response is the complete review record in this session.
