> **Audit Provenance:** Role E — Platform, Packaging & Forward-Deployed Architect | Subagent Conversation ID: `43626cfb-160c-40c9-bed7-c8f3407f34ba` | Source: `transcript_full.jsonl` line `81` (`42,297` chars recovered verbatim, zero findings omitted or modified) | Summary counts: 15 findings (E-01..E-15): 0 BLOCKER, 2 CRITICAL, 6 HIGH, 6 MEDIUM, 1 LOW. | Recovery status: Original parent inbox delivery was complete; verified byte-for-byte against `transcript_full.jsonl`.

# Role E — Platform, Packaging & Forward-Deployed Architecture Audit Report

**Target:** `/Users/rishabhkapur/Desktop/agentos` (working tree at `HEAD=39acf93`, `main`)  
**Scope:** Native macOS installability, packaging, dependencies, multi-repo isolation, Apple Silicon compatibility, CLI/launcher reliability, provider discovery, observability, upgrade/backup/restore, and documentation drift. (Docker and remote deployment out of scope.)  
**Mode:** Strictly read-only audit; zero files modified.  
**Environment Observed:** macOS `25.6.0 arm64`, `hw.memsize=8589934592` (8 GB Apple Silicon), `pagesize=16384`, system `python3=3.12.7`, `backend/.venv=3.13.9`, `.venv-clean=3.13.1`, `.venv-wheel=3.13.1`.

---

## Executive Summary

AgentOS is **not yet production-ready for native macOS distribution or multi-repository daily use**, despite having a working single-repo wheel installation and solid Keychain/DB URL validation foundations (`backend/alembic/env.py:resolve_database_url`, `backend/app/credentials/security.py`). Two **CRITICAL** packaging/runtime defects affect first-run installability and data integrity (broken editable installs on macOS Python 3.13 contradicted by in-app install hints, and CWD-relative SQLite/env discovery causing silent DB split-brain — already evidenced by two divergent `agentos.db` files in the repo). Additional **HIGH** findings cover broken macOS memory pressure probing on 8 GB Apple Silicon Macs, corrupted/iCloud-conflicted `backend/.venv`, excluded Alembic migrations in wheels, absent logging/diagnostics (with stubbed `logs --follow`), and target-repo pollution (`.agentos/` and `__pycache__/*.pyc`).

**Counts:** 0 BLOCKER | 2 CRITICAL | 6 HIGH | 6 MEDIUM | 1 LOW (15 findings total).

### What Is Working Well (Verified)
- `backend/alembic/env.py:20-48` (`resolve_database_url`) properly enforces `AGENTOS_DATABASE_URL` > `sqlalchemy.url` > default precedence, validates URLs via `make_url()`, and avoids exposing credentials or `%`-interpolation errors.
- `backend/app/database/session.py:10-16` configures SQLite `foreign_keys=ON`, `busy_timeout=5000`, and `journal_mode=WAL` on every connection.
- `backend/app/mcp/provider_configs.py:17-31` accurately avoids unsupported `cwd` in Antigravity stdio MCP config and pins `AGENTOS_DATABASE_URL` when `backend_cwd` is provided.
- `backend/app/providers/executable.py:5-20` checks `/opt/homebrew/bin`, `/usr/local/bin`, and `~/.local/bin` before `shutil.which` and filters out VS Code's internal `globalStorage/github.copilot-chat` shim.
- `backend/app/credentials/security.py:13-27` allowlists secure OS keyring backends and `agentos_console.py` / wheel binary executes cleanly from `/tmp` (`backend/.venv/bin/agentos --help` exits 0).

---

## Independent Verification of Phase 4.5 Findings

| Prompt Ref | Topic | Classification | Exact Evidence (`file:line` & Live Verification) |
| --- | --- | --- | --- |
| **#1** | `.agentos/` dirty merge / multi-repo pollution | **CONFIRMED** | `MarkdownMemoryStore.initialize()` (`backend/app/memory/markdown_store.py:80-118`) creates `.agentos/memory/`, `.agentos/rules/`, `.agentos/context/` inside `project_root` without updating `.gitignore` or `.git/info/exclude`. Called unconditionally on every coding turn at `backend/app/tui/shell.py:293`. `ProjectGraphStore.__init__()` (`backend/app/memory/graph_store.py:63-66`) similarly creates `.agentos/graph/`. `GitIntegrationManager.apply_merge()` (`backend/app/workspaces/integration.py:441-446`) runs raw `git status --porcelain` with no ignore filter and rejects merging onto any dirty tree. `.gitignore:14-15` ignores `.agentos/graph/` and `backend/.agentos/` but NOT root `.agentos/memory/`, `.agentos/rules/`, or `.agentos/context/`; `.agentos/implementation_state.json` is tracked and dirty. |
| **#2** | `__pycache__` staged in commits / missing `.gitignore` handling | **CONFIRMED** *(in target task worktrees; clean in main AgentOS git index)* | `WorkspaceService.preserve_failed_changes()` (`backend/app/services/workspace_service.py:150`) and `WorkspaceService.checkpoint_successful_changes()` (`backend/app/services/workspace_service.py:169`) blindly run `git add -A` with no `.gitignore`/bytecode filtering. By contrast, `GitIntegrationManager.inspect_worktree_status()` (`backend/app/workspaces/integration.py:129-144`) hides `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `.mypy_cache/`, and `*.pyc`, creating a mismatch between status inspection and checkpoint commits. In the **AgentOS repo itself**, `.gitignore:3,5` ignores `__pycache__/` and `*.py[cod]`, and `git ls-files '*__pycache__*' '*.pyc'` is empty (likewise `rescue/phase45-accidental-commit` contains no `__pycache__` or `.pyc` files). |
| **#7** | Interactive TTY unverified | **CONFIRMED** | `AgentOSTerminal.run_loop()` (`backend/app/tui/shell.py:883-913`) uses raw built-in `input()` with no `isatty()` check, no readline/prompt_toolkit editing or history, and only manual `"""` / trailing-`\` multiline handling. `connect_provider()` (`backend/app/cli.py:2018-2020`) calls `typer.prompt(..., hide_input=True)` without checking `console.is_terminal` (unlike `approve_workspace_write` at `cli.py:131` and `setup_cmd` at `cli.py:2096`). `PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md:137` records that testing used piped stdin, not a human PTY. |
| **#8** | 8 GB Apple Silicon Mac resource pressure | **CONFIRMED** *(note doc numbering discrepancy)* | Live host check: `hw.memsize=8589934592` (8 GB), `pagesize=16384`. `vm_stat` showed `Pages free: 4117` (~64.3 MB), `Pages inactive: 85849` (~1341.4 MB), `Pages speculative: 7616` (~119.0 MB), `Pages purgeable: 34` (~0.5 MB), `Pages occupied by compressor: 156584` (~2.45 GB), `Swapouts: 112228651`. Because `default_free_memory_mb()` (`backend/app/workforce/resources.py:64-82`) only counts `Pages free`, it reads ~64 MB (< `min_free_memory_mb=512` at `:35`), triggering false-positive critical memory pressure deferrals for `CODING_AGENT` and `LOCAL_OLLAMA` (`:181-195`). **Numbering note:** In `PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md`, limitation `#8` (`:138`) is actually the retained rescue branch `rescue/phase45-accidental-commit` (also **CONFIRMED** present via `git branch -a`), while 8 GB Mac pressure/defaults appear at `:125` and limitation `#6` (`:136`). |

---

## Detailed Findings

### E-01 — Editable install broken on macOS Python 3.13 (`UF_HIDDEN` `.pth`), yet runtime error hints still tell users to run `pip install -e`
- **ID:** E-01
- **Role:** Role E
- **Severity:** CRITICAL
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `.venv-clean/lib/python3.13/site-packages/__editable__.agentos-0.1.0.pth`
  - `backend/app/cli.py:1124,1130` (`providers_configure`)
  - `backend/app/inference/providers/gemini/adapter.py:67`
  - `backend/app/inference/providers/groq/adapter.py:59`
  - `docs/cli/TROUBLESHOOTING.md:3`
- **Description:** On macOS, editable installs generate `.pth` files that inherit the `UF_HIDDEN` (`hidden`) flag; Python 3.13's `site.py` skips them. Despite `docs/cli/TROUBLESHOOTING.md:3` explicitly warning to avoid editable installs and use wheel installs instead, runtime CLI/adapter error messages still instruct users to run `pip install -e '.[inference]'`.
- **Evidence:**
  - `ls -lO .venv-clean/lib/python3.13/site-packages/__editable__.agentos-0.1.0.pth` → `-rw-r--r--@ ... hidden 85 ... __editable__.agentos-0.1.0.pth`.
  - Running `.venv-clean/bin/agentos --help` fails immediately with: `ModuleNotFoundError: No module named 'agentos_console'`.
  - `backend/app/cli.py:1124,1130`: `pip install -e '.[inference]'`.
  - `gemini/adapter.py:67` & `groq/adapter.py:59`: `pip install -e '.[inference]'`.
- **Expected vs observed:** Expected any documented install command and runtime remediation hint to produce a working `agentos` binary in a fresh venv. Observed `.venv-clean/bin/agentos` crashing on import and in-app hints directing users into the exact broken install path.
- **Impact:** Fresh installs following hints fail immediately on macOS Python 3.13 (and optional SDK instructions break existing wheel installs if run with `-e`).
- **Recommended remediation:** Replace all `pip install -e '.[inference]'` hints with non-editable wheel/extra installs (or `pip install --no-build-isolation` / standard `pip install './backend[inference]'`), and document a single canonical native macOS install script (e.g., `scripts/install_macos.sh`) that builds a wheel into a persistent location or uses `uv tool install` / `pipx install`.
- **Dependencies:** Coordinates with E-04 and E-13.
- **Concrete acceptance criteria:** In a fresh Python 3.12 and 3.13 venv on macOS, following README + CLI optional-extra hints installs `agentos` without `UF_HIDDEN` `.pth` failures, `agentos --help` succeeds from `/tmp`, and `grep -rn "pip install -e" backend/app` returns zero hits.

---

### E-02 — CWD-relative SQLite DB path and `.env` discovery cause silent multi-repo split-brain and bypass Alembic
- **ID:** E-02
- **Role:** Role E
- **Severity:** CRITICAL
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/config.py:7,11` (`Settings.model_config`, `Settings.database_url`)
  - `backend/alembic.ini:5` (`sqlalchemy.url`)
  - `backend/alembic/env.py:11` (`DEFAULT_DATABASE_URL`)
  - `backend/app/cli.py:110-112` (`db()`)
  - `.env.example:1`
- **Description:** `Settings.database_url` defaults to `sqlite:///./agentos.db` and `Settings` reads `.env` from the current working directory. `cli.py:db()` calls `Base.metadata.create_all(bind=engine)` directly without running or checking Alembic revisions. Launching `agentos` from any user repository without `AGENTOS_DATABASE_URL` silently creates a brand-new `agentos.db` (plus `-shm`/`-wal`) inside that repository, unstamped by Alembic (`alembic_version` absent).
- **Evidence:**
  - Split-brain **already occurred inside AgentOS itself**:
    - `/Users/rishabhkapur/Desktop/agentos/agentos.db`: `14` tables, `alembic_rev=None`, `projects=[]` (4096 B + 259 KB WAL).
    - `/Users/rishabhkapur/Desktop/agentos/backend/agentos.db`: `31` tables, `alembic_rev=a7b5c2d4e608`, `projects=[('c0fe9f77-...', 'Local AgentOS Project', '/Users/rishabhkapur/Desktop/agentos/backend')]`.
  - `backend/app/config.py:7`: `SettingsConfigDict(env_prefix="AGENTOS_", env_file=".env", extra="ignore")`.
  - `backend/app/mcp/provider_configs.py:18-20`: if `backend_cwd` is omitted, Antigravity MCP config omits `AGENTOS_DATABASE_URL` too.
- **Expected vs observed:** Expected a single deterministic XDG/macOS application data path (e.g., `~/Library/Application Support/AgentOS/agentos.db` or `~/.agentos/agentos.db`) with explicit `--db` / `AGENTOS_DATABASE_URL` override, and `.env` loaded from app config dir rather than arbitrary target repos. Observed silent per-CWD DB creation with missing Alembic version tracking and untrusted target-repo `.env` loading.
- **Impact:** Data loss/confusion across repos, dirty target repositories containing `agentos.db*`, unstamped schemas that break future Alembic migrations, and risk of a target repo's `.env` silently overriding `AGENTOS_DATABASE_URL` or `AGENTOS_LOCAL_TOKEN`.
- **Recommended remediation:** Default `database_url` to an absolute macOS app-data path (`~/Library/Application Support/AgentOS/agentos.db` or `~/.local/share/agentos/agentos.db`, respecting `AGENTOS_HOME` / `AGENTOS_DATABASE_URL`). Stop loading `.env` from arbitrary CWD (only load from app config dir or explicit flag). Remove silent `Base.metadata.create_all` in favor of Alembic upgrade/check on startup (or refuse unmigrated DBs with a clear command hint).
- **Dependencies:** Coordinates with E-05 and E-12.
- **Concrete acceptance criteria:** Running `agentos status` from two different empty temp directories without `AGENTOS_DATABASE_URL` uses the same single DB under app-data dir, creates zero `agentos.db*` files in either repo, ignores a dummy `AGENTOS_DATABASE_URL` inside the repo's `.env`, and displays schema revision in `agentos doctor`.

---

### E-03 — Broken macOS `vm_stat` memory probes trigger false-positive critical memory pressure on 8 GB Apple Silicon Macs
- **ID:** E-03
- **Role:** Role E
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/workforce/resources.py:35-36,64-82,85-90,181-195` (`default_free_memory_mb`, `_process_rss_mb`, `admit`)
  - `backend/app/tui/shell.py:93-113` (`_memory_summary`)
- **Description:** Memory probing is duplicated in two files with identical defects:
  1. Hardcodes Apple Silicon `16384` bytes/page instead of parsing `(page size of NNNN bytes)` from `vm_stat` line 1 (wrong by 4x on 4096-byte Intel Macs).
  2. Counts only `Pages free`, ignoring `Pages inactive`, `Pages speculative`, and `Pages purgeable`. In `resources.py:75-79`, `or line.startswith("Pages inactive:")` is a dead branch immediately gated out by `if line.startswith("Pages free:")`.
  3. Calls `subprocess.run(["vm_stat"], timeout=2)` synchronously inside `snapshot()`, `admit()`, `should_unload_ollama_model()`, and `render_banner()`, blocking the asyncio event loop.
  4. `_process_rss_mb()` (`resources.py:86`) reads `ru_maxrss` (peak lifetime RSS, not current RSS) while naming the field `process_rss_mb`.
- **Evidence:** Live `vm_stat` on this 8 GB M-series Mac: `Pages free: 4117` (`64.3 MB`), `Pages inactive: 85849` (`1341.4 MB`), `Pages speculative: 7616` (`119.0 MB`), `Pages purgeable: 34` (`0.5 MB`). `default_free_memory_mb()` returns `~64 MB` (< `min_free_memory_mb=512`), causing `admit()` to reject `CODING_AGENT` and `LOCAL_OLLAMA` even with ~1.5 GB reclaimable memory.
- **Expected vs observed:** Expected accurate macOS available-memory calculation using parsed page size and macOS `memory_pressure` / reclaimable pages, computed once in a shared helper without blocking async callers. Observed hardcoded `16384`, dead branch, duplicate helper, and false critical-pressure rejections.
- **Impact:** Local Ollama and coding-agent admission can falsely deadlock on healthy 8 GB Apple Silicon Macs; Intel Macs misreport memory by 4x.
- **Recommended remediation:** Consolidate `_memory_summary()` and `default_free_memory_mb()` into one helper that parses `vm_stat`'s page size dynamically (and optionally queries `sysctl -n kern.memorystatus_vm_pressure_level` on macOS, reporting free + inactive + speculative + purgeable as reclaimable/available separately from strictly free). Rename or document `peak_rss_mb` accurately. Run subprocess probes via `asyncio.to_thread` or cache briefly (e.g., 1–2s TTL).
- **Dependencies:** None.
- **Concrete acceptance criteria:** Unit tests cover 16384-byte and 4096-byte `vm_stat` fixtures and Linux fallback; `shell.py` reuses the single helper; `vm_stat` is never invoked twice per turn; `memory_pressure` / available-MB metric distinguishes strictly free vs reclaimable pages.

---

### E-04 — Active `backend/.venv` is corrupted by `--no-deps` installs and iCloud Drive (`~/Desktop`) sync artifacts
- **ID:** E-04
- **Role:** Role E
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/.venv/lib/python3.13/site-packages/rich-13.9.4.dist-info/` vs `rich-15.0.0.dist-info/`
  - `backend/.venv/lib/python3.13/site-packages/agentos_console 2.py`
  - `backend/.venv/bin/agentos 2`
  - `.venv-wheel/lib 2`
  - `backend/.venv/lib/python3.13/site-packages/agentos-0.1.0.dist-info/direct_url.json`
  - `docs/cli/TROUBLESHOOTING.md:3`
- **Description:** The active virtualenv has both dependency corruption and iCloud Drive conflict files because the project lives inside `~/Desktop/agentos` (iCloud-synced Desktop & Documents):
  - `pip check` fails: `agentos 0.1.0 has requirement rich<14,>=13.9, but you have rich 15.0.0.`
  - `importlib.metadata.version("rich")` returns `None` because both `rich-13.9.4.dist-info` (complete) and `rich-15.0.0.dist-info` (empty stub containing only `licenses/`) coexist.
  - Installed dev packages violate `pyproject.toml` pins (`pytest 9.2.0` vs `<9`, `pytest-asyncio 1.5.0` vs `<1`).
  - `direct_url.json` points to `file:///tmp/agentos_phase45_wheel/agentos-0.1.0-py3-none-any.whl`, which no longer exists on disk.
  - Three iCloud duplicate/conflict entries (`* 2*`) exist inside venvs, including `agentos_console 2.py` flagged `hidden,compressed,dataless`.
- **Evidence:** Direct `ls -lO`, `find -name '* 2*'`, `pip check`, `importlib.metadata.version()`, and `cat direct_url.json` outputs.
- **Expected vs observed:** Expected a clean, reproducible venv passing `pip check`, with no cloud-evicted or duplicate files. Observed broken metadata, version drift masked by `--no-deps` guidance, and iCloud conflict stubs inside the venv.
- **Impact:** Unreproducible runtime behavior, unexpected crashes if iCloud evicts a `.py` or SQLite WAL file, and false confidence from `--no-deps` wheel installs skipping constraint checks.
- **Recommended remediation:** Relocate project/venvs outside iCloud-synced `~/Desktop` (or document creating venvs in `~/.local/share/agentos/venv` or adding `.nosync`). Rebuild `backend/.venv` cleanly from a lockfile (`uv.lock` / `pip-compile`). Remove `--no-deps` from default user troubleshooting guidance so dependency conflicts are caught.
- **Dependencies:** Coordinates with E-01 and E-09.
- **Concrete acceptance criteria:** `python -m pip check` exits 0 in the active venv; `importlib.metadata.version("rich")` returns a single valid version matching `pyproject.toml`; zero `* 2*` or `dataless` files exist in the venv; repo docs warn against iCloud-synced venvs/SQLite DBs.

---

### E-05 — Wheel excludes Alembic migrations; no packaged upgrade, rollback, backup, or restore workflow
- **ID:** E-05
- **Role:** Role E
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/pyproject.toml:25-27` (`exclude = ["alembic*", "app.tests*"]`)
  - `backend/alembic.ini:1-5`
  - `backend/alembic/versions/` (10 migration files)
  - `backend/app/cli.py:110-112` (`db()`)
- **Description:** The built wheel excludes `alembic*` and does not include `alembic.ini` as package data. Users installing the wheel outside the source checkout have no way to run `alembic upgrade head`, check migration status, downgrade/rollback, or create WAL-safe backups/restores. In addition, the only backups (`backend/agentos.db.bak.20261219T172136Z*`, `backend/agentos.db.bak.20261220T130751Z`) were created manually; note the earlier backup even has companion `-shm`/`-wal` files, indicating risk if copied naively instead of using SQLite's online backup API (`sqlite3 .backup` / `VACUUM INTO`).
- **Evidence:** `backend/pyproject.toml:27` excludes `alembic*`; grep across `backend/app` for `backup|restore|rollback|vacuum` found zero CLI DB backup/restore/migration commands (only `markdown_store.py:128` file history and `locks.py` SQLAlchemy transaction rollbacks).
- **Expected vs observed:** Expected wheel installs to bundle migrations and expose `agentos db migrate|status|backup|restore` using SQLite's safe backup API before upgrades. Observed migrations stripped from wheels and zero DB lifecycle commands.
- **Impact:** Standalone wheel installs cannot safely upgrade schemas across releases; manual `cp` backups during WAL mode risk corrupt/incomplete DB snapshots.
- **Recommended remediation:** Bundle Alembic scripts + config inside `app/migrations/` (or `package-data`), add programmatic `alembic` commands (`agentos db status`, `agentos db upgrade`, `agentos db downgrade`, `agentos db backup`, `agentos db restore`) using `sqlite3.Connection.backup()` and automatic pre-upgrade backups with `PRAGMA integrity_check`.
- **Dependencies:** Coordinates with E-02.
- **Concrete acceptance criteria:** A wheel-only install in an isolated `/tmp` directory (no source checkout present) runs `agentos db upgrade`, `agentos db status`, `agentos db backup`, and `agentos db restore` cleanly with `integrity_check == ok`.

---

### E-06 — Zero structured logging, file logging, or crash diagnostics; `agentos logs --follow` is a stub
- **ID:** E-06
- **Role:** Role E
- **Severity:** HIGH
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/cli.py:1757-1766` (`logs`)
  - Entire `backend/app/` tree (0 `logging` imports)
- **Description:** There is zero Python `logging` setup, structured JSON log output, rotating log file, or crash/traceback diagnostic bundle anywhere in `backend/app/`. The only CLI observability command, `agentos logs --follow`, dumps all `ProviderEvent` rows once and prints `"Follow mode is ready; polling is bounded by this process."` without polling or tailing.
- **Evidence:** `grep -rnE "import logging|getLogger|basicConfig" backend/app --exclude-dir=tests` returned zero matches. `backend/app/cli.py:1757-1766` shows no loop, sleep, or streaming logic when `follow=True`.
- **Expected vs observed:** Expected rotating redacted structured logs under `~/Library/Logs/AgentOS/` (or `~/.agentos/logs/`), working `--follow` polling/streaming, and a `agentos doctor --bundle` / diagnostic export for forward-deployed support. Observed zero logging infrastructure and a misleading `--follow` flag.
- **Impact:** Silent failures (e.g., `except Exception:` swallowing errors in `providers/discovery.py:76`, `ollama/adapter.py:103,115,149,168`, `resources.py:80`) cannot be diagnosed in the field.
- **Recommended remediation:** Add centralized `logging` config (JSONL rotating file handler piped through `SecretRedactor`), add real bounded polling + `Ctrl-C` handling to `agentos logs --follow` (with `--limit`, `--since`, `--task`, `--level`), and expose `agentos doctor --json`.
- **Dependencies:** Should integrate with existing `SecretRedactor` (`backend/app/credentials/security.py`).
- **Concrete acceptance criteria:** Running commands writes redacted JSONL logs to app log dir; `agentos logs --follow` streams newly inserted `ProviderEvent` rows within 2s and exits cleanly on `SIGINT`; `agentos doctor --json` outputs machine-readable diagnostics with zero secrets.

---

### E-07 — `MarkdownMemoryStore` and `ProjectGraphStore` pollute target repos with unignored `.agentos/`, blocking merges
- **ID:** E-07
- **Role:** Role E
- **Severity:** HIGH
- **Confidence:** CONFIRMED *(matches Phase 4.5 #1)*
- **Affected paths/symbols/lines:**
  - `backend/app/memory/markdown_store.py:80-118` (`initialize`)
  - `backend/app/memory/graph_store.py:63-66` (`ProjectGraphStore.__init__`)
  - `backend/app/tui/shell.py:293` (`_run_real_coding_turn`)
  - `backend/app/workspaces/integration.py:441-446` (`apply_merge`)
  - `.gitignore:14-15`
- **Description:** Initializing memory or graph stores creates `.agentos/` directories inside the user's target repository without ensuring `.agentos/` is ignored (e.g., via `.git/info/exclude`). `apply_merge()` runs raw `git status --porcelain` and refuses to merge when `.agentos/` is untracked. In the AgentOS repo itself, `.gitignore:14-15` only ignores `.agentos/graph/` and `backend/.agentos/`, leaving root `.agentos/implementation_state.json` tracked and modified.
- **Evidence:** Directly verified in source lines above and via `git status --short` showing `M .agentos/implementation_state.json`.
- **Expected vs observed:** Expected AgentOS runtime state either outside user repos or excluded via `.git/info/exclude` so target working trees remain clean and mergeable. Observed untracked `.agentos/` aborting `apply_merge()`.
- **Impact:** Breaks real multi-turn coding/merge workflows on any repo that does not pre-ignore `.agentos/`.
- **Recommended remediation:** Default runtime artifacts (graph DB, caches, context dumps) to external app-data storage keyed by repo hash/ID, or write `.agentos/` into `.git/info/exclude` (without modifying the user's tracked `.gitignore` unless requested).
- **Dependencies:** Coordinates with E-02 and E-08.
- **Concrete acceptance criteria:** Running a coding turn + `/approve` + `/apply --allow-protected` on a brand-new Git repo with no `.gitignore` completes cleanly with `git status` clean and zero untracked `.agentos/` entries.

---

### E-08 — `WorkspaceService` checkpoints run `git add -A`, staging `__pycache__/*.pyc` in un-ignored repos
- **ID:** E-08
- **Role:** Role E
- **Severity:** HIGH
- **Confidence:** CONFIRMED *(matches Phase 4.5 #2)*
- **Affected paths/symbols/lines:**
  - `backend/app/services/workspace_service.py:146-180` (`preserve_failed_changes`, `checkpoint_successful_changes`)
  - `backend/app/workspaces/integration.py:129-144,441-446` (`inspect_worktree_status`, `apply_merge`)
- **Description:** Both checkpoint methods execute `self._git(path, "add", "-A")` unconditionally, staging transient files (`__pycache__/`, `*.pyc`, `.pytest_cache/`, `.ruff_cache/`, `.DS_Store`, `.agentos/`) in repos without a matching `.gitignore`. Worse, `inspect_worktree_status()` explicitly filters out those transient prefixes while `apply_merge()` does not, creating inconsistent cleanliness semantics.
- **Evidence:** Lines `150` and `169` of `workspace_service.py` vs lines `129-144` and `441` of `integration.py`.
- **Expected vs observed:** Expected checkpoint commits to exclude transient build/cache/runtime artifacts consistently with `inspect_worktree_status()` and `apply_merge()`. Observed `git add -A` committing bytecode caches into task branches.
- **Impact:** Pollutes user git history and PR diffs with binary `.pyc` and cache files.
- **Recommended remediation:** Share one artifact-exclusion list across `WorkspaceService`, `GitIntegrationManager.inspect_worktree_status()`, and `apply_merge()`. Pass explicit pathspecs (or exclude patterns via `:(exclude)...`) when staging, and never stage `.agentos/` or `*.py[cod]` / `__pycache__/` / `.DS_Store`.
- **Dependencies:** Coordinates with E-07.
- **Concrete acceptance criteria:** Running a task that executes pytest inside a repo with no `.gitignore` produces a task commit containing only intended source/test changes and zero `__pycache__/`, `*.pyc`, or `.pytest_cache/` files.

---

### E-09 — Packaging dependency boundary and metadata defects in `backend/pyproject.toml`
- **ID:** E-09
- **Role:** Role E
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/pyproject.toml:5-16,32-49`
  - `backend/app/memory/graph_store.py:10`
- **Description:** Several optional vs required dependency boundaries are inconsistent or redundant:
  - `ladybug>=0.23,<1` is listed in **both** required `dependencies` (`:10`) AND optional `[graph]` (`:41-43`); `graph_store.py:10` imports `ladybug` unconditionally at module top level (and `cli.py:55` imports `ProjectGraphStore` at top level!), so `ladybug` cannot actually be made optional without lazy importing.
  - `httpx>=0.28,<1` is duplicated in required `dependencies` (`:8`) AND `[dev]` (`:45`).
  - `[mcp]` (`mcp>=1.0,<2`, `:38-40`) is declared as an optional extra, yet `mcp` is **never imported anywhere** in `backend/app/` (`app/mcp/server.py` is hand-rolled JSON-RPC 2.0 over stdio).
  - `rich>=13.9,<14` (`:13`), `pytest>=8.3,<9` (`:46`), and `pytest-asyncio>=0.24,<1` (`:47`) do not match installed versions in `backend/.venv` (`rich 15.0.0` stub, `pytest 9.2.0`, `pytest-asyncio 1.5.0`).
  - `requires-python = ">=3.12"` matches system `python3` (`3.12.7`) and venvs (`3.13.x`), and `keyring>=25,<26` is correctly required and lazily imported in `security.py:146` and `manager.py:102`.
  - No lockfile exists (`uv.lock` / `requirements.lock`), harming wheel reproducibility.
- **Evidence:** Direct inspection of `backend/pyproject.toml`, grep for imports across `backend/app`, and `importlib.metadata` dump.
- **Expected vs observed:** Expected clean separation between required and optional extras, no dead extras, matching upper bounds, and a committed lockfile. Observed duplicated/unused extras and mismatched pins.
- **Impact:** Misleading install docs, unnecessary heavy install footprint if users try to keep minimal installs, and non-reproducible builds.
- **Recommended remediation:** Decide whether `ladybug` is required (remove `[graph]` duplicate) or optional (remove from `dependencies` and lazy-import `graph_store.py`). Remove duplicate `httpx` from `[dev]`. Remove unused `[mcp]` extra (or document it as future SDK). Update/re-verify `rich`, `pytest`, `pytest-asyncio` bounds and commit a lockfile.
- **Dependencies:** Coordinates with E-04.
- **Concrete acceptance criteria:** No duplicate entries between `dependencies` and extras; no unreferenced extras; `pip check` passes on a fresh install from the lockfile on Python 3.12 and 3.13.

---

### E-10 — Local provider discovery leaks timed-out subprocesses and lacks Codex timeout / executable lookup parity
- **ID:** E-10
- **Role:** Role E
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/providers/discovery.py:20-34,41-77,101,103,111-122`
- **Description:**
  1. `_run_version()` (`:20-34`) and `_run_help()` (`:111-122`) wrap `process.communicate()` in `asyncio.wait_for(..., timeout=15)`, but on `TimeoutError` return `None` **without killing or reaping** the child process.
  2. Codex SDK account check (`:64-77`) calls `sdk.AsyncCodex()` and `await codex.account()` with **no timeout at all** and swallows all exceptions into `UNKNOWN`.
  3. All probes execute sequentially (5×15s = up to 75s worst-case hang + untimed Codex call) rather than concurrently via `asyncio.gather`.
  4. Line `:101` uses `shutil.which("codex")` instead of `find_provider_executable("codex")`, missing `/opt/homebrew/bin/codex` or `~/.local/bin/codex` in stripped `PATH` environments (GUI apps/launchd/cron).
  5. Line `:103` hardcodes Codex `version=None`.
- **Evidence:** Direct read of `backend/app/providers/discovery.py:1-122`.
- **Expected vs observed:** Expected bounded, concurrent, leak-free discovery using consistent Homebrew/local-bin lookup for all CLIs. Observed sequential un-killed subprocess timeouts, untimed SDK call, and inconsistent Codex binary lookup.
- **Impact:** Slow or hung `agentos doctor` / `agentos setup`, orphaned provider subprocesses consuming RAM on 8 GB Macs, and missed Codex CLI in non-login shells.
- **Recommended remediation:** Terminate/kill + `await process.wait()` in `except TimeoutError:` blocks; wrap Codex SDK check in `asyncio.wait_for(..., timeout=15)`; run independent provider probes concurrently with `asyncio.gather`; reuse `find_provider_executable("codex")`; log probe errors via E-06.
- **Dependencies:** Coordinates with E-06.
- **Concrete acceptance criteria:** Unit tests verify timed-out mock subprocesses are killed/reaped, Codex SDK hangs time out within bound, and `/opt/homebrew/bin/codex` is discovered even with minimal `PATH`.

---

### E-11 — `OllamaInferenceProvider._get_client()` caches the 5s health-check timeout onto subsequent requests
- **ID:** E-11
- **Role:** Role E
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/inference/providers/ollama/adapter.py:49-53,57,108,110,120,122,144,159,161`
- **Description:** `_get_client(timeout=...)` initializes `self._client` once and ignores the `timeout` parameter on all later calls. If `health_check()` runs first (`timeout=5.0`, `:57`), subsequent calls to `unload_model()` (expects `15.0s`, `:108`), `discover_models()` (expects `10.0s`, `:120`), and `get_capabilities()` (expects `10.0s`, `:159`) silently inherit the `5.0s` timeout because they do not pass `timeout=...` to `client.get`/`client.post`. (Note: `generate()` at `:231` **does** pass `timeout=request.timeout_seconds` explicitly, so generation is unaffected.)
- **Evidence:** Direct read of `backend/app/inference/providers/ollama/adapter.py:49-231`.
- **Expected vs observed:** Expected each call's declared timeout to apply reliably. Observed sticky `5.0s` client timeout after `health_check()`.
- **Impact:** Spurious timeouts during `unload_model()` or `/api/show` discovery on slower/pressured 8 GB Macs right after a health check.
- **Recommended remediation:** Pass explicit `timeout=...` on every `client.get`/`client.post` call (or construct `_get_client()` with a default timeout and always supply per-request timeouts).
- **Dependencies:** None.
- **Concrete acceptance criteria:** Calling `health_check()` followed by `unload_model()` / `discover_models()` / `get_capabilities()` passes `timeout=15.0` / `10.0` respectively (verified via `httpx.MockTransport` or spy test).

---

### E-12 — Cross-project isolation leak when querying `Project.first()` across multiple repos
- **ID:** E-12
- **Role:** Role E
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:138-145,181-184` (`__init__`, `render_banner`)
  - `backend/app/cli.py:115-127` (`ensure_project`)
- **Description:** Even when `AGENTOS_DATABASE_URL` pins a single shared DB for multiple repositories:
  - `AgentOSTerminal.__init__()` (`shell.py:138-145`) falls back to `self.db.query(Project).first()` if no `Project` matches `self.project_root`, silently rehydrating another repository's workforce!
  - `render_banner()` (`shell.py:182`) unconditionally queries `Project.first()` instead of matching `self.project_root`, displaying the wrong project name and Git branch.
  - `cli.py:ensure_project()` (`:115-127`) unconditionally returns `Project.first()` without filtering by `Path.cwd()`.
- **Evidence:** Direct read of `shell.py:138-145,181-184` and `cli.py:115-127`.
- **Expected vs observed:** Expected strict lookup by normalized `root_path` so each repository sees only its own project, branch, tasks, and workforce. Observed fallback to whichever project row was inserted first.
- **Impact:** Cross-repo state/branch confusion and wrong-project task/worker rehydration whenever two repos share a single DB.
- **Recommended remediation:** Query `Project` strictly by `str(root_path.resolve())` in `AgentOSTerminal.__init__()`, `render_banner()`, and `ensure_project()`; remove all `.first()` fallbacks that ignore `root_path`.
- **Dependencies:** Essential before E-02 centralizes the DB path.
- **Concrete acceptance criteria:** With two projects (`repo-a`, `repo-b`) in one SQLite DB, launching `agentos --project repo-b` displays `repo-b`'s name, branch, and zero workers from `repo-a`.

---

### E-13 — Substantial documentation and launcher drift (`README.md`, `Makefile`, `docs/cli/`, `cli.py`)
- **ID:** E-13
- **Role:** Role E
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `README.md:10-13,21-22,27,31`
  - `Makefile:1,6`
  - `docs/cli/USER_GUIDE.md:14-18`
  - `backend/app/tui/shell.py:40-77,607` (`SLASH_COMMANDS`, `/apply`)
  - `backend/app/cli.py:201-232,1757-1766` (`_run_objective`, `logs`)
- **Description:** Because `README.md` was restored to `39acf93`, it is materially out of sync with the Phase 2–4 codebase, and several minor drifts exist in `Makefile` and `docs/cli/`:
  - `README.md:10` recommends `pip install './backend[dev,codex]'` (omits `inference`, omits `UF_HIDDEN` macOS caveat and wheel instructions).
  - `README.md:11-12` requires `cd backend` before `alembic upgrade head` (no mention of `AGENTOS_DATABASE_URL`).
  - `README.md:21-22` presents `agentos run "<obj>"` and `agentos run --interactive` as primary usage, yet `cli.py:204-215` hardcodes `ensure_mock_providers()` and `provider_types={"mock-a", "mock-b"}` rather than real coding agents!
  - `README.md:27` omits `providers list|inspect|configure`.
  - `README.md:25-33` omits Phase 2/3/4 commands entirely: bare `agentos` / `--project`, `setup`, `connect`, `disconnect`, `credentials status`, `models`, `inference`, `routing`, `queue`, `usage`, `tools`, `mcp`, `graph`, `memory`, `context`, `workspaces`, `integration`.
  - `README.md:31` lists `agentos logs --follow` (which is a stub — see E-06).
  - `Makefile:1` sets `PYTHON := .venv/bin/python` (root `.venv`) while `Makefile:6` runs `cd backend && .venv/bin/alembic upgrade head` (`backend/.venv`).
  - `shell.py:607` implements `/apply`, which is missing from both `SLASH_COMMANDS` (`shell.py:40-77`, hence `/help`) and `docs/cli/USER_GUIDE.md`; `/plan` and `/run` are in `SLASH_COMMANDS` but missing from `USER_GUIDE.md`.
- **Evidence:** Direct comparison of `README.md`, `Makefile`, `docs/cli/USER_GUIDE.md`, `cli.py`, and `shell.py` (including scripted diff of `SLASH_COMMANDS` vs `USER_GUIDE.md`).
- **Expected vs observed:** Expected docs, Makefile, `/help`, and CLI behavior to agree 1:1. Observed stale README, mismatched Makefile venv paths, mock-only `run` presented as real, and undocumented slash commands.
- **Impact:** First-time users hit broken setup, run mock providers thinking they are real, miss Phase 2–4 onboarding/workspace features, and cannot discover `/apply`.
- **Recommended remediation:** Update `README.md` with accurate macOS wheel install instructions, bare `agentos --project` launch, Phase 2–4 commands, `AGENTOS_DATABASE_URL`, and truthful note/fix for `agentos run` and `logs --follow`. Align `Makefile` venv path, add `/apply` to `SLASH_COMMANDS`, and sync `docs/cli/USER_GUIDE.md`.
- **Dependencies:** Coordinates with E-01, E-02, E-06.
- **Concrete acceptance criteria:** A new test asserts every slash command handled in `shell.py` appears in `SLASH_COMMANDS` and `docs/cli/USER_GUIDE.md`; `README.md` commands execute truthfully against the installed wheel.

---

### E-14 — Interactive TTY fragility and missing `is_terminal` guard in `agentos connect`
- **ID:** E-14
- **Role:** Role E
- **Severity:** MEDIUM
- **Confidence:** CONFIRMED *(aligned with Phase 4.5 #7)*
- **Affected paths/symbols/lines:**
  - `backend/app/tui/shell.py:883-913` (`run_loop`)
  - `backend/app/cli.py:130-137,2018-2020,2096` (`approve_workspace_write`, `connect_provider`, `setup_cmd`)
- **Description:** `AgentOSTerminal.run_loop()` uses bare `input()` with no `readline`/`prompt_toolkit` support (arrow keys print escape sequences like `^[[A`, no persistent history, no tab completion, no bracketed paste) and no `sys.stdin.isatty()` check. Separately, `connect_provider()` (`cli.py:2018-2020`) calls `typer.prompt(..., hide_input=True)` without checking `console.is_terminal` first (unlike `approve_workspace_write` and `setup_cmd`), risking hangs or echoed/failed getpass behavior on piped/non-TTY stdin.
- **Evidence:** Direct read of `shell.py:883-913` and `cli.py:2018-2020`; `PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md:137` confirms no human PTY run has been completed yet.
- **Expected vs observed:** Expected robust PTY line editing/history and clean failure on non-TTY secret prompts. Observed raw `input()` and unguarded `typer.prompt(hide_input=True)`.
- **Impact:** Poor UX in real macOS Terminal/iTerm2 sessions and fragile behavior when invoked via scripts or IDE terminals.
- **Recommended remediation:** Adopt `readline` (stdlib) or `prompt_toolkit` for `run_loop()` with history file in app-data dir; refuse `agentos connect` secret prompt cleanly with exit code 2 when `not sys.stdin.isatty()`; execute a real interactive PTY smoke test before release.
- **Dependencies:** None.
- **Concrete acceptance criteria:** Real PTY smoke test confirms arrow-key editing, Ctrl-C/Ctrl-D handling, multiline paste, and `/exit`; piped stdin to `agentos connect groq` exits cleanly without echoing or hanging.

---

### E-15 — Stray/untracked repository artifacts and `.gitignore` coverage gaps
- **ID:** E-15
- **Role:** Role E
- **Severity:** LOW
- **Confidence:** CONFIRMED
- **Affected paths/symbols/lines:**
  - `Desktop/agentos/backend/app/cli.py` (0-byte stray path)
  - `agentos.db`, `agentos.db-shm`, `agentos.db-wal` (repo root)
  - `backend/agentos.db.bak.20261219T172136Z*`, `backend/agentos.db.bak.20261220T130751Z`
  - `.venv-clean/`, `.venv-wheel/`, `backend/build/`
  - `.gitignore:1-19`
- **Description:** The working tree contains several leftover artifacts: a 0-byte `Desktop/agentos/backend/app/cli.py` (pre-existing from Dec 19, even accidentally included in `rescue/phase45-accidental-commit`), two separate venvs at root alongside `backend/.venv`, stale `backend/build/` output, and root `agentos.db*`. Additionally, `.gitignore` ignores `.agentos/graph/` and `backend/.agentos/` (`:14-15`), but does not ignore `.env.*` (only `.env`), `.agentos/memory/`, `.agentos/rules/`, `.agentos/context/`, or `backend/app/workforce/` is currently untracked (Phase 4 files still uncommitted).
- **Evidence:** `ls -la`, `find Desktop -ls`, `git status --short`, `.gitignore:1-19`.
- **Expected vs observed:** Expected a clean repository layout with one documented venv location and complete `.gitignore` patterns. Observed multiple venvs, stray `Desktop/` hierarchy, and split DB files.
- **Impact:** Developer confusion, accidental commits (already happened in `e157fd0`), and cluttered workspace.
- **Recommended remediation:** After confirming nothing is needed from `Desktop/agentos/backend/app/cli.py` and the rescue branch, remove stray `Desktop/`, root `agentos.db*`, `.venv-clean/`, `.venv-wheel/`, and `backend/build/`; tighten `.gitignore` (`.env.*` with `!.env.example`, `agentos_tmp_*`). Note: keep `rescue/phase45-accidental-commit` until external review sign-off.
- **Dependencies:** Coordinates with E-02 and E-07.
- **Concrete acceptance criteria:** `git status` shows only intentional tracked source/doc files; no duplicate venvs or stray `Desktop/` directory exist in the workspace.

---

## Summary Priority Order for Remediation
1. **E-02 + E-12** (absolute app-data DB path, Alembic-only schema management, strict `root_path` project lookup)
2. **E-01 + E-04 + E-09** (reproducible wheel install outside iCloud, remove `-e` hints, lockfile, clean `pyproject.toml`)
3. **E-05** (bundle migrations into wheel + `agentos db backup|restore|upgrade`)
4. **E-07 + E-08** (clean target-repo `.agentos/` and bytecode exclusion in worktree checkpoints)
5. **E-03** (fix `vm_stat` page-size & reclaimable memory probe, deduplicate helper)
6. **E-06 + E-10 + E-11** (structured redacted logs + real `logs --follow`, leak-free discovery timeouts, Ollama client timeout fix)
7. **E-13 + E-14 + E-15** (sync README/Makefile/docs, TTY editing + `isatty` guard, repo hygiene)
