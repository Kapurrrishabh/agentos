# Review of the corrected architecture, round 1 (2026-12-22, night)

Two independent internal reviewers (subagents, by owner instruction in place of Codex). **This is not Codex acceptance.** They read the code in copies of the working tree at HEAD `39acf93` plus uncommitted work, with stand-in agents and models. Both verdicts: **REMEDIATION_REQUIRED**.

## Security, testing and reliability

3 HIGH, 10 MEDIUM, 1 LOW, and gaps in the tests. Recorded as `F-40` to `F-54`. All HIGH and MEDIUM findings were proven with a reproduction.

| Gate check | Result in round 1 | Because of |
|---|---|---|
| G1-07, G1-10 | FAIL | Free models could read secrets (`F-41`) |
| G3-01 | FAIL | Cancelled subtasks, colliding events (`F-47`, `F-51`) |
| G3-02 | FAIL | Cancelled subtasks (`F-47`) |
| G3-05 | FAIL | `/apply` could end a person's merge (`F-43`) |
| G3-07 | FAIL | Leaked places for models (`F-48`) |
| G3-08 | FAIL | Missing and colliding events (`F-50`, `F-51`) |
| G1-05, G3-04 | PASS | |
| Other checks of Gates 1 and 3 | NOT RUN by this reviewer | |

What held: migration up, down and up again with data; interrupted merges; 12 parallel writers without a gap; fenced text of hostile models; no way found to ask a priced or unapproved model.

## Architecture, AI/ML, deployment and UX

4 HIGH, 5 MEDIUM, 2 LOW. Recorded as `F-30` to `F-39`. Of the 13 acceptance criteria, 5 were connected and tested, 7 connected but weak, and 1 (independent review) missing.

| Gate check | Result in round 1 | Because of |
|---|---|---|
| G4-02, G4-04 | FAIL | Off-topic answers counted as accepted, incomplete token totals (`F-32`) |
| G5-05 | FAIL | Routing could not be explained for free models (`F-34`) |
| G5-06 | FAIL | A test hid the defect of `F-31` |
| G4-01, G4-05, G4-06 (FREE_ONLY), G5-01 (source), G5-02, G5-03 (piped) | PASS | |
| G4-03, G5-04 | NOT RUN | |

## What was done

All findings were fixed. Each has a test, listed in `FIXES_TO_PERFORM.md`. Two more defects were found on the way (`F-55`, `F-56`). Choices that differ from a reviewer's proposal are listed under "Known differences from your design" in `AGENTOS_ARCHITECTURE_ALIGNMENT_REPORT.md`.

Round 2 checks these fixes. Its result will be in `stage-5-architecture-review-02.md`.
