# Review of API models at senior level (Phase 9b, 2026-12-22, night)

By the same two internal reviewers as before, with stand-in models. **This is not Codex acceptance.** Reason for this part: the owner wants no single point of failure, also at senior level, with keys that have a free limit (`DECISION_LOG.md`).

| Round | Architecture, AI/ML, UX | Security, testing, reliability |
|---|---|---|
| 1 | Remediation required: 4 HIGH, 2 MEDIUM (F-81 to F-87) | Remediation required: 2 HIGH, 3 MEDIUM, 5 LOW (F-81, F-82, F-83, F-88 to F-90) |
| 2 | Remediation required: 1 HIGH, 3 MEDIUM (F-94 to F-97), and a recommendation for the daily limit (F-98) | Remediation required: 1 HIGH, 1 MEDIUM, 3 LOW (F-91 to F-93) |
| 3 | **ACCEPTED**, with 2 LOW (F-99, F-100) | **ACCEPTED**, with 2 MEDIUM and 2 LOW (F-101 to F-104) |

**What held from the start:** no write outside the declared files, through links, into `.git` or files with secrets; permission modes; approval, price and local-only rules; stopping with Ctrl+C or from another window.

**Numbers with simulated limits:** a step of 12 requests takes 145 seconds at 5 requests per minute and 684 seconds at 12,000 tokens per minute. A normal step costs about 101,000 tokens. With Antigravity, Copilot, Codex and one API model gone, questions, reviews, features and fixes still succeed through the last API model.

**After these verdicts** F-99 to F-104 were fixed and tested, but not reviewed again. Of 15 mistakes planted in the newest fixes, the tests noticed 13 at once; two tests were added for the others.

**Not checked:** real models, keys and limits. That is Gate 7.
