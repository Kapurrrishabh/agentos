# Stage 1 / Gate 2R1 Independent Review — Turn 13

**Source:** Persistent Codex Reviewer session `01a298a1-6891-7f72-99eb-0e25fe4adf5e`  
**Verdict:** **`CHANGES_REQUIRED`** (one remaining defect: `G2R1-01`, HIGH — shared DB lock leak in `create_agentos_engine()` when permission enforcement fails)

---

## Verdict: `CHANGES_REQUIRED`

Gate 2R1 is **not approved**. I found one remaining lock-release defect in `create_agentos_engine()`.

## Independent verification

| Check | Observed result | Exit |
|---|---|---:|
| `git branch --show-current`; `git rev-parse HEAD`; `git rev-parse rescue/phase45-accidental-commit` | `main`; `39acf93f35f25e9ccad4f5f6379704a0fe559c34`; `e157fd06c1a41d65db34badbbb3c516ebbe4164d` | 0 |
| `git diff --check` | Clean | 0 |
| Alembic migration count | `11` | 0 |
| Live DB, opened with `mode=ro` | SHA-256 `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`; `31` tables; revision `a7b5c2d4e608`; integrity `ok`; mode `0o644` | 0 |
| `backend/.venv/bin/pip check` | `No broken requirements found.` | 0 |
| Ruff on `app/`, `alembic/env.py`, and five edited migrations | `All checks passed!` | 0 |
| `alembic upgrade head --sql` | Exit 0; `33` `CREATE TABLE` statements, including `verification_command_approvals` | 0 |
| Runtime `create_all()` source search | No non-test calls found | 0 |
| Targeted Stage 1/Gate 2 and Stage 2 tests | `95 passed in 17.58s` | 0 |
| Full suite | `540 passed, 2 skipped in 60.83s`; both skips were opt-in real-provider tests | 0 |
| Installed CLI from `/private/tmp`, using disposable `AGENTOS_HOME` | Upgrade reached `b8c6d3e5f709`; DB mode was `0o600` before `doctor`; integrity `ok`; doctor exit 0; `/private/tmp/agentos.db` absent | 0 |

I inspected `backend/requirements.lock`: it has 32 pinned requirements and 32 SHA-256 hashes. The submitted `pip-audit` JSON lists 32 dependencies with empty vulnerability lists. I did not rerun `pip-audit`. The rebuilt wheel’s metadata declares `prompt-toolkit`, and its archive contains Alembic resources. The reported clean-room venv at `/private/tmp/agentos_cleanroom_py313` was absent, so I could not rerun commands from that exact environment; I did verify the installed CLI using the project venv and disposable application data.

## Finding

**G2R1-01 — HIGH — shared database lock leaks when engine setup fails**

In [session.py](/Users/rishabhkapur/Desktop/agentos/backend/app/database/session.py:127), `create_agentos_engine()` attaches the shared lock and then calls `enforce_db_file_permissions()` before installing its dispose wrapper. If permission enforcement raises, the function exits without releasing the lock.

I reproduced this with a disposable `AGENTOS_HOME` and mocked permission failure:

```text
engine_creation=permission_error
exclusive_after_failed_engine=DESTINATION_IN_USE
```

The failed engine setup therefore leaves a shared lock held. In a long-running process, that can prevent later `db upgrade` or `restore` operations until the process exits.

### Required correction

In `backend/app/database/session.py`, put all setup after acquiring the shared lock—engine creation, permission enforcement, lock attachment, and disposal-wrapper setup—inside one exception-safe ownership scope.

On any setup failure:

1. Dispose a constructed engine on a best-effort basis.
2. Release the lock exactly once in `finally`.
3. Re-raise the original setup exception without letting cleanup mask it.

Add `test_create_agentos_engine_releases_lock_when_permission_enforcement_fails`. It must verify that the original `DatabasePermissionError` is raised and that a nonblocking exclusive lock can immediately be acquired afterward. Also verify disposal on post-creation setup failure if the implementation needs a separate test.

**Acceptance:** the regression test fails on the current implementation and passes after the fix; the targeted and full test suites pass; Ruff and `git diff --check` are clean; the live database hash remains unchanged.

`G1-11` / `B18` append-only `AuditLog` triggers remain tracked separately and do not block Gate 2. This verdict does not authorize Gate 3 work.

I queued this review for the Coder session `01a29928-61d4-7723-9ad1-695237e54a7f`; `codex queue` confirmed delivery with message ID `01a299b3-23ce-7810-a871-c410ac06ba9c`.
