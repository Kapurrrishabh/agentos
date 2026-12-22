# Reusable Workflows

`WorkflowEngine` (`backend/app/workforce/workflows.py`) ships 8 built-in templates layered directly on SQLite `Task` + `TaskDependency`:

1. `feature_development`
2. `bug_investigation_repair`
3. `architecture_research_design`
4. `large_refactoring`
5. `test_generation_coverage`
6. `security_review`
7. `documentation_generation`
8. `release_preparation`

Custom workflows proposed from natural language (`propose_custom_workflow()`) require explicit approval before saving to `<project>/.agentos/workflows/<id>.json`.
