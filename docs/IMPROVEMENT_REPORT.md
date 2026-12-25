# How AgentOS gets better and cheaper

24 December 2026. Sections 1 to 7 are the analysis, measured on recorded real runs and compared with current research. **Section 0 says what became of it after your yes.** Where the two differ, section 0 counts.

## 0. What was built, and what it brought

| # | Improvement | State |
|---|---|---|
| 1 | Unused Codex tools off, in every session | Built. Codex's own helpers and connected apps are off too |
| 2 | Plan and review in one session | **Tested nine times and not built.** It saved practically nothing beyond no. 1 and had more faults |
| 3 | Tests and named files checked before the senior | Built. Tests run in the closed sandbox, after your yes |
| 4 | Senior reviews only when needed | Not built. It waits for your decision |
| 5 | Quota instead of raw tokens | Built, in `agentos usage` and `agentos usage compare` |
| 7 | Free models that are down | Built. They rest longer, and a used-up daily quota counts for an hour |
| 8 | Follow-ups keep earlier wishes | Built. A free model also looks once more after the senior and tells you its doubts |
| new | Each sentence is compared with your facts | Built. It found every wrong claim in the test, where one general question missed some |

### Measured with real agents

Quota units: new input 1, input that Codex has just seen 0.1, output 5. "Before" is one run each, from the night before.

| Project | Runs | Before, billed | Now, billed | Change | Change without cache | Hidden checks |
|---|---:|---:|---:|---:|---:|---|
| Text in two languages | 4 | 16,208 | 8,866 | −45% | −27% | 6 of 6 in all four |
| LinkedIn post | 3 | 3,854 | 2,921 | −24% | −28% | AgentOS's own checks, three times |
| Launch package, six files | 3 | 19,908 | 14,742 | −26% | −6% | 10, 10 and 9 of 10 |
| Sales report with chart | 2 | 21,810 | 16,182 | −26% | −12% | 7 of 7 twice |
| Code: export for `notes` | 2 | 18,808 | 26,056 | +39% | −17% | 12 of 12 twice |
| **All five together** | 14 | 80,588 | 68,767 | **−15%** | **−16%** | |

- **About 15% less on average, not the 30 to 40% that I had expected.** Texts gain most.
- **For code, no saving is proven.** In the run before, Codex happened to have almost everything in its cache. Without that luck it is 17% less.
- **What the senior writes varies most.** In one sales report it rebuilt the whole chart with scale and grid. That cost 8,000 units more and made the chart better.
- The 9 of 10: a script for a 30 second video had only 18 seconds, because the plan named no length. AgentOS now adds such a length by itself. That repair has tests, but no real run yet.
- Three runs of the launch package with an unfinished version are not in the table. They cost as much as before, because no free model was left to check, and led to a repair.
- These runs used up the free quota of the day at Groq and Cloudflare.
- Every number is still from few runs, and "before" is one run each.

### What the work itself brought to light

- **Wrong claims with right numbers.** "Founded in 2019 by 34 volunteers" passed every check, also my hidden ones. The cafe only grew to 34 later. Now each sentence is compared.
- **A silent gap.** Some answers of the checking model were thrown away because it wrote `"answer": "yes"` instead of `"yes": true`.
- **When all other free models are at their limit**, nothing was compared, and the senior rewrote everything. Now the author checks its own sentences as a last resort, and the senior is told who checked.
- **My two reviewers refused the first versions.** They found one critical and eight serious faults in my new code, all before anything was installed. All are repaired, each with a test.

## In short (the analysis before the work)

1. **Senior quota can fall by about 30 to 40%** without changing the tree: switch off tools the senior does not use, and let it plan and review in one session. Tested on three projects. In one of them the text then missed one of six checks, so this needs repeated runs before it goes in.
2. **The senior's plan matters more than its review.** In six projects, the free models' version passed 49 of 49 hidden checks *before* the review, the same as after it. The review did find two real faults that my checks had missed. A program can find both for free.
3. **Shared memory: keep the Markdown files, do not extend the graph, and add what is missing, a memory of lessons.** Today the memory knows what the project looks like, but not what went wrong last time.

**A correction:** I told you the tree saves about 35% on larger work. In real quota it is 17 to 21%. The next section says why.

## 1. What a senior token really costs

Codex reports the used quota after each request. Over 109 requests, one rule fits every step from 1% to 7%:

| Kind of token | Counts as |
|---|---:|
| New input | 1 |
| Input it has just seen (cached) | 0.1 |
| Output | 5 |

- These are the ratios of OpenAI's [rate card](https://help.openai.com/en/articles/20001106-codex-rate-card) for GPT-6 Luna, the model your free plan uses.
- 1% of the monthly quota is about 123,000 units. A normal task costs about 20,000, so the quota is enough for **about 600 such tasks a month**.
- So Codex is not the scarce senior now. Antigravity (2% until 30 December) and Copilot (used up until 1 January) are.

**Tree against senior alone, counted this way:** sales report −21%, code −17%, launch package +26%.

## 2. Where the quota goes

In the ten final runs, 95% of senior tokens were input and 5% were answers. Of the text sent to the senior:

| Part | Share |
|---|---:|
| Codex's own instructions and tools | 78% |
| Our task, facts, drafts and measurements | 22% |

Even when it only judges a text, Codex receives descriptions of tools for starting other agents and running code. Our own part also has waste: facts files often appear twice, and the sales table took up almost half of the review message.

## 3. What the senior's review adds

I rebuilt each free version from before the review and graded both.

| Project | Before review | After review | What the review really improved |
|---|---:|---:|---|
| Script in Hindi | 7 of 7 | 7 of 7 | Wording |
| Text in two languages | 6 of 6 | 6 of 6 | The name of the cafe was missing |
| Launch package | 10 of 10 | 10 of 10 | **The calendar named five files that did not exist** |
| Sales report | 7 of 7 | 7 of 7 | Remarks were fixed text, now calculated from the data |
| Video | 7 of 7 | 7 of 7 | The last fraction of a second is measured too |
| Code | 12 of 12 | 12 of 12 | **One of the new tests was broken** |

- **My checks are too easy** to show the difference in quality. That is a gap of its own.
- Of 21 code drafts by free models, 11 were kept completely. Texts are mostly reworded, and only your blind judgement can say whether that makes them better.
- This fits the research: planning by the strong model gained 11 points, reviewing alone 2 ([Liu 2026](https://arxiv.org/abs/2603.26458)).

## 4. Shared memory: does it help?

### What it did in our runs

| Measured | Result |
|---|---|
| Memory packets for workers and seniors | 308, of which 135 (44%) were empty |
| Size of a packet | typically 190 tokens, against about 5,500 for all memory files |
| Share of the text sent to seniors | 3% |
| What the graph contributed | 80% lists of functions, which the file itself shows. Only 17% relations such as "is tested by" |
| Decisions remembered | 0 in all runs |

It is cheap and does no harm, but I cannot show that it improved a result. One caution: nearly all runs were new, small projects. The benefit over weeks in a large project is untested.

### What research says

| Finding | Source |
|---|---|
| Context files such as `AGENTS.md` do not generally raise success, and cost over 20% more | [Gloaguen 2026](https://arxiv.org/abs/2602.11988) |
| A code graph needed 10 times fewer tokens than reading files, but reached 83% quality against 92% | [Codebase-Memory 2026](https://arxiv.org/html/2603.27277) |
| Relations between functions helped find the right place by 2.2 points, for about 10% more input | [Static structure 2026](https://arxiv.org/abs/2606.26979) |
| For very long histories, only search by meaning kept working; the graph memory did not | [AgentMemBench 2026](https://arxiv.org/abs/2608.00009) |
| A growing list of lessons from earlier work improved agents by 10.6% | [ACE](https://arxiv.org/abs/2510.04618) |
| Strategies passed from the strong to the weak model cut strong calls by up to 48%. A very small model got worse | [Inter-Cascade](https://arxiv.org/abs/2509.22984) |

### Verdict

| Technique | Verdict | Why |
|---|---|---|
| SQLite as the source of truth | Keep | Safe, exact, already there |
| Markdown files | Keep, short | You can read and edit them. Never send them whole |
| Knowledge graph | Keep for larger code projects only, do not extend | Useful for "who uses this?", useless for texts and small projects |
| Search by meaning (vectors) | Not now | Pays off with long histories; needs another model in 8 GB, or sends your notes out |
| Full-text search in SQLite | Add | Free, local, already in the installed Python |
| **Memory of lessons** | **Add, most valuable** | The only part that makes free models better with each task |

**How lessons would work:** when the senior corrects something, a program run fails, or you correct a result, AgentOS keeps one short rule, for example "Name only files in the calendar that exist." The next worker with similar work gets at most five fitting rules. A rule that does not help is dropped. Private text never goes in.

## 5. Improvements in order

| # | Improvement | Effect | Basis |
|---|---|---|---|
| 1 | Switch off Codex tools that are not used | Fixed part 4,590 → 2,651 tokens per turn | Measured |
| 2 | Plan and review in one session | With no. 1: −34 to −47% quota; −24 to −35% without the lucky cache of the test | Measured once on three projects |
| 3 | Run the project's tests and check named files *before* the senior | Finds both real faults from section 3, free | Shown by the runs |
| 4 | Senior reviews only when needed | Together with 1 and 2 about −65 to −75% | Calculated, **your decision** |
| 5 | Count quota, not raw tokens | Honest comparisons, right choice of senior | Measured |
| 6 | Memory of lessons | Expected: fewer corrections by the senior. **Built and measured: better texts, not fewer corrections**, see [AGENTOS_LEARNING_MEMORY.md](AGENTOS_LEARNING_MEMORY.md) | Measured |
| 7 | Remember which free models are down | One model failed 33 of 35 times and took 26% of all waiting time for free models. Part of that came from the test setup, where each project begins with an empty memory | Measured |
| 8 | Follow-ups keep the earlier conditions | "Make it shorter" no longer loses a wanted sentence | Real fault F-279 |
| 9 | A free model that can see looks at charts and pages | Closes the largest quality gap | Models to be tested |
| 10 | Harder checks, three runs each, your blind judgement | Without it nobody can prove better quality | Section 3 |
| 11 | Spend part of the saving on quality: more thinking for plans, a second senior for risky work | Better plans | Research |

**What did not work:** I sent the sales table shortened. The input fell by about 4,850 tokens, but the senior answered at greater length, and nothing was saved.

**No. 4 in detail.** The senior always plans. It reviews when a measurement stays open, the second free model has doubts, code or security is concerned, and in every fifth task as a sample. If the samples show faults, it reviews that kind of work again. You can ask for a review at any time.

## 6. The test of the lean session

| Project | Quota units today | Lean session | Difference | Hidden checks |
|---|---:|---:|---:|---|
| Text in two languages | 16,208 | 8,510 | −47% | **5 of 6**, a sentence was too long |
| Launch package | 19,908 | 13,165 | −34% | 10 of 10, one of its edits did not fit |
| Sales report | 21,810 | 13,694 | −37% | 7 of 7 |

The same recorded messages were sent again, once each. Part of the first message was already cached, which would not always happen. Without that the saving is 35, 24 and 28%. Across all three it is 39%, or 29% without the cache.

## 7. Proposed order of work

1. **Now, needs no decision:** no. 1, 2, 3, 5, 7 and 8. No. 1 and 2 only stay if three runs each lose no quality.
2. **After your yes:** no. 4.
3. **Then:** no. 6, compared on the same projects with and without lessons.
4. **Then:** no. 9 and 10. No. 11 from 1 January, when Copilot is available again.

The tree stays as it is: AgentOS on top, seniors plan and judge, free models do the work.
