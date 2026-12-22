"""Rehearse an objective: show the steps and who would do them. Nothing is stored or changed."""

from __future__ import annotations

from collections.abc import Iterator

from app.core.roles import READ_ONLY_ROLES
from app.database.models import Task
from app.services.delegated_step_service import suits_free_layer
from app.workforce.orchestrator import _select_workflow_id
from app.workforce.workflows import builtin_workflows


def rehearse(objective: str, workflow_id: str | None = None) -> Iterator[str]:
    """Yield one line per step, in an order that respects what each step waits for."""
    templates = {template.id: template for template in builtin_workflows()}
    if workflow_id is not None and workflow_id not in templates:
        raise ValueError(f"Unknown workflow '{workflow_id}'. Choose: {', '.join(templates)}.")
    template = templates[workflow_id or _select_workflow_id(objective)]
    yield f"Objective: {objective}"
    yield f"Workflow: {template.name}"
    done: set[str] = set()
    remaining = list(template.steps)
    while remaining:
        step = next(item for item in remaining if done.issuperset(item.depends_on))
        remaining.remove(step)
        done.add(step.step_id)
        reads = step.role.value in READ_ONLY_ROLES
        task = Task(name=step.name, description=objective, role_required=step.role.value)
        if not suits_free_layer(task):
            who = "senior coding agent"
        elif reads:
            who = "free model, senior only if it fails"
        elif step.role.value in {"test_engineer", "documentation_writer"}:
            who = "same senior turn as the change, if its files are in scope"
        else:
            who = "senior coding agent, with a draft if a free model is set up"
        effect = "reads only" if reads else "would edit files"
        yield f"Step {len(done)}: {step.name} ({who}, {effect})"
    yield "Simulated only: no agent ran, no file changed, nothing was saved."
