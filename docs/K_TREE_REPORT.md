# AgentOS as a general system: report

24 December 2026, night. Nothing described here is committed.

## In short

AgentOS now takes any task that ends in files: posts, scripts, reports, videos, websites, notes, and code as before. A senior plans and divides, up to three free models work at the same time, AgentOS measures, a second free model checks, and the senior judges. In the last run of every kind of project, all hidden checks passed.

**A first comparison with a senior alone:** larger work, such as a report with a chart or code, cost about a third fewer senior tokens through the tree, with the same checks passed. In real quota that is about a fifth (see the correction in section 5). For short texts the tree saves nothing. These are single runs. Whether the texts please you is for you to say.

## 1. How it became as general as Claude Code

Claude Code can do everything because it has no fixed list of jobs. It understands, plans, acts, checks and corrects. AgentOS had eleven fixed ways, all for code, so a LinkedIn post got twelve test cases for a CSV import.

| What Claude Code can do | AgentOS until yesterday | AgentOS now |
|---|---|---|
| Take any task | Only code | Any task that ends in files |
| Plan for the task at hand | Fixed steps | Parts, order, conditions and programs, planned for each task |
| Write files | Code | Texts, tables, scripts, pages, code |
| Run programs | Only checks you had set up | Programs that the result needs, each version after your yes |
| Check itself and correct | Tests only | Measures length, speaking time, content, tables, pictures, videos; sends errors back down |
| Follow-ups | Only by naming the file | "Make it shorter" knows what you mean |
| Work in any folder | Only with Git | Offers to start a history |

**Still missing:** it cannot look at pictures and videos, move, rename or delete your files, or use a browser and other apps.

## 2. What makes it different

One strong model pays full price for every word. AgentOS is a tree:

```text
You
 └─ AgentOS (a program, no model): decides how wide the tree gets, runs the gates
     ├─ senior as lead: plans, divides, judges          (costs quota)
     │   ├─ free model: part 1 ┐
     │   ├─ free model: part 2 ├─ up to 3 at the same time
     │   └─ free model: part 3 ┘
     └─ second senior: independent review, when you want it
```

- **A senior is asked** once for a small task and twice for a normal one. If its own version fails, it gets the measurement once more.
- **No single point of failure:** Copilot had no quota and Antigravity 2 %, so Codex led nearly everything. It only reads, so it dictates its edits and AgentOS applies them.
- **Safer programs:** they run without network, cannot read your other files, and work in a copy that is thrown away.

## 3. Your architecture

| Your idea | Where it is now |
|---|---|
| AgentOS on top as orchestrator | Chooses the way, the width and the senior; measures; decides nothing by taste |
| Seniors delegate, review and improve | The lead writes the plan, later judges the result and corrects it |
| Free models do the work | They write every part, and errors go back to them first |
| K-tree with several sessions for each senior | Up to 6 parts, 3 at the same time |
| Shared memory in Markdown and graph | Workers and lead get the facts and rules of the project. What sounds private stays out unless you name it |
| Dynamic routing | The senior with more quota goes first; a refused answer goes to the next |
| Only free plans, your yes before changes, merges and programs | Unchanged |

## 4. Quality control

| Gate | What happens there |
|---|---|
| 1. Plan → worker | A plan is put right: a missing script is added, a new file never takes the name of one that is there |
| 2. Worker → AgentOS | Every measurable condition, scope, secrets, syntax, and whether a script can start |
| 3. Worker → senior | A second free model answers questions and compares every claim with your facts. What nobody answered is told to the senior |
| 4. Program run → senior | The result itself is measured. A crash goes back to a free model, at most twice |
| 5. Senior → you | Everything is measured again. No free model changes a text after the senior |
| 6. You | You see the result, not only the script, and decide |

The research behind it is in `K_TREE_DESIGN.md`.

## 5. Real results

The last run of each kind. Senior tokens include cached input, which is counted fully here.

| Project | Hidden checks | Senior tokens | First run |
|---|---|---:|---:|
| LinkedIn post from a facts file | AgentOS's own checks passed | 5,958 | 32,724 |
| Summary of meeting notes | complete, read by me | 5,926 | 6,034 |
| 60 second script in Hindi | 7 of 7 | 15,581 | 12,724, too short |
| Text rewritten, in two languages | 6 of 6 | 12,900 | 25,173 |
| Launch package, six files | 10 of 10 | 14,852 | 27,071, 9 of 10 |
| Sales report with chart | 7 of 7 | 19,002 | 79,698, 6 of 7 |
| Silence cut out of a video | 7 of 7 | 14,366 | 25,853 |
| One-page website | every fact, good on a phone | 27,714 | only one run |
| Notes to a to-do list and an email | right, read by me | 24,698 | only one run |
| Code: export for `notes` | 12 of 12 | 29,663 | 53,440 |

These are single runs, and AgentOS changed between them.

**What was not good:** "Make it shorter" for the sales report first said everything twice, and after my correction the sentence I had asked for was gone. The numbers were right, but it took 38,353 further tokens. Charts are right but plain.

### The tree against a senior alone

The same task on nearly the same version, once with free models and once with Codex doing everything itself. Both inside AgentOS, each with its own plan, and with the same checks and safety.

| Project | With the tree | Senior alone | Difference | Hidden checks, both |
|---|---:|---:|---:|---|
| Sales report with chart | 19,002 | 29,877 | −36 % | 7 of 7 |
| Code: export for `notes` | 29,663 | 45,753 | −35 % | 12 of 12 |
| Launch package, six short files | 14,852 | 13,130 | +13 % | 10 of 10 |
| LinkedIn post | 5,958 | 5,364 | +11 % | AgentOS's own checks |

- **Why short texts gain nothing:** to judge a text, a senior has to read it, and that costs as much as writing it.
- **Where the free models help:** scripts and code, which are long to write and shorter to correct.
- **Quality:** the checks were the same, but the senior's own chart was better: values at the axis and grid lines. It lacked the euro sign.

**Correction, 24 December:** raw tokens overstate the saving. Codex counts cached input at a tenth and output five times as much as new input, which 109 recorded requests on this account confirm. Measured that way, the tree saved about 21% for the sales report and 17% for the code, and cost 26% more for the launch package. The post is not comparable, because part of its input happened to be cached.

**What I would change next:** for a short text, no senior at all if AgentOS's measurements and the second free model find nothing wrong. Then it costs no quota, and you can still ask a senior with one key. That changes your rule that a senior looks at everything, so it is your decision.

## 6. What the evening found

About 60 faults came to light and are repaired, more than half of them through two independent reviewers, who refused the first versions. The most serious ones:

- A post "based on brand.md" replaced `brand.md`.
- A program could lead AgentOS out of its copy, read other programs' keys, or send data out through a page that you open.
- A free model added invented promises after the senior's review.
- Senior tokens were counted too low in two runs. The records are corrected.
- **Three of my own test runs started the real Codex on your account by mistake**, for a few short turns. That cannot happen any more.

Both reviewers accept this version with conditions, which are repaired. They are my own internal reviewers, not the Codex Reviewer.

**Final check** of the package that is installed on your Mac now (run `g28a`, 24 December, 01:12): 2,580 tests passed, 2 skipped because they ask real providers, none failed. Clean installation and upgrade work, and the packages have no known vulnerabilities.

## 7. What only you can decide

1. The commit and push of all this. It exists only on this Mac.
2. Short texts without a senior, if every check is clean?
3. How good the texts are. Three pairs are ready in `BLIND_COMPARISON.md`; you choose without knowing which is which.
4. Whether Kiro joins as a further senior.
