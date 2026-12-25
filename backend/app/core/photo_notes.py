"""Where notes about photos of the person belong, and who may read them."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.database.models import Artifact, Task

PHOTO_NOTES = "photo_notes"  # The kind of record.
PHOTOS_CHOSEN = "photos_chosen"  # Those that stood in the question to which the person said yes.
PHOTOS_UNSEEN = "photos_unseen"  # Named in a request, and nobody has looked at them.


def top_of(db: Session, task: Task) -> Task:
    """The request that a step, or a job of a step, belongs to."""
    for _level in range(8):
        above = db.get(Task, task.parent_task_id) if task.parent_task_id else None
        if above is None:
            return task
        task = above
    return task


def has_photo_notes(db: Session, task_id: str | None) -> bool:
    """Whether words about a photo can stand in what this task sends."""
    task = db.get(Task, task_id) if task_id else None
    if task is None:
        return False
    row = (
        db.query(Artifact)
        .filter_by(task_id=top_of(db, task).id, artifact_type=PHOTO_NOTES)
        .first()
    )
    return row is not None and bool((row.metadata_json or {}).get("notes"))
