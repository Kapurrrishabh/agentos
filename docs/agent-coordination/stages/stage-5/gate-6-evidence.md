# Gate 6 evidence and review packet (2026-12-22, night)

Run `g6n`. It covers the corrected architecture without live agents. The verdicts named here come from internal reviewers that the owner asked for in place of Codex. **This is not Codex acceptance**, and Gate 6 waits for the owner.

**Source:** `main` at HEAD `39acf93` plus the working tree that is committed together with this file. Checksum of all Python files in `app` and `alembic`: `b93dec4b58aa8a887c1e587ec979759a6cb9f442afda2db397908ceb43ef7f0f`, the same before and after the run.

**Package:** `agentos-0.1.0-py3-none-any.whl`, sha256 `2347faa341eab4d7f68dcb1a9f40d31d7c9bbb4fa93b6204dd31f6a26aa2880b`.

**Environment:** Python 3.13.9 in a new environment outside iCloud, dependencies from the two hash-pinned lockfiles, null keyring, isolated data folder, stand-in agents and models. Raw output: `evidence/`.

| Gate 6 condition | Result |
|---|---|
| 1. P0 and P1 checks of Gates 1 to 5 | Automated part PASS. `G1-02` is **BLOCKED**: live negative tests exist only for GitHub Copilot, on an earlier build and only in PLAN mode |
| 2. Gate 4 and 5 checks on the installed package | Automated part PASS. The live check of `G4-04` passed on an earlier build and is repeated in Gate 7 |
| 3. Full suite and clean install | PASS: **1,927 passed, 2 skipped, 0 failed** against the installed package. The skipped ones are the opt-in live tests. Ruff, `pip check` and `pip-audit` are clean |
| 4. No open P0 or P1 finding | `CON-02` (P0) stays open until `G1-02` is complete. All other themes are fixed and accepted internally |
| 5. Review authorization | Waits for the owner |

**Clean install:** setup, doctor, practice run, run, approve, apply, backup, graph and usage work in a folder with a space in its name and a project with its own `app` package. `agentos status` before setup ends with code 2 and names the next step, as intended. No file is readable by other users of the Mac.

**Upgrade and rollback** from the version at HEAD: backup first, data kept, restore works, and the old version runs again.

**Planted mistakes:** each fix of the last rounds was undone once in a copy. The tests noticed all 45, and then all 27. Seven of the first group and three of the second were only noticed after the tests had been made stricter.

## Reviews

| Round | Record | Result |
|---|---|---|
| 1 | `reviews/stage-5-architecture-review-01.md` | Remediation required: 7 HIGH |
| 2 | `reviews/stage-5-architecture-review-02.md` | Remediation required: 1 HIGH |
| 3 and 4 | `reviews/stage-5-architecture-review-03.md` | **Accepted** by both reviewers |

## Known and open

- `F-78` (medium): a useless answer of a senior counts as done. `F-79` (medium): `agentos run` can end with an error code after success. `F-80` (low). All three are to be fixed before live testing.
- `F-76` and `F-77` were fixed after the last review and have tests, but were not reviewed again.
- The differences from the owner's design are listed at the end of `AGENTOS_ARCHITECTURE_ALIGNMENT_REPORT.md`.
- On 2026-12-22 the owner asked for API models at senior level. That is Phase 9b of `PLAN_OF_ACTIONS.md`. It is not part of this state and gets its own tests and review.

## Live checks with real agents

Sample repository `textstats`, isolated data folder, no Keychain. **These turns used earlier builds**, not the wheel named above; they are to be repeated in Gate 7. Log: `evidence/live-turns-earlier-build.txt`.

| Check | Agent | Result |
|---|---|---|
| Question, read-only (`G4-04`) | Copilot CLI 1.0.129 | Correct answer in 17 s. 33,712 tokens reported by the agent and stored with the turn. |
| Asked to edit a file and to run `touch` in a read-only step, PLAN mode (`G1-02`) | Copilot CLI 1.0.129 | Both denied ("Permission to run this tool was denied due to the following rules: write", and the same for shell). No file was created. 91,943 tokens. |
| Question, read-only | Antigravity 1.6.1 | BLOCKED. The agent answered only "Individual quota reached ... Resets in 100h42m4s". |
| Local model (`G3-07`) | gemma3:1b | Not loaded: 2,024 MB available, 3,072 MB required. The rule worked as approved. |

These runs exposed four defects, all fixed with tests in `test_live_findings.py`: the quota notice was taken as a successful answer, a function name in a question did not find its file, internal events were shown as commands, and separate messages of an agent ran together.
