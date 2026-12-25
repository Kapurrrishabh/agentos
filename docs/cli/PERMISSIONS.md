# Permissions and safety

## Modes

| Mode | Reading | Changing files in the task's paths | Running commands |
|---|---|---|---|
| `READ_ONLY` | Yes | No | No |
| `PLAN` | Yes | No | No |
| `ASK` (default) | Yes | After you confirm | After you confirm |
| `AUTO_EDIT` | Yes | Yes | After you confirm |

Change it with `/permission <mode>`. AgentOS asks before keeping a setting that allows more. Without a terminal, every question counts as "no".

## What no mode can change

- A task can only change the paths you gave it with `--scope`.
- Files with secrets, such as `.env` and private keys, are not readable through permission requests.
- Your branch changes only when you approve a proposal and then apply it. The approval covers that exact change, lasts 24 hours, and is checked again just before merging.
- A hosted model is used only if you allowed exactly that model as free. One that reports a cost is blocked at once.
- An API model at senior level changes files only through AgentOS: only the files you named, never one with secrets or behind a link, and it cannot run commands.
- Inference workers only read, through the same file rules. They cannot choose a web address, and what comes from the web is marked as data.
- A coding agent gets its own variables, never your keys for other providers.
- AgentOS does not run Git hooks from your repository.
- Moving files outside a project (`agentos files`) always asks, after the whole list. Only a person at a terminal can say yes, and an agent that AgentOS started is refused.
- A picture goes only to a model at Groq or Cloudflare that you allowed. What can show your own photos needs your yes each time.
- The browser that AgentOS opens has no network, no account and no memory. It is closed after one page.

## What this is not

AgentOS is not a sandbox. Coding agents and approved check commands run as your user. An agent asks before it acts because its own program supports that, and AgentOS answers for you by these rules. A program that ignored them would not be stopped by macOS. Changes outside a task's paths inside its copy of the repository are found before anything is saved; changes elsewhere on your Mac are not.

Approving a check command approves the command line, not the contents of the script it runs.
