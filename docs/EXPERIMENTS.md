# Experiments

Phase 6 of [the roadmap](ROADMAP_2_0.md). AgentOS never changes how it works by itself. Every idea is
tried like this, and what did not work stays in this list.

## The form

Copy it for each experiment, before the first run. The first five lines are not changed afterwards.

```
ID and date:
Idea:            what is changed, in one sentence
Expected:        one number and its direction, for example "senior quota −10%"
Compared with:   the accepted version, by its fingerprint
Counts as better if:    quality is not worse in any case, and the number is reached
Runs:            cases, repetitions, order (old and new alternately), days
Result:          the number for both, spread, hidden checks, who judged it blind
Unexpected:      what else changed
Verdict:         accepted / refused / open, and by whom
Way back:        how to undo it
Evidence:        folders, commands
```

**Rules**

- One change for each experiment, three runs of each case at least.
- The number that was expected is written down first. A wrong forecast is a result, too.
- Costs are counted as the quota counts them (new input 1, cached 0.1, output 5), and without the cache.
- Nothing is accepted that makes FREE_ONLY, ASK, the sandbox or the isolation of providers weaker.
- You decide about everything that changes how the tree works.

## Register

| ID | Idea | Expected | Result | Verdict |
|---|---|---|---|---|
| E-01 | Switch off Codex tools that a judging step does not need | Less input for each turn | Fixed part 4,590 → 2,651 tokens a turn | Accepted |
| E-02 | Better packets for the senior (nothing twice, tables cut, low effort for small steps) | −30 to −40% quota | **−15%** on average. Code cost 39% more, because less of its input was in the cache | Accepted, forecast wrong |
| E-03 | Vague rules for free models ("no unsupported claims") | Fewer exaggerating words | No effect | **Refused** |
| E-04 | Exact rules learned from corrections | Fewer exaggerating words | Drafts −82%, −61% and −37% in three kinds of text | Accepted (memory of lessons) |
| E-05 | The same rules make the senior cheaper | Less output | **No effect:** 22,490 against 22,411 without cache. It kept 27% of the sentences instead of 46% | Refused as a reason for lessons. Found F-332 |
| E-06 | A hint against invented file names in tables | Fewer invented names | 3.0 against 2.7 for each table, **no effect** | **Refused** |
| E-07 | Measure invented file names and send the table back | Fewer invented names | 17 → 1 in six tables | Accepted |
| E-08 | Drop a rule after three misses | Only useful rules stay | Would have dropped the best rule first | **Refused**, now six in a row |
| E-09 | One question about the whole text instead of each sentence | One request, same finds | Missed "founded in 2019 by 34 volunteers" | **Refused** |
| E-10 | A free model names the source of each sentence as file and line | Real sources | 6 of 22 real. The small model copied the file name from the example | **Refused** |
| E-11 | The same with a mark for each line (`L12`) | Real sources, no fewer finds | 19 of 21 real, none invented. Wrong sentences found: 9 of 10, before 8 of 10. Small sample, one model | Built into phase 1, real runs open |
| E-12 | Ask one model whether several files agree | Contradictions found | 3 of 5 right, with a false alarm; reworded 3 of 10 | **Refused** |
| E-13 | A model lines up what the files say, a program compares | Contradictions found | No false alarm in 2 runs, but right in only 4 of 10 with a planted one, once for a wrong reason | **Refused** |
| E-14 | The program looks for values left over on both sides, a model only judges those pairs | Contradictions found, few requests | All planted ones in dates, times and prices found, none on the right files. 4 of 139 earlier results give a suspicion, all of them real. The model judged 7 of 8 contradictions right with no false alarm, three times | Built into phase 1, real runs open |
| E-15 | Tell the senior which sentences are traced back to a fact, and ask it to leave them alone | Senior output −30% on texts, no text worse (F-332) | Built, switched off (`AGENTOS_KEEP_RIGHT_SENTENCES`) | Open, waits for runs |
| E-16 | No plan if the request names exactly one text file as the result. Until now a word like "every" or "website" was enough for one | Senior quota −40% on x0, x2, x4 and x6, no case worse | **−56%** (7,946 → 3,515 units on average, without the cache −52%), two runs for each case and version. Blind judge: no fault in the 8 new texts, one in the 8 old ones (x6 lost a rule). One new x6 had 111 instead of 110 words after two tries, and AgentOS said so | Accepted after a repair: the first rule let a second result fall away (F-346), which these four cases could not show. Two runs instead of three, so the size of the saving is rough. The missed length led to F-340 |
| E-17 | Ask a free model for each sentence of the old text what the new one no longer says (F-341) | A lost rule is found | One small model, one run each, 13 texts with one rule taken out: 8 found with 8 false alarms, then with a line for every sentence and a filter for rules, numbers and conditions 10 of 13 found. False alarms only about one filler sentence. The quota ended before the real texts | Open, needs more runs and larger models |
| E-18 | The free model that reads a request lists all results it wants | At least 9 of 10 right, no invented ones | First wording ("anything else?"): 0 of 6 second results found. New wording ("list every result"): 12 of 12 single and 12 of 12 double requests right, after one change of the check. 16 fresh requests wait for quota | Open |
| E-20 | Several texts in one request become one part each, without a plan by a senior | Senior quota −40% on x8 and y1, no case worse, and no result lost without a word | Built, switched off (`AGENTOS_SEVERAL_RESULTS`). Rules about words: 18 of 18 on my own list, but 8 of 24 on fresh requests of the reviewer, and after a new rule 3 of 20 on the next fresh ones. Each rule only fits the list it was made from. The cost on x8 and y1 was to be measured at 05:33 on 25 December, but the free models had no quota: in six of eight runs no free model did anything, so the runs say nothing about E-20. What they do show: without any free model the seniors alone pass 7 of 7 hidden checks in all four x8 runs, for 24,600 to 35,100 tokens; and they found F-384 | Rules about words **refused**. Next: a second free model with one question, and the senior's `MISSING:` line |
| E-21 | A free model reads the words that a browser shows of a page, and says what is missing (F-372) | On two real flyers, the missing address named in at least 2 of 3 looks, and no false alarm on the good one | gpt-oss-120b, 3 looks for each page and version. Words only: address named 0 of 3, 3 false alarms in each look. A long list of words about code: 0 of 3, and no false alarm, but only because the answers were thrown away (found by the reviewer). A new question ("which fact is missing?") and the answer CANNOT TELL: 3 of 3, one false alarm in each look (a countdown called "fixed"). Telling the model about the countdown, in two ways: 3 of 3 each, the same false alarm | First two **refused**. Third built in, with a rule for the countdown that was only checked against the 13 reasons that the model had given. The final wording is measured after 05:30 on 25 December. Two pages and one model only |
| E-22 | Recognise from the words of a request that the person forbids a named file ("do not use orders.csv", F-378) | No ordinary request taken for a refusal, and more refusals known than before (1 of 10) | Four rules on the same sentences. Long lists of words knew 10 of 10 and 12 of 12 of my own refusals, but took 18 of 29 bug reports ("mailer.py does not send attachments") or 11 of 17 wishes about the result ("sales.csv, do not show the legend") for refusals. A narrow rule for a clear no: 0 of 108 ordinary requests wrong. On 80 sentences of the acceptance reviewer, written without looking at the rule (they had seen parts of an older one): 50 of 50 that allow the file, 18 of 30 that forbid it, the version before 10 of 30. On 140 sentences of an author who knew nothing of the code: 80 of 80 that allow it, 15 of 50 that forbid it, the version before 9 of 50 | Long lists **refused**, the narrow rule built in. Next: ask in case of doubt instead of guessing (F-379). Sentences: `~/agentos-live/tools/quality/refusals.py`, `blind80.py`; do not tune to the second one |
| E-24 | Free models give whole files as plain text (`FILE:`, `END FILE`) instead of as JSON | The same model writes programs without slips | `qwen3.8-27b`: 32 of 33 checks for the core of a server in 3 of 3 tries as plain text; in JSON a slip in every second program | Accepted |
| E-25 | AgentOS numbers the rules of a request, and free models write a test for each, before a senior reads | Fewer forgotten rules without more senior credit | Own tests 21 to 36 instead of 3. All hidden checks met in rounds t22 and t23. Senior credit swings a lot: middle value −52%, −39% and −6% for the three projects | Accepted for quality. A saving for programs is **not proven** |
| E-26 | What is easily overlooked about a rule is an item of its own, and the writer hears it beforehand | The edge of a limit, simultaneous requests and impossible days are right at once | t20 and t21 failed at these, t22 and t23 did not. The items come partly from hidden checks that had failed, so they help here more than elsewhere | Accepted, with that reservation |
| E-27 | One yes for all corrected versions of a step | Two questions instead of up to seven | Built and taken out: `CLAUDE.md` binds each yes to one version | **Refused**, the owner can decide otherwise |
| E-28 | Pictures judged by `qwen3.8-27b` (criterion 10) | 8 of 10 broken ones found, at most 2 false alarms | 4 of 5 found, both good ones refused, 13 of 20 without an answer because of the free plan | **Not met**, too few answers |
| E-29 | Tell writers what comes first if there is no room for all facts | Blind judges no longer prefer the senior alone | 0 of 9 votes before, 3 of 3 after, one text | Accepted, needs more texts |
| E-30 | Tell the senior by rules of thumb which passed tests are weak, and show it only that | Less to read without hiding a fault | 1,681 lines after two rounds, and each review found more shapes that it judged wrongly, such as skipped tests that counted as proof | **Refused.** Instead 90 lines: of each passed test the senior gets the checks themselves, word for word. 29 to 43% less to read on six real programs |
| E-31 | The senior writes notes, free models write the corrections, the senior sees only what changed | Estimate from 25 real reviews: a middle round 9 to 42% cheaper, short texts and cheap rounds nothing | One real run in an evening without free supply: 31 of 32 checks, but 77,348 units, because every repair came back to the senior. After it: notes only if a free model is there, and no file is shown twice | Built, **to be decided** by runs with enough free supply |

E-01 to E-09 ran on 24 December and before; figures and evidence are in
[IMPROVEMENT_REPORT.md](IMPROVEMENT_REPORT.md) and [AGENTOS_LEARNING_MEMORY.md](AGENTOS_LEARNING_MEMORY.md).
E-21 ran in the night to 25 December with `~/agentos-live/tools/quality/page_words.py`; the real runs before it
(`z1-live1` to `z1-live3`) are single runs and compare no costs.
E-10 to E-14 and E-17 ran on 24 December with `~/agentos-live/tools/quality/` and one small free model
(`gpt-oss-20b`), because the larger ones had no quota left.

## Yardstick: the senior alone

Ten harder cases, once each, 24 December, installed version `3a1f052a2e3af1a3`, option `--senior-only`, Codex:

| Case | Certain checks | Quota units | Senior turns |
|---|---:|---:|---:|
| x0 safety notes in German | 4 of 4 | 8,034 | 2 |
| x1 invitation | 5 of 5 | 4,072 | 1 |
| x2 contact page | 6 of 6 | 7,485 | 2 |
| x3 training plan | 6 of 6 | 10,340 | 2 |
| x4 yearly figures | 5 of 5 | 9,562 | 2 |
| x5 welcome text | 5 of 6 (said "dear guests", asked was casual) | 2,162 | 1 |
| x6 terms, shortened | 4 of 4 | 11,805 | 2 |
| x7 questions and answers | 4 of 4 | 4,248 | 1 |
| x8 event package | 7 of 7 | 11,528 | 2 |
| x9 split a bill (code) | 9 of 9 | 26,031 | 2 |
| **All** | 55 of 56 | **95,267**, about 0.8% of the monthly quota | |

The blind judge read the eight texts among the runs of the tree and found no fault in them. x3 and x9 have
only certain checks.

**How good the judge is:** it got 79 solutions with 66 planted faults, 24 of them drawn by chance by the
acceptance reviewer. It found all 66, refused nothing in the 34 right ones, and named 20 more faults in the wrong
ones, which are real too. The keys lie apart from the sheets. The points were written after most of these faults
were known, so a fault of a new kind can still slip through.

**The tree against the senior alone** on x0, x2, x4 and x6, sum of the averages: senior alone 36,886 units
(one run), tree before E-16 31,782, tree with E-16 14,057. So on small texts the tree saved 14% before and saves
62% now.

**Corrected on 24 December, 20:35:** this table first said "76 of 77 hidden checks". Those checks accepted wrong
results and refused right ones, as the acceptance review showed, so that number means nothing. The checks were
rebuilt: programs check only what they can decide, a blind judge decides about meaning.

For a small text a senior alone needs only 2,000 to 12,000 units, so **the tree has to be cheaper than that to
be worth it for small tasks**. In the first three runs with free models (installed version `0326de8f31f75cbf`,
one run each) it needed 6,178 for x2, 6,971 for x4 and 12,999 for x8. A plan by a senior was about half of that.
