# Milestone 3 Checklist

- [x] Natural-language objective intake is exposed by `run` and `tasks plan`.
- [x] Pydantic schemas validate task structure and dependencies.
- [x] Dependency cycles and unknown task IDs are rejected.
- [x] Parallelisable tasks are identified in the plan.
- [x] Ready tasks are prioritized deterministically.
- [x] DAG execution uses a maximum of two workers by default.
- [x] Provider assignment remains outside the planner.
- [x] Task state transitions are persisted.
- [x] Execution checkpoints are persisted.
- [x] Pause, resume, cancel and retry CLI commands exist.
- [x] Failed tasks are requeued within the bounded retry limit.
- [x] Task graph table and Mermaid visualization exist.
- [x] Mock planner and scheduler tests pass.
- [x] Full existing test suite passes.
- [ ] Real-provider Milestone 3 smoke test (deferred to explicit opt-in validation).
