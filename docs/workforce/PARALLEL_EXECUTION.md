# Parallel Execution

`ParallelWorkforceRunner` (`backend/app/workforce/parallel.py`) executes independent ready DAG tasks truly concurrently using `asyncio.create_task` while preserving:

- `DAGScheduler.validate_project_graph()` cycle detection
- Strict `TaskDependency` prerequisite ordering
- `AdaptiveResourceManager` admission control (per-category, per-provider, per-model, per-project limits)
- Automatic sequencing of tasks with overlapping `write_paths` (`WorkforceManager.sequence_overlapping_tasks()`)
- Per-task timeouts, bounded retries, SQLite `TaskCheckpoint` records, and isolated single-task cancellation
- Honest `execution_mode` labeling (`simulated_capacity` vs `real_provider`)
