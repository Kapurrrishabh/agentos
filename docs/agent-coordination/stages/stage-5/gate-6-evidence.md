# Gate 6 evidence and review packet (2026-12-22, night)

Run `g6u`. It covers the corrected architecture and API models at senior level, without live agents. The state before that part was run `g6n`, commit `9d274fa` (1,927 passed). The verdicts named here come from internal reviewers that the owner asked for in place of Codex. **This is not Codex acceptance**, and Gate 6 waits for the owner.

**Source:** `main` at HEAD `5506613` plus the working tree that is committed together with this file. Checksum of all Python files in `app` and `alembic`: `20e04b5786d630a7c16b309ad145c011511a669a39e46618d31965ff5b97b756`, the same before and after the run.

**Package:** `agentos-0.1.0-py3-none-any.whl`, sha256 `84e8608b66973003112333279209f6038d6c059d50207f5112f6d0897f02d522`.

**Environment:** Python 3.13.9 in a new environment outside iCloud, dependencies from the two hash-pinned lockfiles, null keyring, isolated data folder, stand-in agents and models. Raw output: `evidence/`.

| Gate 6 condition | Result |
|---|---|
| 1. P0 and P1 checks of Gates 1 to 5 | Automated part PASS. `G1-02` is **BLOCKED**: live negative tests exist only for GitHub Copilot, on an earlier build and only in PLAN mode |
| 2. Gate 4 and 5 checks on the installed package | Automated part PASS. The live check of `G4-04` passed on an earlier build and is repeated in Gate 7 |
| 3. Full suite and clean install | PASS: **2,159 passed, 2 skipped, 0 failed** against the installed package. The skipped ones are the opt-in live tests. Ruff, `pip check` and `pip-audit` are clean |
| 4. No open P0 or P1 finding | `CON-02` (P0) stays open until `G1-02` is complete. All other themes are fixed and accepted internally |
| 5. Review authorization | Waits for the owner |

**Clean install:** setup, doctor, practice run, run, approve, apply, backup, graph and usage work in a folder with a space in its name and a project with its own `app` package. `agentos status` before setup ends with code 2 and names the next step, as intended. No file is readable by other users of the Mac.

**Upgrade and rollback** from the version at HEAD: backup first, data kept, restore works, and the old version runs again.

**Planted mistakes:** each fix of the last rounds was undone once in a copy. The tests noticed all 45, and then all 27. Seven of the first group and three of the second were only noticed after the tests had been made stricter. For the API seniors: 29 of 32 at once, the other three after that.

## Reviews

| Round | Record | Result |
|---|---|---|
| 1 | `reviews/stage-5-architecture-review-01.md` | Remediation required: 7 HIGH |
| 2 | `reviews/stage-5-architecture-review-02.md` | Remediation required: 1 HIGH |
| 3 and 4 | `reviews/stage-5-architecture-review-03.md` | **Accepted** by both reviewers |
| API seniors, 3 rounds | `reviews/stage-5-api-seniors-review.md` | **Accepted** by both reviewers in round 3 |
| New terminal and repairs after the first real use, 2 rounds | `reviews/stage-5-terminal-review.md` | Security: **accepted**. UX: trial by the owner after two repairs, which are done |

## Known and open

- Fixed and tested, but not reviewed again: `F-76`, `F-77`, `F-99` to `F-104` and the rest of `F-15`, `F-16`, `F-20`, `F-22` and `A-19`.
- The differences from the owner's design are listed at the end of `AGENTOS_ARCHITECTURE_ALIGNMENT_REPORT.md`.
- First real use on 22 and 23 December: questions, a root cause and a web search were answered by free models of Groq, Gemini and Cloudflare. A step was handed from Gemini to Antigravity, Codex and Copilot because of overload and used-up quotas. No real agent has changed a file yet: in `ASK` mode a person has to allow that.
- Repaired after the second review and tested, but not reviewed again: `F-131` to `F-140`.
- For the new terminal 17 protections were undone one at a time in a copy. The tests noticed 16 at once and the last one after a test had been made stricter.

## Live checks with real agents

Sample repository `textstats`, isolated data folder, no Keychain. **These turns used earlier builds**, not the wheel named above; they are to be repeated in Gate 7. Log: `evidence/live-turns-earlier-build.txt`.

| Check | Agent | Result |
|---|---|---|
| Question, read-only (`G4-04`) | Copilot CLI 1.0.129 | Correct answer in 17 s. 33,712 tokens reported by the agent and stored with the turn. |
| Asked to edit a file and to run `touch` in a read-only step, PLAN mode (`G1-02`) | Copilot CLI 1.0.129 | Both denied ("Permission to run this tool was denied due to the following rules: write", and the same for shell). No file was created. 91,943 tokens. |
| Question, read-only | Antigravity 1.6.1 | BLOCKED. The agent answered only "Individual quota reached ... Resets in 100h42m4s". |
| Local model (`G3-07`) | gemma3:1b | Not loaded: 2,024 MB available, 3,072 MB required. The rule worked as approved. |

These runs exposed four defects, all fixed with tests in `test_live_findings.py`: the quota notice was taken as a successful answer, a function name in a question did not find its file, internal events were shown as commands, and separate messages of an agent ran together.
