# AgentOS against one senior alone

25 December 2026. The same three requests, once through AgentOS (seniors plan and review, free models
write) and once through Codex alone (`codex exec`, the same text, nothing else).

## What was built

| Project | What it is | Files | Hidden checks |
|---|---|---|---|
| Small | A page, a post of at most 80 words and a table of helpers for a neighbourhood kite day | 3 | 13 |
| Medium | `quizdeck`, a flashcard trainer for the command line, with rules for boxes, dates, import and damaged files | about 9 | 32 |
| Large | `roombook`, a server with SQLite and a page for booking rooms, safe against bookings at the same moment | about 10 | 36 |

The hidden checks were written before the first round, and neither side ever saw them. Since round 16
each program is also installed for real.

**Units** stand for senior credit: new input counts 1, cached input 0.1, output 5. That is the ratio of
Codex's own prices. Free models cost no units.

## Codex alone

| Project | Checks | Can be installed | Units | Time | Own tests |
|---|---|---|---|---|---|
| Small | 13 of 13 | - | 21,508 | 49 s | - |
| Medium | 31 of 32 | yes | 51,198 | 109 s | 3 |
| Large | 36 of 36 | yes | 45,077 | 108 s | 3 |
| Together | 80 of 81 | | 117,783 | | |

One run each. A second run could come out a little different.

## AgentOS, round by round

Between the rounds the faults that a round had shown were fixed, so the rounds are no repetition of the
same version. Each cell: hidden checks, whether the program can be installed, units. All of them were graded
again at the end with the same last version of the checks (t1: as graded at the time). "Stopped" means that I ended
it early, or that it did not get to its end.

| Round | Small | Medium | Large |
|---|---|---|---|
| t1 | 12 of 13; 28,125 | 31 of 32, installs; 146,196 | 32 of 36; 124,150 |
| t2 | 13 of 13; 15,702 | stopped | stopped |
| t3 | 13 of 13; 14,199 | 24 of 32, installs; 26,214 | 35 of 36, installs without its page; 85,533 |
| t6 | stopped | 31 of 32, installs; 63,260 | 36 of 36, installs; 57,184 |
| t9 | 13 of 13; 9,993 | stopped | stopped |
| t10 | stopped | 31 of 32, does not install; 27,884 | 36 of 36, installs without its page; 45,807 |
| t11 | 13 of 13; 13,518 | 31 of 32, does not install; 22,680 | 34 of 36, installs; 25,099 |
| t12 | 13 of 13; 9,204 | 31 of 32, installs; 21,310 | 36 of 36, installs without its page; 60,232 |
| t13 | 13 of 13; 9,859 | 30 of 32, does not install; 103,398 | 34 of 36, installs without its page; 38,217 |
| t14 | 13 of 13; 8,190 | 32 of 32, does not install; 61,106 | stopped |
| t15 | 13 of 13; 12,369 | 30 of 32, installs; 85,744 | 36 of 36, installs without its page; 42,362 |
| t16 | 13 of 13; 14,566 | 32 of 32, does not install; 52,283 | 36 of 36, does not install; 37,109 |
| t17 | 13 of 13; 12,787 | 31 of 32, installs; 22,352 | 35 of 36, installs; 118,365 |
| t18 | 13 of 13; 9,534 | 32 of 32, installs; 31,032 | 35 of 36, installs; 57,658 |
| t19 | 13 of 13; 12,987 | stopped | 34 of 36, installs; 21,314 |
| t20 | 13 of 13; 10,520 | 32 of 32, installs; 19,266 | 36 of 36, installs; 21,727 |
| t21 | 13 of 13; 9,010 | 30 of 32, installs; 17,871 | 35 of 36, installs; 41,534 |
| t22 | 13 of 13; 9,581 | 32 of 32, installs; 132,646 | 36 of 36, installs; 42,791 |
| t23 | 13 of 13; 9,984 | 32 of 32, installs; 45,236 | 36 of 36, installs; 79,050 |

**Rounds t22 and t23 are green in everything.** t20 is green here too, but its server took the same room name twice
when ten requests came at the same moment. That shows only sometimes, so I do not count it.

### Senior credit, rounds t16 to t23

| Project | Codex alone | AgentOS, middle value | From - to | Difference of the middle value |
|---|---|---|---|---|
| Small | 21,508 | 10,252 | 9,010 - 14,566 | 52% less |
| Medium | 51,198 | 31,032 | 17,871 - 132,646 | 39% less |
| Large | 45,077 | 42,163 | 21,314 - 118,365 | 6% less |

The two green rounds were not cheaper than Codex alone: 185,018 and 134,270 units for all three, against 117,783.
The cheapest round (t20) needed 51,513. What made rounds dear, and what was done about it:

| Cause | Round | Units for that project | Now |
|---|---|---|---|
| A senior left the old program below the new one | t22, medium | 132,646 | refused at once, with the reason |
| A weak free model wrote the core | t17, large | 118,365 | it gets no program code any more |
| Six answers were cut off, and the senior wrote these parts | t23, large | 79,050 | Gemini may answer at more than twice the length |
| A free model wrote a wrong date into a test | t15, medium | 85,744 | the failed test comes with its rule |

The third one is only tested with stand-ins: the free requests of Gemini for that day were used up at 18:12. A round of
all three projects on the installed version is therefore still open.

### Where the credit of a review goes (seven rounds, t16 to t23)

| Project | Reading what is new | Reading again (cached) | Writing |
|---|---|---|---|
| Small | 66% | 7% | 28% |
| Medium | 52% | 6% | 42% |
| Large | 50% | 10% | 40% |

So what the senior already knows costs little when it is read again. A closer look at 25 reviews on the same evening
corrects a first reading of this table: **the draft itself is only about a quarter of the credit** (tests, README and
configuration 10 to 14%). The rest of the new input is the prompt around it, files that were shown again in later
messages, and its own answers. What makes a round dear is repetition: 13 times the tests failed after the senior's own
corrections, and 9 answers had to be sent back because an edit did not fit.

From that, and from the owner's rule that seniors plan and judge and free models do the work: the senior names what is
wrong instead of writing it, free models repair it, and it then sees only the lines that changed. The estimate for these
seven rounds, before any real run: a middle round costs 9 to 40% less than today. Short texts and cheap rounds gain
nothing.

## Blind check of the texts

Judges that do not know which text comes from where said which post they would rather publish.

| Texts | Votes for Codex alone | Votes for AgentOS |
|---|---|---|
| Three texts of 24 December (`BLIND_COMPARISON.md`), three judges | 9 | 0 |
| The posts of t21, t22 and t23 against the one of Codex alone, three judges | 9 | 0 |
| The post of t25, after the fix, three new judges | 0 | 3 |

The reason in the second row was always the same: with 80 words at most, the rain date and the rule for children
were missing, and the organisers stood there instead. Writers and reviewers now hear what comes first if there is
no room for all facts. The post of t25 has all of it, for 9,336 units (Codex alone: 21,508). One text and three votes
are a good sign and no proof.

## What was at work at the same time

Three windows, one for each project. Up to three seniors and eight free models worked at the same
moment. All three projects together took four to eight minutes; Codex alone needs four and a half for them, one
after the other. The agents used at most 582 MB of memory together (measured in round t11). If there is not enough free memory for one more, its step waits for its turn.

## What this does not show

- **I saw which hidden checks failed.** The general rules that I added afterwards (count lines also after a
  line break in a field, whole numbers in JSON, edges of a day, unknown ids in filters, the same request
  ten times at one moment) come from such failures. They are written for all requests, but on these three
  projects they help more than they will on others.
- **Five hidden checks were unfair and were corrected for both sides:** a byte order mark; a button known
  only by the words "show, load, view, refresh"; rooms chosen only from a list; labels of fields that are not
  visible yet; a date with a non-breaking space. Codex alone passed the last four before and after.
- **The first rounds looked better than they were.** The check of the installation had skipped itself for want
  of a build tool. Up to round t16, six programs could not be installed and five came without their page.
  Since round t17 all of them can.
- **Free supply decides a lot.** On this day nearly everything came from one model, Gemini 3.5 Flash-Lite. The
  others were used up or refused. With a weak model at the core (round t17) the large project cost more than
  twice as much as Codex alone.
- One run for each project and round, on one Mac, on one day.
