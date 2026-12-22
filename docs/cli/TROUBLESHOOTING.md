# Troubleshooting

Start with `agentos doctor`. It changes nothing and says how to fix what it finds.

| Message | What to do |
|---|---|
| `DATABASE_NOT_INITIALIZED` | `agentos setup` |
| `DATABASE_UPGRADE_REQUIRED` | `agentos db upgrade`. It makes a backup first, and undoes itself if it fails. |
| `another project` | The ID belongs to a different project. Go to that folder, or put `--project <folder>` right after `agentos`. |
| `MISSING_WRITE_SCOPE` | Say which files the task may change: `/run --scope src/,tests/` |
| `CONFIRMATION_DENIED` | In `ASK` mode someone must confirm at a terminal. Or choose `/permission AUTO_EDIT`. |
| `NO_CODING_AGENT` | Install and sign in to Antigravity or Copilot, then run `agentos setup`. |
| `ALL_AGENTS_UNAVAILABLE` | Every senior agent has used up its quota or is not signed in. The message says when each one can work again. After signing in, name the agent: `/run <agent>`. |
| `RESOURCES_BUSY` | Another agent is running. AgentOS runs one at a time. |
| `OUTSIDE_OWNED_SCOPE` | The agent changed other files, so nothing was saved. Allow them with `/scope <task> <paths>` and `/resume <task>`, or reword the task. |
| `PREFLIGHT_FAILED` | Commit or stash your own changes, or switch to the target branch. Then `/apply` again. |
| `No checks have passed` | Set up [checks](USER_GUIDE.md#checks), or approve with `--accept-unverified`. |

**A task was interrupted.** After a crash or Ctrl+C, AgentOS says which task it was. `/resume <task>` makes it ready again. `/resume <session>` continues the agent's last session.

**Free models are never used.** Hosted ones have to be allowed one by one: `agentos models allow <provider>`. For local ones, check `agentos doctor`: Ollama may not be running, no model may be small enough, or too little memory may be free. `agentos routing simulate` says why each model was left out.

**Go back to an earlier database.** Backups are in `~/Library/Application Support/AgentOS/backups`. Close AgentOS, then `agentos db restore <file> --confirm`.

**Old worktrees take space.** `agentos workspaces gc` removes those of finished tasks. It keeps unmerged branches and unsaved changes.

**See what happened.** `agentos logs`, or `agentos logs --follow` in a second window. Secrets are removed before anything is written.

## Upgrade

```bash
~/.agentos-venv/bin/pip install --require-hashes -r backend/requirements-extras.lock
~/.agentos-venv/bin/pip install --no-deps --force-reinstall ./backend
agentos db upgrade
```

To go back, reinstall the earlier version and restore the backup that `agentos db upgrade` named.

## Uninstall

Remove `~/.agentos-venv` and the `agentos` link. Your data stays in `~/Library/Application Support/AgentOS` until you delete it. Remove keys first with `agentos disconnect <provider>`.
