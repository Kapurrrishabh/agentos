# AgentOS — Phase 7, Stage 0.1R3 Acceptance Report: Path Traversal & Symlink Authorization Closure (R13)

**Increment:** Stage 0.1R3 — Closure of Reproduced Symlink-Reentry Path-Traversal Bypass (`R13`) + R12 Source Evidence  
**Status:** **Implemented and verified — awaiting independent external review (NOT self-certified as accepted)**  
**Runtime Integration:** **None performed.** All security primitives remain unintegrated into runtime consumers. Stage 0.2 has **not** started.

---

## 1. R13 Finding & Root Cause

In Stage 0.1R2, `_has_symlink_component_from_root()` in `backend/app/security/file_policy.py` returned `(False, None)` whenever a `..` component moved above `canonical_root` (or when an absolute path did not match the `canonical_root`/`raw_root` prefix). The caller then applied `os.path.normpath()`, collapsing paths that left and re-entered `canonical_root` through a symlink alias — bypassing symlink detection on `STAGE`, `LIST`, and `filter_list_entries()`.

---

## 2. Exact Vulnerable Reproduction

Filesystem layout (real `tmp_path` directories and real symlink):

```text
repo/
├── real/
│   └── nested/
│       └── ok.py
└── alias -> real/
```

Supplied targets under project root `repo`:
- `../repo/alias/nested/ok.py` (`STAGE` and `filter_list_entries()`)
- `../repo/alias/nested` (`LIST`)
- `<canonical_root>/../repo/alias/nested/ok.py` (absolute reentry `STAGE`)

---

## 3. Before / After Behavior

| Path / Operation | Before (Stage 0.1R2) | After (Stage 0.1R3) |
|---|---|---|
| `evaluate(repo, "../repo/alias/nested/ok.py", STAGE, cfg)` | Returned `ALLOWED_STAGE` (bypass via `normpath()`) | Returns `allowed=False`, `reason_code="PATH_TRAVERSAL_DENIED"` |
| `evaluate(repo, "../repo/alias/nested", LIST, cfg)` | Returned `ALLOWED_LIST` (bypass via `normpath()`) | Returns `allowed=False`, `reason_code="PATH_TRAVERSAL_DENIED"` |
| `filter_list_entries(repo, ["../repo/alias/nested/ok.py"], cfg)` | Returned allowed entry decision | Returns `[]` (skipped before normalization) |
| `evaluate(repo, "<root>/../repo/alias/nested/ok.py", STAGE, cfg)` | Bypassed via `normpath()` | Returns `allowed=False`, `reason_code="PATH_TRAVERSAL_DENIED"` |
| `evaluate(repo, "src/../src/main.py", <any op>, cfg)` | Allowed after `normpath()` | Returns `allowed=False`, `reason_code="PATH_TRAVERSAL_DENIED"` |
| `evaluate(repo, r"..\repo\src\main.py", READ, cfg)` | Not caught on POSIX separator split | Returns `allowed=False`, `reason_code="PATH_TRAVERSAL_DENIED"` |
| `evaluate(repo, "docs/file..txt", READ/STAGE, cfg)` | Allowed | Remains allowed (`file..txt` is not a `..` segment) |
| `_has_symlink_component_from_root(canonical, repo, Path("../repo/alias/nested/ok.py"))` | Returned `(False, None)` | Returns `(_PathWalkStatus.TRAVERSAL, <offending>)` (never `CLEAR`) |
| Unexpected `os.lstat()` `OSError` (e.g., `PermissionError`) | Returned `(True, current)` (misreported as symlink) | Returns `(_PathWalkStatus.UNINSPECTABLE, <offending>)` → caller returns `PATH_INSPECTION_FAILED` |

---

## 4. Exact Helper Algorithms & Status Handling

### `_contains_parent_traversal_component(raw_path: str) -> bool`
- Splits the **original, unnormalized** `raw_path` using `re.compile(r"[/\\]")` (treats both `/` and `\` as separators; never calls `os.path.normpath()` or `Path.resolve()`).
- Returns `any(part == ".." for part in _PATH_SEP_SPLIT_RE.split(raw_path))`.
- Filenames containing two embedded dots (e.g., `file..txt`) return `False`.
- Called in `SafeFilePolicy.evaluate()` **after** basic operation/policy/root/target validation and `canonical_root` resolution (preserving `canonical_root`) and strictly **before** constructing `joined`/`lexical_path`, symlink checks, `normpath`, `resolve`, or target-type checks — returning `PATH_TRAVERSAL_DENIED` consistently across `READ`, `SEARCH`, `LIST`, `WRITE`, and `STAGE`.
- Called in `SafeFilePolicy.filter_list_entries()` immediately after `_validate_raw_path(entry)` — skipping any entry containing `..` before normalization or resolution.

### `_PathWalkStatus` & `_has_symlink_component_from_root()`
Private `StrEnum` with four explicit states: `CLEAR`, `SYMLINK`, `TRAVERSAL`, `UNINSPECTABLE`.
- Absolute targets not lexically under `canonical_root` or `raw_root` return `TRAVERSAL` (never `CLEAR`).
- Walking from `canonical_root`:
  - `part == ".."`: if `current == canonical_root` or `current.parent` escapes `canonical_root`, returns `TRAVERSAL`; else steps `current = current.parent`.
  - Normal segment: steps `current = current / part`; if an ancestor was already missing, sets `missing=True` and continues checking remaining segments for `..`; otherwise calls `os.lstat(current)`:
    - `FileNotFoundError` / `NotADirectoryError` → `missing = True` (continue loop).
    - Any other `OSError` → returns `UNINSPECTABLE`.
    - `stat.S_ISLNK(st.st_mode)` → returns `SYMLINK`.
- Returns `CLEAR` only after completing the entire walk symlink-free, inspectable, and root-contained.
- Caller handling:
  - `evaluate()` (`STAGE` / `LIST`): `SYMLINK` → `SYMLINK_STAGE_DENIED` / `SYMLINK_LIST_DENIED`; `TRAVERSAL` → `PATH_TRAVERSAL_DENIED`; `UNINSPECTABLE` → `PATH_INSPECTION_FAILED`; `CLEAR` → continues validation.
  - `filter_list_entries()`: skips any entry where `walk_status != _PathWalkStatus.CLEAR`.

---

## 5. All 15 Required R13 Tests & Results (15 / 15 PASSED)

Added in [backend/app/tests/test_stage0_security_primitives.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_stage0_security_primitives.py) (all filesystem tests use real `tmp_path` directories and real symlinks; only test #13 monkeypatches `os.lstat` to simulate `PermissionError`):

1. `test_r13_stage_path_leaves_and_reenters_root_denied` — **PASS** (`PATH_TRAVERSAL_DENIED`; Stage 0.1R3T updated to use `_make_reentry_repo()` with real symlink `alias -> real`, asserted `(repo / "alias").is_symlink()`, target `../repo/alias/nested/ok.py`, and `canonical_root == str(repo.resolve())`)
2. `test_r13_list_path_leaves_and_reenters_root_denied` — **PASS** (`PATH_TRAVERSAL_DENIED`; Stage 0.1R3T updated to use `_make_reentry_repo()` with real symlink `alias -> real`, asserted `(repo / "alias").is_symlink()`, and target `../repo/alias/nested`)
3. `test_r13_read_path_parent_traversal_denied` — **PASS** (`PATH_TRAVERSAL_DENIED`)
4. `test_r13_write_path_parent_traversal_denied` — **PASS** (`PATH_TRAVERSAL_DENIED`)
5. `test_r13_search_path_parent_traversal_denied` — **PASS** (`PATH_TRAVERSAL_DENIED`)
6. `test_r13_in_root_parent_traversal_denied` — **PASS** (`PATH_TRAVERSAL_DENIED` across all 5 ops)
7. `test_r13_windows_separator_traversal_denied` — **PASS** (`PATH_TRAVERSAL_DENIED`)
8. `test_r13_symlink_reentry_stage_bypass_denied` — **PASS** (`PATH_TRAVERSAL_DENIED`)
9. `test_r13_symlink_reentry_list_bypass_denied` — **PASS** (`PATH_TRAVERSAL_DENIED`)
10. `test_r13_symlink_reentry_filter_list_bypass_denied` — **PASS** (`[]`)
11. `test_r13_symlink_reentry_absolute_path_bypass_denied` — **PASS** (`PATH_TRAVERSAL_DENIED`)
12. `test_r13_component_walker_reports_traversal` — **PASS** (`_PathWalkStatus.TRAVERSAL`, never `CLEAR`)
13. `test_r13_component_walker_reports_uninspectable` — **PASS** (`_PathWalkStatus.UNINSPECTABLE` → `PATH_INSPECTION_FAILED`)
14. `test_r13_normal_direct_paths_remain_authorized` — **PASS**
15. `test_r13_filename_containing_two_dots_is_not_traversal` — **PASS**

Two pre-existing tests with `..` inputs were updated to assert the stricter early `PATH_TRAVERSAL_DENIED` code (`test_traversal_and_absolute_outside_root_denied` keeps `OUTSIDE_ROOT` for absolute external paths; `test_r7_symlinked_parent_stage_denied` keeps `SYMLINK_STAGE_DENIED` for direct `src/pkg_link/util.py`).

---

## 6. R12 Source Evidence & Verification (`backend/app/credentials/security.py`)

`backend/app/credentials/security.py` was **not modified** in Stage 0.1R3 because direct inspection confirmed `assert_no_secret_in_payload()` already satisfies all 5 R12 requirements:
1. Ignores non-string values (`if not isinstance(secret, str): continue`).
2. Ignores empty and whitespace-only strings (`clean = secret.strip(); if clean and ...`).
3. Detects every non-empty supplied string, including short strings (no length cutoff).
4. Never includes the secret in `CredentialValidationError` message.
5. Catches `Exception` from `repr(payload)` and raises generic `CredentialValidationError ... from None`.

All 5 R12 tests in `backend/app/tests/test_phase2_onboarding_credentials.py` **PASSED** without modification:
- `test_assert_no_secret_in_payload_detects_short_secret`
- `test_assert_no_secret_in_payload_ignores_empty_secret`
- `test_assert_no_secret_in_payload_ignores_whitespace_only_secret`
- `test_assert_no_secret_in_payload_does_not_leak_secret_in_error`
- `test_assert_no_secret_in_payload_fails_closed_when_repr_raises`

### Complete Current Source — `backend/app/credentials/security.py`

```python
"""Security guards, OS Keychain verification, and secret redaction for AgentOS."""

from __future__ import annotations

import platform
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict

from app.security.redaction import SecretRedactor

# Explicitly allowlisted secure OS keyring backend module+class prefixes.
_SECURE_BACKEND_PREFIXES: tuple[str, ...] = (
    "keyring.backends.macOS.Keyring",
    "keyring.backends.SecretService.Keyring",
    "keyring.backends.kwallet.DBusKeyring",
    "keyring.backends.Windows.WinVaultKeyring",
)

# Explicitly rejected insecure / non-persistent keyring backend markers.
_INSECURE_MARKERS: tuple[str, ...] = (
    "fail",
    "null",
    "plaintext",
    "unencrypted",
    "keyrings.alt",
)

__all__ = [
    "CredentialValidationError",
    "KeychainBackendStatus",
    "SecretRedactor",
    "SecureBackendError",
    "assert_no_secret_in_payload",
    "verify_secure_keyring_backend",
]


class SecureBackendError(RuntimeError):
    """Raised when no verified secure OS credential store is available."""


class CredentialValidationError(ValueError):
    """Raised when a credential fails format validation or authorization checks."""


class KeychainBackendStatus(BaseModel):
    """Non-secret inspection result for the active OS keyring backend."""

    model_config = ConfigDict(extra="forbid")

    platform: str
    backend_name: str
    backend_module: str
    is_secure: bool
    available: bool
    reason: str


def assert_no_secret_in_payload(payload: object, secrets: Iterable[str]) -> None:
    """Raise CredentialValidationError if any non-empty supplied secret appears in payload.

    Follows the same short-secret contract as ``SecretRedactor.register()``:
    ignores only non-strings, empty strings, and whitespace-only values. Fails
    closed if ``repr(payload)`` raises without exposing the payload or exception.
    """
    try:
        serialized = repr(payload)
    except Exception:
        raise CredentialValidationError(
            "Unable to serialize payload for secret-leakage verification; operation aborted."
        ) from None
    for secret in secrets:
        if not isinstance(secret, str):
            continue
        clean = secret.strip()
        if clean and clean in serialized:
            raise CredentialValidationError(
                "Secret leakage detected in non-secret payload; operation aborted."
            )


def _backend_fqn(backend: object) -> str:
    cls = backend.__class__
    return f"{cls.__module__}.{cls.__qualname__}"


def _unwrap_chainer_backend(backend: object) -> object | None:
    backends = getattr(backend, "backends", None)
    if not isinstance(backends, list | tuple):
        return None
    for candidate in backends:
        fqn = _backend_fqn(candidate)
        if any(fqn.startswith(prefix) for prefix in _SECURE_BACKEND_PREFIXES):
            return candidate
    return None


def verify_secure_keyring_backend(
    backend: object | None = None,
    *,
    allow_test_backend: bool = False,
) -> KeychainBackendStatus:
    """Verify the active keyring backend is an approved secure OS store.

    Refuses Fail, Null, Plaintext, and unknown backends. Never silently falls back
    to plaintext storage.
    """
    os_name = platform.system()
    try:
        if backend is None:
            import keyring

            resolved = keyring.get_keyring()
        else:
            resolved = backend
    except Exception as exc:
        return KeychainBackendStatus(
            platform=os_name,
            backend_name="unavailable",
            backend_module="unavailable",
            is_secure=False,
            available=False,
            reason=f"Keyring unavailable: {type(exc).__name__}",
        )

    fqn = _backend_fqn(resolved)
    cls_name = resolved.__class__.__qualname__
    cls_mod = resolved.__class__.__module__
    lower_fqn = fqn.lower()

    if allow_test_backend and cls_name == "InMemoryTestKeyring":
        return KeychainBackendStatus(
            platform=os_name,
            backend_name=cls_name,
            backend_module=cls_mod,
            is_secure=True,
            available=True,
            reason="Explicitly injected in-memory test keyring backend.",
        )

    # Unwrap keyring's ChainerBackend only when it resolves to an allowlisted OS store.
    if cls_name == "ChainerBackend":
        inner = _unwrap_chainer_backend(resolved)
        if inner is not None:
            inner_fqn = _backend_fqn(inner)
            return KeychainBackendStatus(
                platform=os_name,
                backend_name=inner.__class__.__qualname__,
                backend_module=inner.__class__.__module__,
                is_secure=True,
                available=True,
                reason=f"Verified secure backend via ChainerBackend: {inner_fqn}",
            )
        return KeychainBackendStatus(
            platform=os_name,
            backend_name=cls_name,
            backend_module=cls_mod,
            is_secure=False,
            available=False,
            reason=(
                "ChainerBackend contains no verified secure OS keyring backend; "
                "plaintext fallback is forbidden."
            ),
        )

    if any(marker in lower_fqn for marker in _INSECURE_MARKERS):
        return KeychainBackendStatus(
            platform=os_name,
            backend_name=cls_name,
            backend_module=cls_mod,
            is_secure=False,
            available=False,
            reason=(
                f"Rejected insecure keyring backend '{fqn}'; "
                "AgentOS never falls back to plaintext credential storage."
            ),
        )

    if any(fqn.startswith(prefix) for prefix in _SECURE_BACKEND_PREFIXES):
        return KeychainBackendStatus(
            platform=os_name,
            backend_name=cls_name,
            backend_module=cls_mod,
            is_secure=True,
            available=True,
            reason=f"Verified native secure OS credential backend: {fqn}",
        )

    return KeychainBackendStatus(
        platform=os_name,
        backend_name=cls_name,
        backend_module=cls_mod,
        is_secure=False,
        available=False,
        reason=(
            f"Unrecognized keyring backend '{fqn}'; refusing to store credentials "
            "without verified OS-level encryption."
        ),
    )
```

---

## 7. Mandatory Verification Command Results (Run From `backend/`)

| Command | Exit Code | Result |
|---|---:|---|
| `.venv/bin/pytest -q -ra app/tests/test_stage0_security_primitives.py` | `0` | **`131 passed in 1.01s`** (0 failed, 0 skipped; Stage 0.1R3T test-only update verified) |
| `.venv/bin/pytest -ra app/tests/test_phase2_onboarding_credentials.py app/tests/test_phase3_tool_fabric.py` | `0` | **`18 passed in 1.00s`** (`16` Phase 2 credential incl. 5 R12 + `2` Phase 3 tool fabric) |
| `.venv/bin/ruff check app/security/ app/credentials/security.py app/tests/` | `0` | **`All checks passed!`** |
| `.venv/bin/pytest -ra` *(normal env, no `AGENTOS_DATABASE_URL` override)* | `0` | **`258 passed, 2 skipped in 20.99s`** (0 failed; same 2 pre-existing opt-in live-provider skips: `test_milestone4_real_provider.py`, `test_milestone6_inference.py`) |

---

## 8. Changed Files (Stage 0.1R3 & Stage 0.1R3T)

- Modified in Stage 0.1R3 (untouched in Stage 0.1R3T): [backend/app/security/file_policy.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/security/file_policy.py)
- Modified in Stage 0.1R3 & Stage 0.1R3T (test-only correction to two R13 symlink-reentry tests): [backend/app/tests/test_stage0_security_primitives.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/tests/test_stage0_security_primitives.py)
- Updated in Stage 0.1R3T: [STAGE_0_1R3_PATH_TRAVERSAL_ACCEPTANCE.md](file:///Users/rishabhkapur/Desktop/agentos/STAGE_0_1R3_PATH_TRAVERSAL_ACCEPTANCE.md)
- Verified unchanged (included above as R12 review evidence): [backend/app/credentials/security.py](file:///Users/rishabhkapur/Desktop/agentos/backend/app/credentials/security.py)

---

## 9. Git & Live Database Safeguard Evidence

- **Branch:** `main` (unchanged)
- **`HEAD`:** `39acf93f35f25e9ccad4f5f6379704a0fe559c34` (unchanged)
- **Rescue branch:** `rescue/phase45-accidental-commit` → `e157fd06c1a41d65db34badbbb3c516ebbe4164d` (unchanged)
- **`backend/agentos.db` (read-only `mode=ro`):**
  - Baseline: `tables=31`, `alembic_version=a7b5c2d4e608`, `integrity_check=ok`, `sha256=459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458`
  - Post-test: `tables=31`, `alembic_version=a7b5c2d4e608`, `integrity_check=ok`, `sha256=459a1cf74631329495747b69a69c092259fca5c7f4b11aa88106018ba55c4458` (**exact match**)
- **No commits, pushes, merges, resets, rebases, stashes, cleans, dependency installs, or Alembic edits performed.**
- **Complete `git status --short` (before creating this report):**
  - Modified: `.agentos/implementation_state.json`, `backend/app/cli.py`, `backend/app/credentials/security.py`, `backend/app/tests/test_milestone10_tui.py`, `backend/app/tests/test_phase2_onboarding_credentials.py`, `backend/app/tui/shell.py`, `docs/implementation/roadmap.md`
  - Untracked: `AGENTOS_NATIVE_WORKSPACE_ACCEPTANCE.md`, `AI_ML_AGENT_ARCHITECTURE_AUDIT.md`, `Desktop/`, `PHASE_4_5_PRODUCT_WORKFLOW_ACCEPTANCE.md`, `PLATFORM_PACKAGING_AUDIT.md`, `PRODUCTION_ARCHITECTURE.md`, `PRODUCTION_GAP_REGISTER.md`, `PRODUCTION_IMPLEMENTATION_ROADMAP.md`, `PRODUCTION_READINESS_AUDIT.md`, `PRODUCTION_RELEASE_GATES.md`, `PRODUCT_TERMINAL_UX_AUDIT.md`, `QA_RELIABILITY_AUDIT.md`, `SECURITY_PRIVACY_AUDIT.md`, `STAGE_0_1R2_SECURITY_BOUNDARY_ACCEPTANCE.md`, `STAGE_0_1R_REMEDIATION_ACCEPTANCE.md`, `STAGE_0_1_SECURITY_PRIMITIVES_ACCEPTANCE.md`, `backend/app/security/`, `backend/app/tests/test_phase4_native_workspace_cli.py`, `backend/app/tests/test_phase4_workflows_orchestrator.py`, `backend/app/tests/test_phase4_workforce_parallel.py`, `backend/app/tests/test_stage0_security_primitives.py`, `backend/app/workforce/`, `docs/cli/`, `docs/workforce/` *(plus this new `STAGE_0_1R3_PATH_TRAVERSAL_ACCEPTANCE.md`)*

---

## 10. Remaining Limitations & Confirmation

- **OS-level TOCTOU:** `lstat()` checks in `SafeFilePolicy` cannot eliminate race conditions if a concurrent hostile process swaps filesystem entries between authorization and subsequent consumer access.
- **Deleted-file staging:** Still intentionally unsupported (`STAGE_TARGET_MISSING`); requires a separate Git-index-verified operation in a future staging service.
- **Non-sandbox reminder:** Security primitives do not provide OS-level sandboxing.
- **Zero runtime consumer integration:** Confirmed — no runtime consumers (`VerificationRunner`, ACP adapters, MCP server, `ContextManager`, `MemoryCoordinator`, `FileOwnership`, `WorkspaceService`, logging, DB models, Alembic, CLI, packaging) were modified or integrated.
