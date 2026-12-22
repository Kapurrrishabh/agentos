# All-stage audit before Stage 3 implementation (2026-12-22)

Three independent read-only review agents audited the working tree. This is internal review by owner instruction, not Codex acceptance. "Proven" means the reviewer reproduced it with a probe.

**Result:** Gate 1 fails 9 of 13 checks, Gates 2 and 3 fail 13 of 16 (two not run, one of them partly), Gate 5 fails 6 of 6. Most Gate 3 fixes existed only as helpers that the CLI and TUI never call. Tests passed because they call the helpers directly.

| ID | Sev | Finding | Check | Status |
|---|---|---|---|---|
| S1 | CRITICAL | READ_ONLY, PLAN and ASK bypassed by a misleading tool title | G1-02, G1-03 | FIXED, awaiting independent review |
| S2 | CRITICAL | `apply --allow-protected` merges with the Approval row missing, rejected, expired or mismatched | G1-13 | FIXED, awaiting independent review |
| S3 | HIGH | Codex and `agy` child processes receive every provider key | G1-06 | FIXED, awaiting independent review |
| S4 | HIGH | Ownership bypass by renaming an unowned file | G1-08 | FIXED, awaiting independent review |
| S5 | HIGH | AUTO_EDIT checks only the first path in a request | G1-02 | FIXED, awaiting independent review |
| S6 | HIGH | AgentOS git commands run hooks written by the agent, with secrets in the environment | G1-09 | FIXED, awaiting independent review |
| S7 | HIGH | Verification skippable from MCP; approve/apply do not prompt when piped | G1-01, G1-13 | FIXED, awaiting independent review |
| S8 | HIGH | Expired verification approval is a dead end; no command re-runs checks | G1-01, G3-05 | FIXED, awaiting independent review |
| S9 | BLOCKER | No write mode usable: no command declares write scope; live agents have no exit code | G1-03, Gate 7 | FIXED, awaiting independent review |
| S10 | HIGH | MCP: no way to issue a token, and the server never resolves the credential reference | G1-04 | FIXED, awaiting independent review |
| S11 | HIGH | CLI and MCP read routing policy from audit rows | G1-11 | FIXED, awaiting independent review |
| S12 | HIGH | `Project.first()` puts work under the wrong project | G1-05 | FIXED, awaiting independent review |
| S13 | HIGH | Redaction misses JSON-quoted keys and several credential forms | G1-10 | FIXED, awaiting independent review |
| S14 | HIGH | Injection text passes via title, author and snippets; hidden HTML mishandled; DNS blocks the loop | G1-12 | FIXED, awaiting independent review |
| R1 | BLOCKER | `/resume <session-id>` always throws | G3-03 | FIXED, awaiting independent review |
| R2 | BLOCKER | Artifacts, custom workflows and worktrees written in or beside the target repo | G3-04 | FIXED, awaiting independent review |
| R3 | CRITICAL | Worktree GC never called, and would delete unmerged branches | G3-06 | FIXED, awaiting independent review |
| R4 | CRITICAL | Cancelling one task aborts the scheduler run | G3-02 | FIXED, awaiting independent review |
| R5 | CRITICAL | Concurrent tasks share one database session | G3-01 | FIXED, awaiting independent review |
| R6 | HIGH | Orphaned RUNNING tasks never recovered at startup | G3-03 | FIXED, awaiting independent review |
| R7 | HIGH | `db upgrade`, `backup` and `restore` ignore the configured database; upgrade can run without a snapshot | G2-01, G2-07 | FIXED, awaiting independent review |
| R8 | HIGH | `MERGE_FAILED` and `CHECKS_FAILED` remain dead ends | G3-05 | FIXED, awaiting independent review |
| R9 | HIGH | Nothing writes the structured log | G3-09 | FIXED, awaiting independent review |
| R10 | HIGH | Resource limits and the real memory probe are not used | G3-07 | FIXED, awaiting independent review |
| R11 | HIGH | Lock `release()` and `renew()` commit the caller's transaction | G3-08 | FIXED, awaiting independent review |
| R12 | MEDIUM | Memory outbox has no user path or restart replay | G3-08 | FIXED, awaiting independent review |
| R13 | MEDIUM | World-readable sidecar files after import and restore | G2-06 | FIXED, awaiting independent review |
| R14 | MEDIUM | First run: `setup` stops before a database exists | G5-01 | FIXED, awaiting independent review |
| R15 | MEDIUM | `agentos run` hides task failure and exits 0 | G5-02 | FIXED, awaiting independent review |
| R16 | MEDIUM | A message can stay in `delivering` after a crash | G3-08 | FIXED, awaiting independent review |
| U* | mixed | D-03, D-04, D-05, D-08, D-09, D-10, D-11, D-14, D-15, D-17, D-18, D-19, D-20, E-09, E-10, E-11, E-13, E-14, E-15, A-20, A-21, B-19, D-16, doctor, weak tests, no shared test database fixture | Gate 5 | OPEN (Stage 4) |

Stage 3 gaps found by the Coder: usage lost or mislabelled, Codex events cut at 512 characters, agent answers lost past 128 events, self-quoting evidence accepted, escalation recorded as FAILED, prompt budget not enforced on the whole prompt, Ollama silently cutting long prompts, no capability probe, MAXIMUM profile opting itself in.
