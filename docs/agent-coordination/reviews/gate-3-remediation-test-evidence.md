# Gate 3 Remediation Test Evidence

**Environment:** Writable Coder workspace, project root `/Users/rishabhkapur/Desktop/agentos`, Python 3.13 venv `backend/.venv`; isolated pytest state under `/tmp`.

## Focused regressions

Command: `PYTHONDONTWRITEBYTECODE=1 AGENTOS_HOME=/tmp/agentos-gate3-remediation backend/.venv/bin/pytest backend/app/tests/test_milestone3_planner_scheduler.py::test_dag_scheduler_does_not_swallow_non_cancel_base_exception backend/app/tests/test_stage2_gate3_reliability.py::test_structured_logger_rejects_symlink_without_writing_through -q -p no:cacheprovider --basetemp=/tmp/agentos-gate3-remediation-tmp`

Output: `2 passed in 0.78s`.

## Focused Gate 3 and scheduler suites

Command: `PYTHONDONTWRITEBYTECODE=1 AGENTOS_HOME=/tmp/agentos-gate3-remediation backend/.venv/bin/pytest backend/app/tests/test_stage2_gate3_reliability.py backend/app/tests/test_milestone3_planner_scheduler.py -q -p no:cacheprovider --basetemp=/tmp/agentos-gate3-remediation-targeted`

Output: `40 passed in 8.51s`.

## Full suite

Command: `PYTHONDONTWRITEBYTECODE=1 AGENTOS_HOME=/tmp/agentos-gate3-final backend/.venv/bin/pytest backend/app/tests -q -p no:cacheprovider --basetemp=/tmp/agentos-gate3-final-tmp`

Output:

```text
...................................................s................ [ 12%]
.......s................................................................ [ 24%]
............................................. [ 36%]
........................................................................ [ 48%]
........................................................................ [ 61%]
........................................................................ [ 73%]
.................................................. [ 85%]
................................................... [ 97%]
............                                                             [100%]
=========================== short test summary info ============================
SKIPPED [1] backend/app/tests/test_milestone4_real_provider.py:27: Set AGENTOS_REAL_M4_TEST=1 to run disposable real-provider DAG tests
SKIPPED [1] backend/app/tests/test_milestone6_inference.py:655: Set AGENTOS_REAL_M6_OLLAMA_TEST=1 to run a real local Ollama gemma3:1b smoke test
586 passed, 2 skipped in 108.69s (0:01:48)
```

## Static and database checks

Command: `PYTHONDONTWRITEBYTECODE=1 backend/.venv/bin/ruff check backend/app; git diff --check; shasum -a 256 backend/agentos.db; sqlite3 -readonly backend/agentos.db 'PRAGMA integrity_check; SELECT version_num FROM alembic_version; SELECT count(*) FROM sqlite_master WHERE type="table" AND name NOT LIKE "sqlite_%";'`

Output:

```text
All checks passed!
459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458  backend/agentos.db
ok
a7b5c2d4e608
31
```

