# AgentOS — Codex Reviewer handoff template

**Use the existing Codex Reviewer session only:** `01a298a1-6891-7f72-99eb-0e25fe4adf5e`  
**Reviewer mode:** read-only, independent; no implementation.

## Request

Continue as the persistent independent AgentOS Reviewer. Preserve all earlier Stage 0–2 review history and architectural decisions. Stage 2R2 has been accepted by you in the project owner's ChatGPT conversation; that acceptance was not copied into the implementation agent's thread. Please record it as an owner-provided checkpoint if it is not already in this session, without claiming that the 2026-12-21 activity log contains the verdict.

Review the stage and exact scope below against the live repository and the following normative documents:

- `PRODUCTION_ARCHITECTURE.md`
- `PRODUCTION_IMPLEMENTATION_ROADMAP.md`
- `PRODUCTION_GAP_REGISTER.md`
- `PRODUCTION_RELEASE_GATES.md`

## Submission metadata

- Stage / Gate:
- Branch:
- HEAD commit:
- Working tree status:
- Diff summary:
- Scope (`CON-*`):
- Acceptance checks (`G*-*`):
- Stage report:
- Evidence bundle:
- Targeted test commands/results:
- Full test command/result:
- Lint/build/wheel/clean-room results:
- Security review report:
- Code review report:
- Test verifier report:
- Release-gate mapping:

## Required independent review

Inspect the actual source diff and call paths, not only this summary. Verify tests and evidence exist, are current for this checkout, and are not fake/mocked-out success paths. Check for regressions to previously accepted stages and all locked architecture decisions. Identify missing tests or unsupported acceptance claims.

For every issue provide severity (`BLOCKER`, `CRITICAL`, `HIGH`, `MEDIUM`, `LOW`), exact file/line, trigger, impact, root cause, minimal remediation, and required regression test.

Return exactly one top-level verdict:

- `ACCEPTED`
- `REMEDIATION_REQUIRED`
- `INSUFFICIENT_EVIDENCE`
- `BLOCKED`

Do not implement code. Do not infer that a queue/send command means you reviewed the request. Explicitly state what you inspected and any limitations.

## Current-stage request

[Replace this paragraph with the exact stage request and scope. For Stage 3, include `CON-13`, `CON-17`, `CON-21`, `CON-12`, `CON-23` and Gate 4 + Stage 3-owned Gate 1 checks. For Stage 4, include `CON-18`, `CON-20`, `CON-24`, `CON-25`, `CON-26` and Gate 5. For Gate 6/7, list every binary check and sample-project evidence.]
