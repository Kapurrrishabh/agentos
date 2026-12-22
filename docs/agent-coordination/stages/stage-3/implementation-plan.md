# Stage 3 — AI/ML Orchestration, Quality Validation & Security Hardening

## Approved scope

Per `PRODUCTION_IMPLEMENTATION_ROADMAP.md` Stage 3: Workstream D (`CON-13`, `CON-17`, `CON-21`) and Workstream A P2 hardening (`CON-12`, `CON-23`). Exit gate is Gate 4; no claim of production readiness.

## Required outcomes

1. Persist truthful senior/provider usage and distinguish observed from unknown usage.
2. Enforce verified tool-call capability; improve structured output validation and escalation; correct intent routing and default-branch detection.
3. Fix capability/event consistency, full-prompt token budgeting, worker backoff concurrency, evidence-based model ranking, escalation propagation, and explicit `MAXIMUM` opt-in.
4. Harden retrieval against SSRF/DNS rebinding/CGNAT/zone IDs, cap streamed response bytes, reject URL userinfo, and quarantine untrusted content.
5. Complete `CON-23` items not already resolved: Chainer verification, honest skipped verification, protected-action approval recheck, file permissions, Cloudflare account validation, and append-only audit/policy separation where Stage 2 schema foundations permit.

## Method

- Obtain design review from the existing independent Reviewer before application changes; record its response without rewriting it. The Reviewer remains an independent reviewer and is not asked to implement code.
- Map every finding to existing implementation and behavior tests before editing; the gap register currently labels the consolidated findings `NOT STARTED`, so source claims alone do not establish completion.
- Implement only missing requirements, preserving locked decisions and the accepted Stage 2R2 behavior.
- Add production-path regression tests for each finding and run focused plus complete verification.
- Review Gate 4 criteria G4-01 through G4-06 and record any live-only criterion that remains unrun.
- Reviewer threshold recommendations are in `../reviews/stage-3-threshold-review-01.md`. Use those as initial caps/defaults; do not raise caps without owner approval. They are recommendations, not Gate acceptance.
- Submit the completed Stage 3 diff to the existing Reviewer. Stage 4 starts only after explicit acceptance.

## Initial prerequisite check

Stage 2R2 is independently accepted. The codebase contains Stage 0/1 security and database foundations and Stage 2 workflow/policy work, but the available reviewer verdict is specifically limited to Stage 2R2. Verify required Stage 3 dependencies from runtime behavior as part of this stage; do not infer Gate 1–3 passes from status labels.

## Design review request

The Stage 3 design request is recorded separately at `design-review-request.md`. Implementation remains in discovery/planning until the Reviewer provides design feedback; independent code review remains mandatory after implementation.

