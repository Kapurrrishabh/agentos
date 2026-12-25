"""Issues of a project: what reviews, checks and the person found, until a fix is proven.

States: OPEN, IN_PROGRESS (an agent corrects it), FIXED_PENDING_VERIFICATION, VERIFIED, REOPENED.
Nothing is deleted. A state only moves on evidence: a new version of the change, a check that
passes, a review that no longer finds it, or the approval of the person who reported it.
"""

from __future__ import annotations

import hashlib
import re

from sqlalchemy.orm import Session

from app.database.models import IntegrationProposal, ProjectIssue, Task
from app.security.redaction import SecretRedactor

OPEN, IN_PROGRESS, FIXED = "OPEN", "IN_PROGRESS", "FIXED_PENDING_VERIFICATION"
VERIFIED, REOPENED = "VERIFIED", "REOPENED"
UNSOLVED = (OPEN, IN_PROGRESS, FIXED, REOPENED)

FINDING_FORMAT = (
    "List every problem on a line of its own, exactly like this: "
    "FINDING: high|medium|low | <file, or -> | <what is wrong>. "
    "If you found no problem, write FINDING: none."
)
_FINDING = re.compile(
    r"^[\s*_`>#.)\d-]*FINDING[*_`]*\s*:[*_`\s]*(high|medium|low)[*_`\s]*\|([^|\n]*)\|(.+)$",
    re.M | re.I,
)
_NO_FINDING = re.compile(r"^[\s*_`>#.)\d-]*FINDING[*_`]*\s*:[*_`\s]*none\b", re.M | re.I)


def _key(*parts: str) -> str:
    text = "\0".join(re.sub(r"\W+", " ", part.lower()).strip() for part in parts)
    return hashlib.sha256(text.encode()).hexdigest()[:24]


def report_issue(
    db: Session,
    *,
    project_id: str,
    key: str,
    source: str,
    title: str,
    severity: str = "medium",
    task_id: str | None = None,
    detail: str = "",
    files: list[str] | None = None,
    fact_kind: str = "observed",
    revision: str | None = None,
) -> ProjectIssue:
    """Add an issue, or reopen the known one if it is back."""
    redact = SecretRedactor().redact_text
    row = db.query(ProjectIssue).filter_by(project_id=project_id, issue_key=key).one_or_none()
    if row is None:
        row = ProjectIssue(
            project_id=project_id,
            task_id=task_id,
            issue_key=key,
            source=source,
            severity=severity,
            title=redact(title.strip())[:300],
            detail=redact(detail)[:4000],
            files_json=list(files or []),
            state=OPEN,
            fact_kind=fact_kind,
            revision=revision,
        )
        db.add(row)
    elif row.state in {FIXED, VERIFIED}:
        row.state, row.evidence, row.revision = REOPENED, "It was found again.", revision
        row.detail = redact(detail)[:4000] or row.detail
    db.flush()
    return row


def _of_change(db: Session, change: Task, states: tuple[str, ...]) -> list[ProjectIssue]:
    return (
        db.query(ProjectIssue)
        .filter(ProjectIssue.task_id == change.id, ProjectIssue.state.in_(states))
        .all()
    )


def _move(rows: list[ProjectIssue], state: str, evidence: str, revision: str | None = None) -> None:
    for row in rows:
        row.state, row.evidence = state, evidence
        row.revision = revision or row.revision


def issues_from_review(
    db: Session, review: Task, output: str, proposal: IntegrationProposal | None
) -> list[ProjectIssue]:
    """Keep the findings of a review. Earlier ones that it no longer has are proven fixed."""
    findings = [
        (severity.lower(), place.strip(" `*-"), what.strip(" `*"))
        for severity, place, what in _FINDING.findall(output)
    ]
    about = proposal.task_id if proposal is not None else review.id
    revision = proposal.head_commit if proposal is not None else None
    found = [
        report_issue(
            db,
            project_id=review.project_id,
            key=f"review:{about}:{_key(place, what)}",
            source=review.role_required,
            title=what,
            severity=severity,
            task_id=about,
            files=[place] if place else [],
            fact_kind="reviewer-verified",
            revision=revision,
        )
        for severity, place, what in findings
    ]
    change = db.get(Task, about)
    if change is not None and (findings or _NO_FINDING.search(output)):
        kept = {row.id for row in found}
        gone = [
            row
            for row in _of_change(db, change, (FIXED,))
            if row.id not in kept and row.source == review.role_required
        ]
        _move(gone, VERIFIED, f"Review {review.id[:8]} does not find it any more.", revision)
    db.commit()
    return found


def issues_from_checks(db: Session, proposal: IntegrationProposal) -> None:
    """Follow the project's own checks. The caller commits."""
    checks = (proposal.verification_json or {}).get("checks") or []
    for check in checks:
        key = f"check:{proposal.task_id}:{check.get('check_type')}"
        if check.get("check_type") == "condition":
            # Each one is a thing of its own. One that passes says nothing about another.
            # By its exact words: "contains '€'" and "contains '$'" differ only in a sign.
            words = str(check.get("command"))
            key += f":{hashlib.sha256(words.encode()).hexdigest()[:24]}"
        status = str(check.get("status"))
        if status == "FAILED":
            report_issue(
                db,
                project_id=proposal.project_id,
                key=key,
                source="checks",
                title=f"{check.get('check_type')} fails: {check.get('command')}",
                severity="high",
                task_id=proposal.task_id,
                files=list(proposal.changed_files_json or [])[:20],
                revision=proposal.head_commit,
            )
        elif status == "PASSED":
            known = db.query(ProjectIssue).filter_by(project_id=proposal.project_id, issue_key=key)
            rows = [row for row in known if row.state != VERIFIED]
            _move(rows, VERIFIED, "The check passes.", proposal.head_commit)
    conditions = [item for item in checks if item.get("check_type") == "condition"]
    if conditions and all(item.get("status") == "PASSED" for item in conditions):
        # Until December 2026 all conditions of a task shared this one.
        old = f"check:{proposal.task_id}:condition"
        known = db.query(ProjectIssue).filter_by(project_id=proposal.project_id, issue_key=old)
        rows = [row for row in known if row.state != VERIFIED]
        _move(rows, VERIFIED, "All conditions are met.", proposal.head_commit)


def issue_from_person(db: Session, proposal: IntegrationProposal, reason: str) -> None:
    """What the person gave as the reason for a rejection. The caller commits."""
    report_issue(
        db,
        project_id=proposal.project_id,
        key=f"person:{proposal.task_id}:{_key(reason)}",
        source="person",
        title=reason,
        severity="high",
        task_id=proposal.task_id,
        files=list(proposal.changed_files_json or [])[:20],
        fact_kind="user-provided",
        revision=proposal.head_commit,
    )


def correction_started(db: Session, change: Task) -> None:
    _move(_of_change(db, change, (OPEN, REOPENED)), IN_PROGRESS, "An agent corrects it.")
    db.commit()


def new_version(db: Session, change: Task, revision: str) -> None:
    """The change was corrected. Whether that solved the issue is still to be shown."""
    rows = [row for row in _of_change(db, change, (IN_PROGRESS,)) if row.source != "checks"]
    _move(rows, FIXED, "The change was corrected. Not verified yet.", revision)


def change_merged(db: Session, change: Task, revision: str) -> None:
    """The person looked at the change again and approved it."""
    rows = [row for row in _of_change(db, change, (FIXED,)) if row.source == "person"]
    _move(rows, VERIFIED, "Approved and merged by the person who reported it.", revision)


def change_undone(db: Session, change: Task, by: str) -> None:
    rows = _of_change(db, change, (FIXED, VERIFIED))
    _move(rows, REOPENED, f"The change was taken back by commit {by[:12]}.", by)
