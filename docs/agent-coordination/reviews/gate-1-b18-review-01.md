# Gate 1 `G1-11` / `B18` Independent Review — Turn 15

**Source:** Persistent Codex Reviewer session `01a298a1-6891-7f72-99eb-0e25fe4adf5e`  
**Verdict:** **`CHANGES_REQUIRED`** (`G1-11/B18-01`, HIGH — `INSERT OR REPLACE` / `REPLACE INTO` bypass + `CREATE TRIGGER IF NOT EXISTS` silent acceptance)

---

## Verdict: `CHANGES_REQUIRED`

The B18 migration is linear and its direct `UPDATE`/`DELETE` triggers work, but `audit_logs` is still mutable through SQLite’s `INSERT OR REPLACE` conflict path. **Gate 1’s DB immutability criterion is not closed.**

## Independent verification

| Check | Observed result | Exit |
|---|---|---:|
| Alembic heads | `c9d7e4f6a810 (head)` | 0 |
| Offline `alembic upgrade head --sql` | Exit 0; both triggers and two `AUDIT_LOG_APPEND_ONLY` occurrences present | 0 |
| Ruff on application, Alembic environment, and edited migrations | `All checks passed!` | 0 |
| B18 tests | `7 passed in 1.25s` | 0 |
| Targeted B18, Alembic URL, and Stage 1 DB tests | `68 passed in 13.79s` | 0 |
| Full suite | `548 passed, 2 skipped in 54.06s`; skips were the two opt-in real-provider tests | 0 |
| `git diff --check` | Clean | 0 |
| Live DB, read-only before and after | SHA-256 `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`; 31 tables; revision `a7b5c2d4e608`; integrity `ok`; mode `0o644` | 0 |

The migration’s revision is `c9d7e4f6a810`, directly after `b8c6d3e5f709`; no existing migration was edited. I also verified the policy-loading path ignores `routing_mode_changed` audit rows and returns the configured mode, or fails closed when policy loading warns.

## Finding

**G1-11/B18-01 — HIGH — `INSERT OR REPLACE` replaces existing audit rows**

In [c9d7e4f6a810_audit_log_append_only.py](/Users/rishabhkapur/Desktop/agentos/backend/alembic/versions/c9d7e4f6a810_audit_log_append_only.py:19), the migration creates update and delete triggers. SQLite’s `REPLACE` conflict action can delete a conflicting row without firing delete triggers unless recursive triggers are enabled. A disposable DB upgraded through this migration reproduced the bypass:

```text
replace_result=SUCCEEDED
stored_action=new
```

This replaces the prior immutable audit entry while both current triggers remain installed. The existing seven tests do not cover this conflict-resolution path.

The migration also uses `CREATE TRIGGER IF NOT EXISTS`. If a database at the predecessor revision already contains a same-named but weaker trigger, the migration silently accepts it instead of installing the required trigger. That needs fail-closed handling as part of this remediation.

### Required remediation

In the new B18 revision:

1. Add a `BEFORE INSERT` trigger that aborts with `AUDIT_LOG_APPEND_ONLY` when `NEW.id` already exists. This must reject duplicate-ID `INSERT OR REPLACE` and `REPLACE INTO` before replacement can occur.
2. Remove `IF NOT EXISTS` from trigger creation so a name collision stops the migration instead of silently accepting an unknown definition.
3. Keep the existing `BEFORE UPDATE` and `BEFORE DELETE` protections and keep downgrade limited to dropping the migration’s triggers.

Add these regression tests:

- `test_audit_log_insert_or_replace_cannot_replace_existing_row`
- `test_audit_log_replace_into_cannot_replace_existing_row`
- `test_audit_log_upsert_update_cannot_mutate_existing_row`
- `test_b18_migration_fails_closed_on_trigger_name_collision`

Each replacement/upsert test should assert the stable error and verify the original row is unchanged. The collision test should seed a disposable DB at `b8c6d3e5f709` with a same-named incorrect trigger, then verify migration fails without advancing the revision or changing audit rows.

**Acceptance:** all mutation forms leave existing audit rows unchanged; expected triggers are installed on clean fresh and predecessor-revision databases; trigger-name collisions fail closed; offline SQL emits the new insert guard; targeted and full suites pass; the live DB hash stays unchanged.

## Exact invariants

- Branch: `main`
- HEAD: `39acf93f35f25e9ccad4f5f6379704a0fe559c34`
- Rescue ref: `e157fd06c1a41d65db34badbbb3c516ebbe4164d`
- Live DB SHA-256: `459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`

The B18 report’s trigger, migration, and test evidence is reproducible for the tested cases, but it does not establish complete append-only behavior. Other Gate 1 items, including G1-12 SSRF and live G1-02 checks, remain separate and unclosed.
