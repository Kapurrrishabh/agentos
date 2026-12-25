# Phase 0: baseline

**24 December 2026.** This is the version against which every later change is measured. It covers
phase 0 of [the roadmap](ROADMAP_2_0.md). My own reviewers checked it, not the Codex Reviewer.

## Result

**All six gates are passed in the tests.** The version is installed on your Mac since 24 December, 18:51, with
your yes. **Only the commit still needs one**, because this version exists only on this Mac.

## The version

| | |
|---|---|
| Git | `main`, last commit `1a5a637`. **Everything since then exists only on this Mac**, until you allow a commit |
| Source fingerprint | `3a1f052a2e3af1a3` (in `backend`: `find app -name "*.py" \| sort \| xargs shasum \| shasum \| cut -c1-16`) |
| Tested and installed package | wheel `e18841fe8c3c925e`, run `g13b`. The one from midday (`4fc0a01c7e478632`) is kept in `~/agentos-live/backups/` |
| Database | schema `f3c8a1d5b926` |
| Architecture | frozen: AgentOS on top, seniors plan and judge, free models do the work, SQLite is the truth. One coding agent at a time, at most three free workers, `FREE_ONLY` |

## Your gates

| Gate | Result | Proof |
|---|---|---|
| All tests pass | Passed: 2,828 tests, 2 skipped, 0 failed | run `g13b` against the installed package in a clean environment. Clean installation, upgrade from an older version, `ruff`, `pip check` and `pip-audit` without findings |
| No provider run that nobody expected | Passed in the tests | `tests/conftest.py`: every test has its own data folder, no installed agent, no keychain, no local models. Two tests ask real providers and run only on request. On 23 December an earlier test had started the real Codex; a guard prevents that since then |
| No change without approval in ASK mode | Passed | `test_in_ask_mode_a_person_decides_about_each_change`, `test_in_ask_mode_a_worker_only_shows_its_change`, `test_ask_mode_without_a_terminal_never_starts_an_agent` |
| No program without its own approval | Passed | `test_a_program_runs_only_after_a_yes_and_never_on_the_originals`, `test_verification_command_without_approval_never_spawns_process` and 28 more about approvals |
| Sandbox and separate credentials | Passed | `test_a_program_of_an_agent_is_held_back_by_macos`, `test_a_program_cannot_lead_agentos_out_of_its_copy`, `test_phase2_onboarding_credentials.py` |
| K-tree workflows work | Passed | `test_k_tree.py`, and the real runs below |

## Your six points

| Point | State |
|---|---|
| 1. Freeze the K-tree | Done, see above |
| 2. Commit and version | Version recorded. **The commit needs your yes** |
| 3. Real accounts apart from tests | Was there already |
| 4. Every provider run can be followed | Sessions, turns, model choices and costs are recorded. **Gap:** asking Codex and Antigravity how much quota is left is not. It costs no quota (F-323) |
| 5. Security fixes checked independently | Done, also for four late changes that nobody had looked at. One had an error: "at least 30 seconds" was measured as "at most" (F-329). And an older one was found: a key on a line of its own could reach a free model (F-314). Both are repaired in the installed version |
| 6. Repeatable benchmark | Tasks, start folders and hidden checks are fixed, but lie outside the repository. The checks no longer show a difference between versions: that is the first work of phase 1 |

## Why code cost 39% more

You were right to ask. The runs did not get heavier. Codex counts input that is still in its cache at
a tenth, and how much is there depends on what ran shortly before.

| Code task | Before | Now, one of the two runs |
|---|---:|---:|
| Senior turns | 2 | 2 |
| All tokens | 29,663 | 25,063 (−16%) |
| Input | 28,172 | 23,598 |
| Of that from the cache | 18,688 (66%) | 8,064 (34%) |
| Output | 1,491 | 1,465 |
| Counted by the quota | 18,808 | 23,665 |

So for code the plain token count fell, and the quota rose by chance. Nothing about a saving for code
is proven: these are single runs. For later comparisons both numbers count, "as billed" and "without
cache", with at least three runs each.

## Real quota per task, as the reference

From the 14 runs of 24 December, in quota units (new input 1, cached 0.1, output 5; 1% of the monthly
Codex quota is about 123,000 units).

| Task | Runs | As billed | Hidden checks |
|---|---:|---:|---|
| LinkedIn post | 3 | 2,921 | only AgentOS's own |
| Text in two languages | 4 | 8,866 | 6 of 6 each time |
| Launch package, six files | 3 | 14,742 | 10, 10 and 9 of 10 |
| Sales report with chart | 2 | 16,182 | 7 of 7 twice |
| Code with tests | 2 | 26,056 | 12 of 12 twice |

## Open

- Your yes for commit and push.
- Your picks in [BLIND_COMPARISON.md](BLIND_COMPARISON.md), for example `1 A, 2 same, 3 B`.
- Three gaps found while comparing the code with your roadmap: a part of a plan still runs if the part it
  needs has failed (F-320), two windows can claim the same file (F-321), and a coding agent cannot be
  switched off (F-322). None of them loses work today: the senior and the merge checks catch them, but
  that costs quota.
