# Phase 5: three decisions for you

## Decided by you on 24 December 2026, 23:32

Your words: rules 1 to 4 for pictures as written below, "model can see photos no issue"; "for web search or research
or any work to extract data it should be allowed to perform browser use"; "for folder part it should always ask".

| | What AgentOS may do now | What stays off |
|---|---|---|
| **Pictures** | Free models at Cloudflare and Groq may see pictures that AgentOS made in the task, **and photos that belong to your task**. In `ASK` mode you are asked before the first picture of a task | Gemini never gets a picture. A picture that comes from a file that sounds private is not sent, unless you name that file |
| **Browser** | Open public pages in a real browser for searching, research and getting data out of them, and the pages that AgentOS built itself (`localhost`) | Signing in, sending forms, buying, downloading programs. You did not speak of these, so they need a new yes |
| **Files** | Move and rename in a folder that you name. **It always asks**, in every mode, with the whole list first, and one command brings everything back | Deleting. What is to go lands in a folder "To delete" that you empty yourself |

If I read one of these too narrowly or too widely, tell me. The questions as I asked them stand below.

### What was built on 25 December, and where I was more careful than your words

- **Pictures:** charts, pages and your own photos. What can show your own photos is asked about in **every** mode, not only in `ASK`. What a model saw in them goes neither to Gemini nor to Antigravity, because Antigravity is Google's, too. **If that is too careful for you, tell me.**
- **Browser:** it needs an installed Chrome, Brave, Edge or Chromium. It has no network of its own: AgentOS fetches what a public page needs.
- **Files:** only files directly in the folder you name. Folders in it stay as they are.
- **Your part:** pictures need a model that sees. Allow one: `agentos models allow cloudflare @cf/qwen/qwen3.8-27b`. Until then nobody looks at pictures, and AgentOS says so.

AgentOS can make text, code, tables, charts and videos. It cannot **see** a result, **use a browser**, or
**move and delete your files**. Each of these leaves the present limits, so each needs your yes. Nothing of it is built.

## 1. May a free model see pictures?

**What it would bring:** AgentOS could notice an empty chart, text that runs out of a slide, or a black video
frame. Today nobody checks how a result looks, and the screen says so ("Nobody has checked: looks").

| Way | What happens to the picture | Limit |
|---|---|---|
| **Cloudflare** (key is connected) | "Does not use Customer Content … to train AI models", and does not keep it after the request ([source](https://developers.cloudflare.com/workers-ai/platform/data-usage/), October 2026) | Shares the 10,000 neurons a day. Whether every seeing model is part of the free amount is not stated on the page, so AgentOS would check that first |
| **Groq** (key is connected) | "By default, Groq does not retain customer data". Logs can be kept up to 30 days to find faults or misuse ([source](https://console.groq.com/docs/your-data)). The page says nothing about training | `qwen3.8-27b`: 3 pictures a request. The page lists 100 requests a day, but not for which plan ([source](https://console.groq.com/docs/rate-limits)) |
| **Gemini, free** (key is connected) | Google uses what you send to improve its products, and people may read it. "Do not submit sensitive, confidential, or personal information" ([source](https://aistudio.google.com/docs/terms), March 2026) | The highest free limits |
| **On your Mac** (Ollama) | Never leaves the Mac | About 3 GB for a model that sees. Your Mac has 8 GB, and 2 GB were free when I looked. It would be slow and push other programs out |

**My recommendation:** yes, with these rules:

1. Only pictures that AgentOS **made itself** in the same task (charts, video frames, rendered pages). Never your photos, scans or screenshots.
2. Only Cloudflare and Groq. **Never Gemini.**
3. In `ASK` mode you are asked before the first picture of a task, and you see it.
4. A picture that contains private data (for example a chart of salaries) is not sent. AgentOS knows which files went into a program; if one of them sounds private, nobody sees the picture.

**By the way:** the Google rule applies to **text** as well, today. AgentOS already keeps back files that sound
private and removes keys, and it says so when you allow a model ("Free plans may keep them or use them for
training"). But ordinary project text goes to free Gemini models once you have allowed them. If that is not what
you want for a project: `agentos providers disable gemini`.

## 2. May AgentOS use a browser?

**What it would bring:** fill in forms, test a website that it built, read pages that need a real browser.

**Risk:** a page can contain text that tries to steer the agent, and a browser that is signed in can act in your name.

**My recommendation:** a small part now, the rest later.

- **Yes:** open pages that AgentOS itself built, from your Mac only (`localhost`), to look at them and test them. No sign-in, no other address.
- **Not yet:** pages of others, signed-in accounts, forms, purchases.

## 3. May AgentOS move and delete files?

**What it would bring:** "sort my downloads", "rename these photos".

**Risk:** the present safety rests on the fact that nothing of yours changes before you say yes, and that Git can bring everything back. Your folders outside of Git have no way back.

**My recommendation:** yes, but only like this:

1. You name the folder. AgentOS never leaves it.
2. It shows the whole list first: from where, to where. One yes for this list.
3. It **moves**, it never deletes. What is to go lands in a folder "To delete" that you empty yourself.
4. A list for undoing is written first, and one command brings everything back.
