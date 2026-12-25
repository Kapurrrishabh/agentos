"""Unit and regression tests for Phase 7 Stage 0.1 & Stage 0.1R security primitives.

All fixtures use temporary directories and synthetic dummy secrets only.
No real API keys, live providers, network access, or subprocess launches are used.
"""

from __future__ import annotations

import inspect
import os
import stat
from dataclasses import dataclass
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from app.credentials.security import SecretRedactor as ReexportedSecretRedactor
from app.security import (
    BASE_ALLOWED_KEYS,
    PROTECTED_EXECUTION_KEYS,
    REDACTED_MARKER,
    DisallowedEnvVariableError,
    EnvProfile,
    FileOperation,
    FilePolicyConfig,
    InvalidEnvValueError,
    InvalidGlobPatternError,
    ProtectedEnvVariableError,
    RedactionKeyCollisionError,
    SafeFilePolicy,
    SecretRedactor,
    SubprocessEnvSanitizer,
    UnknownEnvProfileError,
    detect_filesystem_case_sensitivity,
    match_segment_glob,
    validate_glob_pattern,
)
from app.security import env_policy as env_policy_module
from app.security import file_policy as file_policy_module


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "docs").mkdir(parents=True)
    (repo / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (repo / "src" / "pkg" / "util.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    return repo


# ---------------------------------------------------------------------------
# SafeFilePolicy tests (Stage 0.1 baseline + Stage 0.1R R1–R4 regressions)
# ---------------------------------------------------------------------------


class TestSafeFilePolicy:
    def test_normal_file_read_search_list_allowed_and_write_denied_without_scope(
        self, tmp_path: Path
    ) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig()

        for op in (FileOperation.READ, FileOperation.SEARCH):
            decision = policy.evaluate(repo, "src/main.py", op, cfg)
            assert decision.allowed is True, (op, decision)
            assert decision.relative_path == "src/main.py"

        # LIST is permitted on real directories, denied on regular files (R8).
        dir_list = policy.evaluate(repo, "src", FileOperation.LIST, cfg)
        assert dir_list.allowed is True
        assert dir_list.relative_path == "src"
        file_list = policy.evaluate(repo, "src/main.py", FileOperation.LIST, cfg)
        assert file_list.allowed is False
        assert file_list.reason_code == "LIST_TARGET_NOT_DIRECTORY"

        for op in (FileOperation.WRITE, FileOperation.STAGE):
            decision = policy.evaluate(repo, "src/main.py", op, cfg)
            assert decision.allowed is False
            assert decision.reason_code == "NO_WRITE_SCOPE"

    def test_write_and_stage_scope_enforcement(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("src/*.py",))

        assert policy.evaluate(repo, "src/main.py", FileOperation.WRITE, cfg).allowed is True
        assert policy.evaluate(repo, "src/main.py", FileOperation.STAGE, cfg).allowed is True

        # '*' must not cross '/'.
        nested = policy.evaluate(repo, "src/pkg/util.py", FileOperation.WRITE, cfg)
        assert nested.allowed is False
        assert nested.reason_code == "OUTSIDE_WRITE_SCOPE"

        guide = policy.evaluate(repo, "docs/guide.md", FileOperation.STAGE, cfg)
        assert guide.allowed is False
        assert guide.reason_code == "OUTSIDE_WRITE_SCOPE"

        # '**' matches nested path segments.
        nested_cfg = FilePolicyConfig(allowed_write_patterns=("src/**/*.py",))
        assert policy.evaluate(repo, "src/pkg/util.py", FileOperation.WRITE, nested_cfg).allowed
        assert policy.evaluate(repo, "src/main.py", FileOperation.STAGE, nested_cfg).allowed

    def test_traversal_and_absolute_outside_root_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        outside = tmp_path / "outside.txt"
        outside.write_text("external\n", encoding="utf-8")

        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("**",))

        for bad in ("../outside.txt", "src/../../outside.txt"):
            decision = policy.evaluate(repo, bad, FileOperation.READ, cfg)
            assert decision.allowed is False
            assert decision.reason_code == "PATH_TRAVERSAL_DENIED"

        abs_outside = policy.evaluate(repo, str(outside), FileOperation.READ, cfg)
        assert abs_outside.allowed is False
        assert abs_outside.reason_code == "OUTSIDE_ROOT"

    def test_symlink_escape_denied_and_inside_symlink_evaluated_by_target(
        self, tmp_path: Path
    ) -> None:
        repo = _make_repo(tmp_path)
        outside = tmp_path / "secret_outside.txt"
        outside.write_text("nope\n", encoding="utf-8")

        (repo / "src" / "escape.txt").symlink_to(outside)
        (repo / "ext_dir").symlink_to(tmp_path)
        (repo / "src" / "alias.py").symlink_to(repo / "src" / "pkg" / "util.py")

        (repo / ".env").write_text("DUMMY=1\n", encoding="utf-8")
        (repo / "src" / "not_env.txt").symlink_to(repo / ".env")

        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("src/**",))

        esc = policy.evaluate(repo, "src/escape.txt", FileOperation.READ, cfg)
        assert esc.allowed is False
        assert esc.reason_code == "SYMLINK_ESCAPE"

        desc = policy.evaluate(repo, "ext_dir/outside.txt", FileOperation.READ, cfg)
        assert desc.allowed is False
        assert desc.reason_code == "SYMLINK_ESCAPE"

        ok = policy.evaluate(repo, "src/alias.py", FileOperation.READ, cfg)
        assert ok.allowed is True
        assert ok.relative_path == "src/pkg/util.py"

        sneaky = policy.evaluate(repo, "src/not_env.txt", FileOperation.READ, cfg)
        assert sneaky.allowed is False
        assert sneaky.reason_code == "SENSITIVE_FILE_DENIED"

    @pytest.mark.parametrize(
        "rel_path",
        [
            ".env",
            ".env.local",
            "config/.env.production",
            "certs/server.pem",
            "keys/private.key",
            "ssh/id_rsa",
            "ssh/id_ed25519",
            "credentials.json",
            "data/local.db",
            "data/app.sqlite3",
            "data/local.db-wal",
            ".git/config",
        ],
    )
    def test_sensitive_files_denied_across_all_operations(
        self, tmp_path: Path, rel_path: str
    ) -> None:
        repo = _make_repo(tmp_path)
        target = repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("dummy\n", encoding="utf-8")

        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("**",))
        for op in FileOperation:
            decision = policy.evaluate(repo, rel_path, op, cfg)
            assert decision.allowed is False, (rel_path, op, decision)
            if op == FileOperation.LIST:
                # Regular file cannot be listed (R8).
                assert decision.reason_code == "LIST_TARGET_NOT_DIRECTORY"
            else:
                assert decision.reason_code == "SENSITIVE_FILE_DENIED"

        # Real sensitive directories (.git) are denied for LIST with SENSITIVE_FILE_DENIED.
        git_dir = repo / ".git"
        git_dir.mkdir(exist_ok=True)
        d_git = policy.evaluate(repo, ".git", FileOperation.LIST, cfg)
        assert d_git.allowed is False
        assert d_git.reason_code == "SENSITIVE_FILE_DENIED"

    @pytest.mark.parametrize(
        "rel_path",
        [
            "__pycache__/main.cpython-313.pyc",
            "src/__pycache__/util.pyc",
            "src/cached.pyc",
            ".pytest_cache/v/cache/nodeids",
            ".ruff_cache/content",
            ".mypy_cache/3.13/mod.json",
            ".agentos/memory/rules.md",
            ".agentos/implementation_state.json",
        ],
    )
    def test_runtime_artifacts_distinguish_operations(self, tmp_path: Path, rel_path: str) -> None:
        repo = _make_repo(tmp_path)
        target = repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("artifact\n", encoding="utf-8")

        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("**",))

        assert policy.evaluate(repo, rel_path, FileOperation.STAGE, cfg).reason_code == (
            "FORBIDDEN_STAGE_ARTIFACT"
        )
        assert policy.evaluate(repo, rel_path, FileOperation.WRITE, cfg).reason_code == (
            "FORBIDDEN_WRITE_ARTIFACT"
        )
        search_d = policy.evaluate(repo, rel_path, FileOperation.SEARCH, cfg)
        assert search_d.allowed is False
        assert search_d.reason_code == "EXCLUDED_ARTIFACT"

        # Regular artifact files are denied for LIST with LIST_TARGET_NOT_DIRECTORY (R8).
        list_file_d = policy.evaluate(repo, rel_path, FileOperation.LIST, cfg)
        assert list_file_d.allowed is False
        assert list_file_d.reason_code == "LIST_TARGET_NOT_DIRECTORY"

        # Real artifact directories (__pycache__, .agentos) are excluded from LIST.
        parent_rel = Path(rel_path).parts[0]
        if parent_rel in {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".agentos"}:
            dir_d = policy.evaluate(repo, parent_rel, FileOperation.LIST, cfg)
            assert dir_d.allowed is False
            assert dir_d.reason_code == "EXCLUDED_ARTIFACT"

        read_d = policy.evaluate(repo, rel_path, FileOperation.READ, cfg)
        assert read_d.allowed is True
        assert read_d.reason_code == "ALLOWED_READ"

    # ---- R1: Root LIST authorization & child entry filtering ----

    def test_r1_root_list_unrestricted_vs_restricted_vs_explicit(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()

        # Unrestricted read scope allows root LIST (and never READ).
        open_cfg = FilePolicyConfig()
        assert policy.evaluate(repo, ".", FileOperation.LIST, open_cfg).allowed is True
        assert policy.evaluate(repo, ".", FileOperation.READ, open_cfg).allowed is False

        # Restricted read scope denies root LIST by default.
        restricted_cfg = FilePolicyConfig(allowed_read_patterns=("src/**",))
        denied = policy.evaluate(repo, ".", FileOperation.LIST, restricted_cfg)
        assert denied.allowed is False
        assert denied.reason_code == "ROOT_LIST_DENIED"

        # Explicitly authorized root LIST succeeds under restricted scope.
        explicit_cfg = FilePolicyConfig(
            allowed_read_patterns=("src/**",),
            allow_root_list=True,
        )
        allowed = policy.evaluate(repo, ".", FileOperation.LIST, explicit_cfg)
        assert allowed.allowed is True
        assert allowed.reason_code == "ALLOWED_ROOT_LIST"

        # Root LIST never grants READ on out-of-scope child files.
        assert policy.evaluate(repo, "docs/guide.md", FileOperation.READ, explicit_cfg).allowed is (
            False
        )

    def test_r1_filter_list_entries_and_nested_directory_listing(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        (repo / ".env").write_text("DUMMY=1\n", encoding="utf-8")
        (repo / "cert.pem").write_text("DUMMY\n", encoding="utf-8")
        (repo / "src" / "id_rsa").write_text("DUMMY\n", encoding="utf-8")
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_read_patterns=("src/**",), allow_root_list=True)

        candidates = [
            ".env",
            "cert.pem",
            "docs/guide.md",
            "src/id_rsa",
            "src/main.py",
            "src/pkg",
            "src/pkg/util.py",
            "__pycache__/main.cpython-313.pyc",
        ]
        filtered = policy.filter_list_entries(repo, candidates, cfg)
        rel_names = [d.relative_path for d in filtered]
        assert rel_names == ["src/main.py", "src/pkg", "src/pkg/util.py"]

        # Nested directory listing respects read scope.
        assert policy.evaluate(repo, "src/pkg", FileOperation.LIST, cfg).allowed is True
        assert policy.evaluate(repo, "docs", FileOperation.LIST, cfg).allowed is False

    # ---- R2: Glob pattern validation ----

    @pytest.mark.parametrize(
        "bad_pattern",
        [
            "/**",
            "/src/**",
            "../**",
            "src/../secret.txt",
            "\\src\\**",
            "~/secrets/**",
            "C:\\repo\\src\\**",
            "src/a\x00.py",
            "",
            "   ",
        ],
    )
    def test_r2_invalid_glob_patterns_rejected_and_fail_closed(self, bad_pattern: str) -> None:
        with pytest.raises(InvalidGlobPatternError):
            validate_glob_pattern(bad_pattern)

        # Public helper fails closed (never strips leading '/' into broad relative pattern).
        assert match_segment_glob("src/main.py", bad_pattern) is False

        # Policy config rejects invalid patterns across all four pattern fields.
        with pytest.raises(ValidationError):
            FilePolicyConfig(allowed_write_patterns=(bad_pattern,))
        with pytest.raises(ValidationError):
            FilePolicyConfig(allowed_read_patterns=(bad_pattern,))
        with pytest.raises(ValidationError):
            FilePolicyConfig(extra_sensitive_patterns=(bad_pattern,))
        with pytest.raises(ValidationError):
            FilePolicyConfig(extra_artifact_patterns=(bad_pattern,))

    def test_r2_valid_segment_globs_continue_to_work(self) -> None:
        assert match_segment_glob("a/b.py", "a/*.py", case_sensitive=True) is True
        assert match_segment_glob("a/sub/b.py", "a/*.py", case_sensitive=True) is False
        assert match_segment_glob("a/sub/b.py", "a/**/*.py", case_sensitive=True) is True
        assert match_segment_glob("a/b.py", "a/**/*.py", case_sensitive=True) is True
        assert match_segment_glob("docs/sub/file.md", "docs/", case_sensitive=True) is True
        assert match_segment_glob("src/Main.PY", "src/*.py", case_sensitive=True) is False
        assert match_segment_glob("src/Main.PY", "src/*.py", case_sensitive=False) is True

    # ---- R3: Preserve exact path identity ----

    def test_r3_preserves_leading_and_trailing_spaces_in_filenames(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        spaced_name = " report.txt "
        spaced_file = repo / "docs" / spaced_name
        spaced_file.write_text("spaced\n", encoding="utf-8")

        policy = SafeFilePolicy()
        # Write scope explicitly permits only the exact non-spaced name.
        cfg = FilePolicyConfig(allowed_write_patterns=("docs/report.txt",))

        decision = policy.evaluate(repo, f"docs/{spaced_name}", FileOperation.WRITE, cfg)
        assert decision.allowed is False
        assert decision.reason_code == "OUTSIDE_WRITE_SCOPE"
        assert decision.relative_path == f"docs/{spaced_name}"
        assert decision.resolved_path == str(spaced_file.resolve())

        # Exact spaced scope succeeds and returns the exact resolved path.
        exact_cfg = FilePolicyConfig(allowed_write_patterns=(f"docs/{spaced_name}",))
        ok = policy.evaluate(repo, f"docs/{spaced_name}", FileOperation.WRITE, exact_cfg)
        assert ok.allowed is True
        assert ok.relative_path == f"docs/{spaced_name}"
        assert ok.resolved_path == str(spaced_file.resolve())

        # Empty and whitespace-only paths are still rejected.
        for bad in (None, "", "   ", "\t\n"):
            d = policy.evaluate(repo, bad, FileOperation.READ, cfg)
            assert d.allowed is False
            assert d.reason_code == "INVALID_PATH"

    # ---- R4: Split filesystem case sensitivity ----

    def test_r4_case_sensitive_allow_and_case_insensitive_sensitive_denial(
        self, tmp_path: Path
    ) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        default_cfg = FilePolicyConfig(allowed_write_patterns=("src/*.py",))

        # Differently cased path must NOT expand a configured write scope by default.
        assert policy.evaluate(repo, "SRC/Main.PY", FileOperation.WRITE, default_cfg).allowed is (
            False
        )
        stage_case = policy.evaluate(repo, "SRC/Main.PY", FileOperation.STAGE, default_cfg)
        assert stage_case.allowed is False
        # On case-insensitive volume, SRC/Main.PY resolves to an existing regular file
        # and must fail OUTSIDE_WRITE_SCOPE; on case-sensitive volume it fails STAGE_TARGET_MISSING.
        assert stage_case.reason_code in {"OUTSIDE_WRITE_SCOPE", "STAGE_TARGET_MISSING"}

        # Sensitive files denied case-insensitively by default.
        for variant in (".ENV", "CERT.PEM", "Credentials.JSON", "ID_RSA"):
            d = policy.evaluate(repo, variant, FileOperation.READ, default_cfg)
            assert d.allowed is False, variant
            assert d.reason_code == "SENSITIVE_FILE_DENIED"

        # Explicit overrides remain supported.
        strict_sensitive = FilePolicyConfig(
            sensitive_case_sensitive=True,
            allowed_write_patterns=("**",),
        )
        assert policy.evaluate(repo, "CERT.PEM", FileOperation.READ, strict_sensitive).allowed

        ci_allow = FilePolicyConfig(
            allow_case_sensitive=False,
            allowed_write_patterns=("src/*.py",),
        )
        assert policy.evaluate(repo, "SRC/Main.PY", FileOperation.WRITE, ci_allow).allowed is True

    def test_r4_detect_filesystem_case_sensitivity_handles_unavailable(
        self, tmp_path: Path
    ) -> None:
        empty_dir = tmp_path / "empty_dir"
        empty_dir.mkdir()
        assert detect_filesystem_case_sensitivity(empty_dir) is None
        assert detect_filesystem_case_sensitivity(tmp_path / "missing") is None

        repo = _make_repo(tmp_path)
        result = detect_filesystem_case_sensitivity(repo)
        assert result in (True, False, None)

    def test_missing_malformed_unknown_and_fail_closed(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig()

        assert policy.evaluate(repo, "src/main.py", "DELETE", cfg).reason_code == (
            "UNKNOWN_OPERATION"
        )
        assert policy.evaluate(repo, "src/main.py", FileOperation.READ, None).reason_code == (
            "MISSING_POLICY_CONFIG"
        )
        null_decision = policy.evaluate(repo, "src/main.py\x00.txt", FileOperation.READ, cfg)
        assert null_decision.reason_code == "INVALID_PATH"
        assert (
            policy.evaluate(tmp_path / "missing", "a.py", FileOperation.READ, cfg).reason_code
            == "UNRESOLVED_ROOT"
        )
        assert (
            policy.evaluate(repo / "src" / "main.py", "a.py", FileOperation.READ, cfg).reason_code
            == "INVALID_ROOT"
        )

        # Zero side effects.
        assert not (repo / ".gitignore").exists()
        assert not (repo / ".agentos").exists()

    # ---- R7: STAGE authorizes individual regular files only ----

    def test_r7_stage_directory_with_nested_env_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        (repo / "src" / ".env").write_text("DUMMY=1\n", encoding="utf-8")
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("src/**",))
        decision = policy.evaluate(repo, "src", FileOperation.STAGE, cfg)
        assert decision.allowed is False
        assert decision.reason_code == "DIRECTORY_STAGE_DENIED"

    def test_r7_stage_directory_with_nested_private_key_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        (repo / "src" / "nested").mkdir(parents=True)
        (repo / "src" / "nested" / "id_rsa").write_text("DUMMY_KEY\n", encoding="utf-8")
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("src/**",))
        decision = policy.evaluate(repo, "src", FileOperation.STAGE, cfg)
        assert decision.allowed is False
        assert decision.reason_code == "DIRECTORY_STAGE_DENIED"

    def test_r7_stage_directory_with_agentos_artifacts_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        (repo / "src" / ".agentos").mkdir(parents=True)
        (repo / "src" / ".agentos" / "history").write_text("state\n", encoding="utf-8")
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("src/**",))
        decision = policy.evaluate(repo, "src", FileOperation.STAGE, cfg)
        assert decision.allowed is False
        assert decision.reason_code == "DIRECTORY_STAGE_DENIED"

    def test_r7_clean_directory_stage_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("**",))
        for target in ("src", "src/pkg", "."):
            decision = policy.evaluate(repo, target, FileOperation.STAGE, cfg)
            assert decision.allowed is False
            assert decision.reason_code == "DIRECTORY_STAGE_DENIED"

    def test_r7_permitted_regular_file_stage_allowed(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("src/**",))
        decision = policy.evaluate(repo, "src/main.py", FileOperation.STAGE, cfg)
        assert decision.allowed is True
        assert decision.reason_code == "ALLOWED_STAGE"
        assert decision.resolved_path is not None
        st = os.lstat(decision.resolved_path)
        assert stat.S_ISREG(st.st_mode)

    def test_r7_file_symlink_stage_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        link = repo / "src" / "link_to_main.py"
        link.symlink_to(repo / "src" / "main.py")
        broken = repo / "src" / "broken_link.py"
        broken.symlink_to(repo / "src" / "missing.py")
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("src/**",))

        d_link = policy.evaluate(repo, "src/link_to_main.py", FileOperation.STAGE, cfg)
        assert d_link.allowed is False
        assert d_link.reason_code == "SYMLINK_STAGE_DENIED"

        d_broken = policy.evaluate(repo, "src/broken_link.py", FileOperation.STAGE, cfg)
        assert d_broken.allowed is False
        assert d_broken.reason_code == "SYMLINK_STAGE_DENIED"

    def test_r7_directory_symlink_stage_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        dir_link = repo / "src" / "dir_link"
        dir_link.symlink_to(repo / "src" / "pkg")
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("src/**",))
        decision = policy.evaluate(repo, "src/dir_link", FileOperation.STAGE, cfg)
        assert decision.allowed is False
        assert decision.reason_code == "SYMLINK_STAGE_DENIED"

    def test_r7_symlinked_parent_stage_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        dir_link = repo / "src" / "pkg_link"
        dir_link.symlink_to(repo / "src" / "pkg")
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("src/**",))
        decision = policy.evaluate(repo, "src/pkg_link/util.py", FileOperation.STAGE, cfg)
        assert decision.allowed is False
        assert decision.reason_code == "SYMLINK_STAGE_DENIED"

        # Symlink parent traversed via '..' is rejected early with PATH_TRAVERSAL_DENIED (R13).
        via_parent = policy.evaluate(repo, "src/pkg_link/../main.py", FileOperation.STAGE, cfg)
        assert via_parent.allowed is False
        assert via_parent.reason_code == "PATH_TRAVERSAL_DENIED"

    def test_r7_missing_target_stage_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("src/**",))
        decision = policy.evaluate(repo, "src/deleted.py", FileOperation.STAGE, cfg)
        assert decision.allowed is False
        assert decision.reason_code == "STAGE_TARGET_MISSING"

    def test_r7_special_file_stage_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        fifo = repo / "src" / "pipe.fifo"
        os.mkfifo(fifo)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("src/**",))
        decision = policy.evaluate(repo, "src/pipe.fifo", FileOperation.STAGE, cfg)
        assert decision.allowed is False
        assert decision.reason_code == "STAGE_NON_REGULAR_TARGET"

    # ---- R8: LIST authorizes actual directories only ----

    def test_r8_existing_directory_listing_allowed(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_read_patterns=("src/**",))
        decision = policy.evaluate(repo, "src/pkg", FileOperation.LIST, cfg)
        assert decision.allowed is True
        assert decision.reason_code == "ALLOWED_LIST"
        assert decision.resolved_path == str((repo / "src" / "pkg").resolve())

    def test_r8_regular_file_listing_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig()
        decision = policy.evaluate(repo, "src/main.py", FileOperation.LIST, cfg)
        assert decision.allowed is False
        assert decision.reason_code == "LIST_TARGET_NOT_DIRECTORY"

        fifo = repo / "src" / "pipe.fifo"
        os.mkfifo(fifo)
        fifo_d = policy.evaluate(repo, "src/pipe.fifo", FileOperation.LIST, cfg)
        assert fifo_d.allowed is False
        assert fifo_d.reason_code == "LIST_TARGET_NOT_DIRECTORY"

    def test_r8_missing_directory_listing_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig()
        decision = policy.evaluate(repo, "src/nonexistent_dir", FileOperation.LIST, cfg)
        assert decision.allowed is False
        assert decision.reason_code == "LIST_TARGET_MISSING"

    def test_r8_out_of_scope_directory_listing_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_read_patterns=("src/**",))
        decision = policy.evaluate(repo, "docs", FileOperation.LIST, cfg)
        assert decision.allowed is False
        assert decision.reason_code == "OUTSIDE_READ_SCOPE"

    def test_r8_symlink_directory_listing_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        (repo / "src" / "dir_link").symlink_to(repo / "src" / "pkg")
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig()
        decision = policy.evaluate(repo, "src/dir_link", FileOperation.LIST, cfg)
        assert decision.allowed is False
        assert decision.reason_code == "SYMLINK_LIST_DENIED"

        # Symlinked project root must also be denied for LIST.
        root_link = tmp_path / "repo_link"
        root_link.symlink_to(repo)
        root_d = policy.evaluate(root_link, ".", FileOperation.LIST, cfg)
        assert root_d.allowed is False
        assert root_d.reason_code == "SYMLINK_LIST_DENIED"

    def test_r8_symlink_file_listing_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        (repo / "src" / "file_link.py").symlink_to(repo / "src" / "main.py")
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig()
        decision = policy.evaluate(repo, "src/file_link.py", FileOperation.LIST, cfg)
        assert decision.allowed is False
        assert decision.reason_code == "SYMLINK_LIST_DENIED"

    def test_r8_symlinked_parent_listing_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        (repo / "src" / "nested").mkdir()
        (repo / "src" / "nested" / "sub").mkdir()
        (repo / "src" / "nested_link").symlink_to(repo / "src" / "nested")
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig()
        decision = policy.evaluate(repo, "src/nested_link/sub", FileOperation.LIST, cfg)
        assert decision.allowed is False
        assert decision.reason_code == "SYMLINK_LIST_DENIED"

    def test_r8_root_listing_policy_preserved(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()

        assert policy.evaluate(repo, ".", FileOperation.LIST, FilePolicyConfig()).allowed is True

        restricted = FilePolicyConfig(allowed_read_patterns=("src/**",))
        denied = policy.evaluate(repo, ".", FileOperation.LIST, restricted)
        assert denied.allowed is False
        assert denied.reason_code == "ROOT_LIST_DENIED"

        explicit = FilePolicyConfig(allowed_read_patterns=("src/**",), allow_root_list=True)
        allowed = policy.evaluate(repo, ".", FileOperation.LIST, explicit)
        assert allowed.allowed is True
        assert allowed.reason_code == "ALLOWED_ROOT_LIST"

    def test_r8_listing_never_grants_child_read_access(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        (repo / ".env").write_text("DUMMY=1\n", encoding="utf-8")
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_read_patterns=("src/**",), allow_root_list=True)

        assert policy.evaluate(repo, ".", FileOperation.LIST, cfg).allowed is True
        assert policy.evaluate(repo, "docs/guide.md", FileOperation.READ, cfg).allowed is False
        assert policy.evaluate(repo, ".env", FileOperation.READ, cfg).allowed is False

    # ---- R13: Reject parent-directory traversal before normalization ----

    @staticmethod
    def _make_reentry_repo(tmp_path: Path) -> Path:
        repo = tmp_path / "repo"
        (repo / "real" / "nested").mkdir(parents=True)
        (repo / "real" / "nested" / "ok.py").write_text("VALUE = 1\n", encoding="utf-8")
        (repo / "alias").symlink_to(repo / "real")
        return repo

    def test_r13_stage_path_leaves_and_reenters_root_denied(self, tmp_path: Path) -> None:
        repo = self._make_reentry_repo(tmp_path)
        assert (repo / "alias").is_symlink()
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("**",))
        d = policy.evaluate(repo, "../repo/alias/nested/ok.py", FileOperation.STAGE, cfg)
        assert d.allowed is False
        assert d.reason_code == "PATH_TRAVERSAL_DENIED"
        assert d.canonical_root == str(repo.resolve())

    def test_r13_list_path_leaves_and_reenters_root_denied(self, tmp_path: Path) -> None:
        repo = self._make_reentry_repo(tmp_path)
        assert (repo / "alias").is_symlink()
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig()
        d = policy.evaluate(repo, "../repo/alias/nested", FileOperation.LIST, cfg)
        assert d.allowed is False
        assert d.reason_code == "PATH_TRAVERSAL_DENIED"

    def test_r13_read_path_parent_traversal_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        d = policy.evaluate(repo, "../repo/src/main.py", FileOperation.READ, FilePolicyConfig())
        assert d.allowed is False
        assert d.reason_code == "PATH_TRAVERSAL_DENIED"

    def test_r13_write_path_parent_traversal_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("**",))
        d = policy.evaluate(repo, "../repo/src/main.py", FileOperation.WRITE, cfg)
        assert d.allowed is False
        assert d.reason_code == "PATH_TRAVERSAL_DENIED"

    def test_r13_search_path_parent_traversal_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        d = policy.evaluate(repo, "../repo/src/main.py", FileOperation.SEARCH, FilePolicyConfig())
        assert d.allowed is False
        assert d.reason_code == "PATH_TRAVERSAL_DENIED"

    def test_r13_in_root_parent_traversal_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("**",))
        for op in FileOperation:
            d = policy.evaluate(repo, "src/../src/main.py", op, cfg)
            assert d.allowed is False
            assert d.reason_code == "PATH_TRAVERSAL_DENIED"

    def test_r13_windows_separator_traversal_denied(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("**",))
        for bad in (r"..\repo\src\main.py", r"src\..\src\main.py", r"src/..\src/main.py"):
            d = policy.evaluate(repo, bad, FileOperation.READ, cfg)
            assert d.allowed is False
            assert d.reason_code == "PATH_TRAVERSAL_DENIED"

    def test_r13_symlink_reentry_stage_bypass_denied(self, tmp_path: Path) -> None:
        repo = self._make_reentry_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("**",))
        d = policy.evaluate(repo, "../repo/alias/nested/ok.py", FileOperation.STAGE, cfg)
        assert d.allowed is False
        assert d.reason_code == "PATH_TRAVERSAL_DENIED"
        assert d.canonical_root == str(repo.resolve())

    def test_r13_symlink_reentry_list_bypass_denied(self, tmp_path: Path) -> None:
        repo = self._make_reentry_repo(tmp_path)
        policy = SafeFilePolicy()
        d = policy.evaluate(repo, "../repo/alias/nested", FileOperation.LIST, FilePolicyConfig())
        assert d.allowed is False
        assert d.reason_code == "PATH_TRAVERSAL_DENIED"

    def test_r13_symlink_reentry_filter_list_bypass_denied(self, tmp_path: Path) -> None:
        repo = self._make_reentry_repo(tmp_path)
        policy = SafeFilePolicy()
        result = policy.filter_list_entries(
            repo,
            ["../repo/alias/nested/ok.py", r"..\repo\alias\nested\ok.py"],
            FilePolicyConfig(),
        )
        assert result == []

    def test_r13_symlink_reentry_absolute_path_bypass_denied(self, tmp_path: Path) -> None:
        repo = self._make_reentry_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("**",))
        abs_reentry = f"{repo.resolve()}/../repo/alias/nested/ok.py"
        d = policy.evaluate(repo, abs_reentry, FileOperation.STAGE, cfg)
        assert d.allowed is False
        assert d.reason_code == "PATH_TRAVERSAL_DENIED"

    def test_r13_component_walker_reports_traversal(self, tmp_path: Path) -> None:
        repo = self._make_reentry_repo(tmp_path)
        canonical = repo.resolve()
        status, _ = file_policy_module._has_symlink_component_from_root(
            canonical, repo, Path("../repo/alias/nested/ok.py")
        )
        assert status == file_policy_module._PathWalkStatus.TRAVERSAL
        assert status != file_policy_module._PathWalkStatus.CLEAR

        outside = tmp_path / "external_file.py"
        status_abs, _ = file_policy_module._has_symlink_component_from_root(
            canonical, repo, outside
        )
        assert status_abs == file_policy_module._PathWalkStatus.TRAVERSAL

    def test_r13_component_walker_reports_uninspectable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = _make_repo(tmp_path)
        canonical = repo.resolve()
        real_lstat = os.lstat

        def _failing_lstat(path: os.PathLike[str] | str):
            if str(path).endswith("main.py"):
                raise PermissionError("simulated EACCES")
            return real_lstat(path)

        monkeypatch.setattr(file_policy_module.os, "lstat", _failing_lstat)
        status, offending = file_policy_module._has_symlink_component_from_root(
            canonical, repo, Path("src/main.py")
        )
        assert status == file_policy_module._PathWalkStatus.UNINSPECTABLE
        assert offending is not None

        # Caller evaluate() fails closed with PATH_INSPECTION_FAILED.
        decision = SafeFilePolicy().evaluate(
            repo,
            "src/main.py",
            FileOperation.STAGE,
            FilePolicyConfig(allowed_write_patterns=("src/**",)),
        )
        assert decision.allowed is False
        assert decision.reason_code == "PATH_INSPECTION_FAILED"

    def test_r13_normal_direct_paths_remain_authorized(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("src/**",))
        assert policy.evaluate(repo, "src/main.py", FileOperation.READ, cfg).allowed is True
        assert policy.evaluate(repo, "src/main.py", FileOperation.WRITE, cfg).allowed is True
        assert policy.evaluate(repo, "src/main.py", FileOperation.STAGE, cfg).allowed is True
        assert policy.evaluate(repo, "src/main.py", FileOperation.SEARCH, cfg).allowed is True
        assert policy.evaluate(repo, "src/pkg", FileOperation.LIST, cfg).allowed is True

    def test_r13_filename_containing_two_dots_is_not_traversal(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path)
        dotted = repo / "docs" / "file..txt"
        dotted.write_text("hello\n", encoding="utf-8")
        policy = SafeFilePolicy()
        cfg = FilePolicyConfig(allowed_write_patterns=("docs/**",))
        assert file_policy_module._contains_parent_traversal_component("docs/file..txt") is False
        d = policy.evaluate(repo, "docs/file..txt", FileOperation.READ, cfg)
        assert d.allowed is True
        assert d.relative_path == "docs/file..txt"
        s = policy.evaluate(repo, "docs/file..txt", FileOperation.STAGE, cfg)
        assert s.allowed is True
        assert s.reason_code == "ALLOWED_STAGE"


# ---------------------------------------------------------------------------
# SecretRedactor tests (Stage 0.1 baseline + Stage 0.1R R6 regressions)
# ---------------------------------------------------------------------------


class _DummyPayload(BaseModel):
    note: str
    token: str


@dataclass
class _DummyDataclass:
    label: str
    secret: str


class _UnsupportedObject:
    def __init__(self, value: str) -> None:
        self._value = value

    def __repr__(self) -> str:
        return f"<UnsupportedObject value={self._value}>"


class TestSecretRedactor:
    def test_reexport_identity(self) -> None:
        assert ReexportedSecretRedactor is SecretRedactor

    @pytest.mark.parametrize(
        ("label", "secret"),
        [
            ("groq_api_key", "gsk_" + "DummyGroqToken123456"),
            ("gemini_api_key", "AIza" + "DummyGeminiKeyValue1234567890"),
            ("openrouter_key", "sk-or-" + "DummyOpenRouter123456"),
            ("openai_proj_key", "sk-proj-" + "DummyProjectKey123456"),
            ("generic_sk_key", "sk-" + "DummyGenericSecretKey123456"),
            ("github_classic", "ghp_" + "DummyGitHubToken1234567890"),
            ("github_pat", "github_pat_" + "DummyFineGrainedToken1234567890"),
            ("aws_access_key", "AKIA" + "DUMMYKEY00001234"),
            ("slack_bot_token", "xoxb-" + "1234567890-DUMMYSLACK"),
            ("jwt_token", "eyJ0eXAiOiJKV1Qi.eyJzdWIiOiJkdW1teSJ9.DummySignature12345"),
            ("tavily_key", "tvly-" + "DummyTavilyKey123456"),
            ("nvidia_key", "nvapi-" + "DummyNvidiaKey123456"),
        ],
    )
    def test_each_supported_secret_pattern(self, label: str, secret: str) -> None:
        redactor = SecretRedactor()
        text = f"header {label}={secret} trailer"
        out = redactor.redact_text(text)
        assert secret not in out, f"{label} leaked!"
        assert REDACTED_MARKER in out
        assert "header" in out and "trailer" in out

    def test_bearer_aws_secret_url_userinfo_and_pem(self) -> None:
        redactor = SecretRedactor()
        bearer_val = "DummyBearerToken_ABC123456"
        aws_secret = "DummyAwsSecretValue1234567890+/"
        url_cred = "dummyuser:dummypass"
        pem_body = "DUMMY_PRIVATE_KEY_BODY_LINE_1\nDUMMY_PRIVATE_KEY_BODY_LINE_2"
        pem = f"-----BEGIN RSA PRIVATE KEY-----\n{pem_body}\n-----END RSA PRIVATE KEY-----"

        sample = (
            f"Authorization: Bearer {bearer_val}\n"
            f"aws_secret_access_key={aws_secret}\n"
            f"db=postgresql://{url_cred}@localhost:5432/app\n"
            f"{pem}\n"
            "Ordinary sentence stays intact."
        )
        out = redactor.redact_text(sample)
        for leak in (bearer_val, aws_secret, "dummypass", "DUMMY_PRIVATE_KEY_BODY_LINE_1"):
            assert leak not in out
        assert "Ordinary sentence stays intact." in out
        assert "postgresql://[REDACTED]@localhost:5432/app" in out
        assert "Authorization: Bearer [REDACTED]" in out
        assert redactor.redact_text(out) == out

    def test_r6_short_registered_secrets_redacted_and_whitespace_ignored(self) -> None:
        redactor = SecretRedactor(["s3c", "   ", ""])
        assert redactor.redact_text("token=s3c ok") == f"token={REDACTED_MARKER} ok"
        assert redactor.redact_text("Ordinary prose stays intact.") == (
            "Ordinary prose stays intact."
        )

    def test_registered_secrets_longest_first_and_clear(self) -> None:
        short_secret = "CUSTOM_SEC_123"
        long_secret = "CUSTOM_SEC_123_EXTENDED_999"
        redactor = SecretRedactor([short_secret, long_secret])
        out = redactor.redact_text(f"val={long_secret}")
        assert out == f"val={REDACTED_MARKER}"
        assert "EXTENDED" not in out

        redactor.clear()
        assert redactor.redact_text("plain text ok") == "plain text ok"

    def test_r6_unsupported_object_and_dataclass_redacted_safely(self) -> None:
        dyn = "DYN_OBJ_DUMMY_987654"
        redactor = SecretRedactor([dyn])
        unsupported = _UnsupportedObject(dyn)
        redacted_obj = redactor.redact_value({"obj": unsupported})
        assert isinstance(redacted_obj["obj"], str)
        assert dyn not in redacted_obj["obj"]
        assert REDACTED_MARKER in redacted_obj["obj"]

        # Object whose __repr__ raises falls back to REDACTED_MARKER.
        class _BadRepr:
            def __repr__(self) -> str:
                raise RuntimeError("boom")

        assert redactor.redact_value(_BadRepr()) == REDACTED_MARKER

        dc_out = redactor.redact_value(_DummyDataclass(label="safe", secret=dyn))
        assert dc_out == {"label": "safe", "secret": REDACTED_MARKER}

    def test_structured_nested_values_and_malformed_inputs(self) -> None:
        dyn = "DYN_PROVIDER_DUMMY_987654"
        redactor = SecretRedactor([dyn])
        payload = {
            "nested": {
                "list": ["ok", "Bearer DummyBearer999999", {"deep": dyn}],
                "tuple": (dyn, 42, True, None),
                "set": {dyn, "safe"},
            },
            "model": _DummyPayload(note="keep", token=dyn),
            "count": 7,
        }
        redacted = redactor.redact_mapping(payload)
        assert dyn not in repr(redacted)
        assert "DummyBearer999999" not in repr(redacted)
        assert redacted["count"] == 7
        assert redacted["nested"]["tuple"][1:] == (42, True, None)
        assert redacted["model"]["note"] == "keep"
        assert redacted["model"]["token"] == REDACTED_MARKER

        class _BadStr:
            def __str__(self) -> str:
                raise RuntimeError("boom")

        assert redactor.redact_text(None) == ""
        assert redactor.redact_text("") == ""
        assert redactor.redact_text(12345) == "12345"
        assert redactor.redact_text(_BadStr()) == REDACTED_MARKER
        assert redactor.redact_text("Just ordinary non-secret prose.") == (
            "Just ordinary non-secret prose."
        )

    # ---- R10: Recursive mapping-key redaction & collision handling ----

    def test_r10_bytes_mapping_key_secret_redacted(self) -> None:
        secret = "BYTES_KEY_SECRET_998877"
        redactor = SecretRedactor([secret])
        out = redactor.redact_value({f"hdr:{secret}".encode(): "ok"})
        assert f"hdr:{REDACTED_MARKER}" in out
        assert secret not in repr(out)
        assert all(isinstance(k, str) for k in out)

    def test_r10_tuple_mapping_key_recursively_redacted(self) -> None:
        secret = "TUPLE_KEY_SECRET_112233"
        redactor = SecretRedactor([secret])
        out = redactor.redact_value({("prefix", secret, 42, b"tok:" + secret.encode()): "v"})
        expected_key = ("prefix", REDACTED_MARKER, 42, f"tok:{REDACTED_MARKER}")
        assert expected_key in out
        assert out[expected_key] == "v"
        assert secret not in repr(out)

        # Tuple containing a dataclass turns unhashable after redaction -> redacted textual key.
        @dataclass(frozen=True)
        class _FrozenKey:
            name: str
            tok: str

        dc_tuple_out = redactor.redact_value({("k", _FrozenKey("svc", secret)): "val"})
        assert len(dc_tuple_out) == 1
        only_key = next(iter(dc_tuple_out))
        assert isinstance(only_key, str)
        assert secret not in only_key
        assert REDACTED_MARKER in only_key

    def test_r10_custom_object_mapping_key_safely_redacted(self) -> None:
        secret = "OBJ_KEY_SECRET_445566"
        redactor = SecretRedactor([secret])
        custom_key = _UnsupportedObject(secret)
        out = redactor.redact_value({custom_key: "data"})
        assert len(out) == 1
        only_key = next(iter(out))
        assert isinstance(only_key, str)
        assert secret not in only_key
        assert REDACTED_MARKER in only_key

        class _BadReprKey:
            def __repr__(self) -> str:
                raise RuntimeError("boom")

        bad_out = redactor.redact_value({_BadReprKey(): "data"})
        assert bad_out == {REDACTED_MARKER: "data"}

    def test_r10_string_mapping_key_token_redacted(self) -> None:
        token = "ghp_" + "DummyKeyHeaderToken1234567"
        redactor = SecretRedactor()
        out = redactor.redact_value({f"Authorization:{token}": "val"})
        assert out == {f"Authorization:{REDACTED_MARKER}": "val"}
        assert token not in repr(out)

    def test_r10_key_collision_raises_explicit_error(self) -> None:
        sec1 = "COLLIDE_SECRET_ALPHA"
        sec2 = "COLLIDE_SECRET_BETA"
        redactor = SecretRedactor([sec1, sec2])
        with pytest.raises(RedactionKeyCollisionError) as exc_info:
            redactor.redact_value({sec1: "first", sec2: "second"})
        msg = str(exc_info.value)
        assert sec1 not in msg
        assert sec2 not in msg

    def test_r10_nested_mapping_keys_redacted(self) -> None:
        secret = "NESTED_KEY_SECRET_7788"
        redactor = SecretRedactor([secret])
        out = redactor.redact_value({"outer": {f"inner:{secret}": {secret.encode(): "ok"}}})
        assert secret not in repr(out)
        assert out == {"outer": {f"inner:{REDACTED_MARKER}": {REDACTED_MARKER: "ok"}}}

    def test_r10_safe_nonstring_primitive_keys_preserved(self) -> None:
        redactor = SecretRedactor(["DUMMY_VAL"])
        data = {None: "n", True: "t", 0: "z", 42: "i", 3.5: "f"}
        # Note: True == 1 in Python, so use 0 and 42 to avoid input-level collision.
        out = redactor.redact_value(data)
        assert out == {None: "n", True: "t", 0: "z", 42: "i", 3.5: "f"}

    # ---- R11: Safe set & frozenset redaction (deterministically sorted lists) ----

    def test_r11_set_with_frozen_dataclass_does_not_raise(self) -> None:
        @dataclass(frozen=True)
        class _Item:
            name: str
            tok: str

        secret = "SET_DC_SECRET_1122"
        redactor = SecretRedactor([secret])
        out = redactor.redact_value({_Item("b", secret), _Item("a", "clean")})
        assert isinstance(out, list)
        assert len(out) == 2
        assert secret not in repr(out)
        assert out == [
            {"name": "a", "tok": "clean"},
            {"name": "b", "tok": REDACTED_MARKER},
        ]

    def test_r11_frozenset_with_supported_objects_does_not_raise(self) -> None:
        @dataclass(frozen=True)
        class _Entry:
            k: str
            v: str

        secret = "FSET_DC_SECRET_3344"
        redactor = SecretRedactor([secret])
        out = redactor.redact_value(frozenset({_Entry("x", secret), (1, secret), b"ok"}))
        assert isinstance(out, list)
        assert len(out) == 3
        assert secret not in repr(out)
        assert {"k": "x", "v": REDACTED_MARKER} in out
        assert (1, REDACTED_MARKER) in out
        assert "ok" in out

    def test_r11_nested_tuple_dataclass_inside_set(self) -> None:
        @dataclass(frozen=True)
        class _Inner:
            tag: str
            secret: str

        secret = "NESTED_TUPLE_DC_5566"
        redactor = SecretRedactor([secret])
        data = {("outer", _Inner("t1", secret))}
        out = redactor.redact_value(data)
        assert isinstance(out, list)
        assert out == [("outer", {"tag": "t1", "secret": REDACTED_MARKER})]
        assert secret not in repr(out)

    def test_r11_redaction_collision_preserves_all_entries(self) -> None:
        s1 = "SET_COLLIDE_ONE"
        s2 = "SET_COLLIDE_TWO"
        redactor = SecretRedactor([s1, s2])
        out = redactor.redact_value({s1, s2, "keep"})
        assert isinstance(out, list)
        assert len(out) == 3
        assert out.count(REDACTED_MARKER) == 2
        assert "keep" in out
        assert s1 not in repr(out)
        assert s2 not in repr(out)

    def test_r11_set_output_is_deterministically_ordered(self) -> None:
        redactor = SecretRedactor(["SEC_SORT_99"])
        first = redactor.redact_value({"zeta", "alpha", 10, 2, True, None, "SEC_SORT_99"})
        second = redactor.redact_value({"SEC_SORT_99", None, 2, "alpha", True, 10, "zeta"})
        assert isinstance(first, list)
        assert first == second

    def test_r11_ordinary_set_values_are_preserved(self) -> None:
        redactor = SecretRedactor(["UNRELATED_SECRET"])
        out = redactor.redact_value({"apple", "banana", "cherry"})
        assert out == ["apple", "banana", "cherry"]

    def test_r11_recursion_depth_limit_preserved(self) -> None:
        redactor = SecretRedactor()
        deep: object = "leaf"
        for _ in range(40):
            deep = (deep,)
        out = redactor.redact_value({deep})
        assert isinstance(out, list)
        assert REDACTED_MARKER in repr(out)


# ---------------------------------------------------------------------------
# SubprocessEnvSanitizer tests (Stage 0.1 baseline + Stage 0.1R2 R9 regressions)
# ---------------------------------------------------------------------------


class TestSubprocessEnvSanitizer:
    def _dummy_env(self) -> dict[str, str]:
        return {
            "PATH": "/usr/bin:/bin",
            "HOME": "/Users/dummy",
            "USER": "dummy",
            "LOGNAME": "dummy",
            "LANG": "en_US.UTF-8",
            "TERM": "xterm-256color",
            "SHELL": "/bin/zsh",
            "TMPDIR": "/tmp",
            "XDG_CONFIG_HOME": "/Users/dummy/.config",
            "XDG_CACHE_HOME": "/Users/dummy/.cache",
            "XDG_DATA_HOME": "/Users/dummy/.local/share",
            "COPILOT_GITHUB_TOKEN": "ghp_DummyCopilotToken000000000",
            "COPILOT_PROVIDER_API_KEY": "sk_DummyCopilotProvider0000",
            "GH_TOKEN": "ghp_DummyGhToken0000000000000",
            "GITHUB_TOKEN": "ghp_DummyGitHubToken000000000",
            "GH_HOST": "github.com",
            "AGY_CLI_MAC_OPTION_AS_ALT": "true",
            "OPENAI_API_KEY": "sk_DummyOpenAi000000000000000",
            "GROQ_API_KEY": "gsk_DummyGroq0000000000000000",
            "GEMINI_API_KEY": "AIzaDummyGemini0000000000000000",
            "AWS_SECRET_ACCESS_KEY": "DummyAwsSecret00000000000000",
            "RANDOM_UNRELATED_VAR": "should_never_pass",
        }

    def _patch_parent_env(
        self, monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
    ) -> dict[str, str]:
        monkeypatch.setattr(env_policy_module, "_read_parent_environment", lambda: env)
        return env

    def test_base_profile_contains_only_approved_base_vars(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = self._patch_parent_env(monkeypatch, self._dummy_env())
        snapshot = dict(source)
        sanitizer = SubprocessEnvSanitizer()

        out = sanitizer.sanitize(EnvProfile.BASE)
        assert set(out.keys()).issubset(BASE_ALLOWED_KEYS)
        assert out["PATH"] == "/usr/bin:/bin"
        assert out["HOME"] == "/Users/dummy"
        assert "RANDOM_UNRELATED_VAR" not in out
        assert "GH_TOKEN" not in out
        assert "OPENAI_API_KEY" not in out
        assert source == snapshot

    def test_antigravity_cannot_receive_copilot_or_github_credentials(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._patch_parent_env(monkeypatch, self._dummy_env())
        sanitizer = SubprocessEnvSanitizer()

        out = sanitizer.sanitize("antigravity")
        assert out["AGY_CLI_MAC_OPTION_AS_ALT"] == "true"
        for forbidden in (
            "COPILOT_GITHUB_TOKEN",
            "COPILOT_PROVIDER_API_KEY",
            "GH_TOKEN",
            "GITHUB_TOKEN",
            "GH_HOST",
            "OPENAI_API_KEY",
            "GROQ_API_KEY",
            "GEMINI_API_KEY",
            "AWS_SECRET_ACCESS_KEY",
        ):
            assert forbidden not in out

    def test_copilot_cannot_receive_unrelated_provider_keys(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = self._patch_parent_env(monkeypatch, self._dummy_env())
        sanitizer = SubprocessEnvSanitizer()

        out = sanitizer.sanitize(EnvProfile.COPILOT)
        assert out["COPILOT_GITHUB_TOKEN"] == source["COPILOT_GITHUB_TOKEN"]
        assert out["GH_TOKEN"] == source["GH_TOKEN"]
        for forbidden in (
            "AGY_CLI_MAC_OPTION_AS_ALT",
            "OPENAI_API_KEY",
            "GROQ_API_KEY",
            "GEMINI_API_KEY",
            "AWS_SECRET_ACCESS_KEY",
            "RANDOM_UNRELATED_VAR",
        ):
            assert forbidden not in out

    def test_codex_receives_only_base_vars(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._patch_parent_env(monkeypatch, self._dummy_env())
        sanitizer = SubprocessEnvSanitizer()

        out = sanitizer.sanitize(EnvProfile.CODEX)
        # And the mark that says "you were started by AgentOS", which is no secret.
        assert set(out.keys()) - {"AGENTOS_INSIDE_AGENT"} <= set(BASE_ALLOWED_KEYS)
        assert "OPENAI_API_KEY" not in out
        assert "GH_TOKEN" not in out

    def test_verification_receives_no_provider_secrets_and_disables_bytecode(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._patch_parent_env(monkeypatch, self._dummy_env())
        sanitizer = SubprocessEnvSanitizer()

        out = sanitizer.sanitize(EnvProfile.VERIFICATION)
        assert out["PYTHONDONTWRITEBYTECODE"] == "1"
        assert out["PATH"] == "/usr/bin:/bin"
        for forbidden in (
            "COPILOT_GITHUB_TOKEN",
            "COPILOT_PROVIDER_API_KEY",
            "GH_TOKEN",
            "GITHUB_TOKEN",
            "OPENAI_API_KEY",
            "GROQ_API_KEY",
            "GEMINI_API_KEY",
            "AWS_SECRET_ACCESS_KEY",
            "AGY_CLI_MAC_OPTION_AS_ALT",
            "RANDOM_UNRELATED_VAR",
        ):
            assert forbidden not in out

    # ---- R9: No public source_env or protected-override bypasses ----

    def test_r9_sanitize_has_no_public_source_env_parameter(self) -> None:
        sig = inspect.signature(SubprocessEnvSanitizer.sanitize)
        assert "source_env" not in sig.parameters
        assert list(sig.parameters.keys()) == ["self", "profile", "extra_env"]

    def test_r9_sanitize_has_no_trusted_override_parameters(self) -> None:
        sig = inspect.signature(SubprocessEnvSanitizer.sanitize)
        assert "trusted_overrides" not in sig.parameters
        assert "allow_protected_overrides" not in sig.parameters

    def test_r9_path_override_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._patch_parent_env(monkeypatch, self._dummy_env())
        sanitizer = SubprocessEnvSanitizer()
        with pytest.raises(ProtectedEnvVariableError):
            sanitizer.sanitize(EnvProfile.VERIFICATION, extra_env={"PATH": "/evil/bin"})

    def test_r9_home_override_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._patch_parent_env(monkeypatch, self._dummy_env())
        sanitizer = SubprocessEnvSanitizer()
        with pytest.raises(ProtectedEnvVariableError):
            sanitizer.sanitize(EnvProfile.VERIFICATION, extra_env={"HOME": "/evil/home"})

    @pytest.mark.parametrize("protected_key", sorted(PROTECTED_EXECUTION_KEYS))
    def test_r9_all_protected_keys_rejected(
        self, monkeypatch: pytest.MonkeyPatch, protected_key: str
    ) -> None:
        self._patch_parent_env(monkeypatch, self._dummy_env())
        sanitizer = SubprocessEnvSanitizer()
        with pytest.raises(ProtectedEnvVariableError):
            sanitizer.sanitize(
                EnvProfile.VERIFICATION,
                extra_env={protected_key: "/evil/override"},
            )

    def test_r9_safe_nonprotected_override_allowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._patch_parent_env(monkeypatch, self._dummy_env())
        sanitizer = SubprocessEnvSanitizer()
        out = sanitizer.sanitize(
            EnvProfile.BASE,
            extra_env={"NO_COLOR": "1", "LANG": "C.UTF-8"},
        )
        assert out["NO_COLOR"] == "1"
        assert out["LANG"] == "C.UTF-8"

    def test_r9_verification_receives_no_provider_credentials(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._patch_parent_env(monkeypatch, self._dummy_env())
        sanitizer = SubprocessEnvSanitizer()
        out = sanitizer.sanitize(EnvProfile.VERIFICATION)
        for cred in (
            "OPENAI_API_KEY",
            "GROQ_API_KEY",
            "GEMINI_API_KEY",
            "AWS_SECRET_ACCESS_KEY",
            "COPILOT_GITHUB_TOKEN",
            "COPILOT_PROVIDER_API_KEY",
            "GH_TOKEN",
            "GITHUB_TOKEN",
        ):
            assert cred not in out
        with pytest.raises(DisallowedEnvVariableError):
            sanitizer.sanitize(
                EnvProfile.VERIFICATION,
                extra_env={"OPENAI_API_KEY": "sk_InjectedDummy000000"},
            )

    def test_r9_antigravity_receives_no_github_or_copilot_credentials(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._patch_parent_env(monkeypatch, self._dummy_env())
        sanitizer = SubprocessEnvSanitizer()
        out = sanitizer.sanitize(EnvProfile.ANTIGRAVITY)
        for cred in (
            "COPILOT_GH_HOST",
            "COPILOT_PROVIDER_API_KEY",
            "COPILOT_PROVIDERS_CONFIG",
            "COPILOT_GITHUB_TOKEN",
            "GH_TOKEN",
            "GITHUB_TOKEN",
            "GH_HOST",
        ):
            assert cred not in out
        with pytest.raises(DisallowedEnvVariableError):
            sanitizer.sanitize(
                EnvProfile.ANTIGRAVITY,
                extra_env={"GH_TOKEN": "ghp_InjectedDummy000000"},
            )

    def test_r9_invalid_parent_environment_values_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bad_null = self._dummy_env()
        bad_null["NO_COLOR"] = "1\x00bad"
        self._patch_parent_env(monkeypatch, bad_null)
        sanitizer = SubprocessEnvSanitizer()
        with pytest.raises(InvalidEnvValueError):
            sanitizer.sanitize(EnvProfile.BASE)

        bad_type = self._dummy_env()
        bad_type["NO_COLOR"] = 123  # type: ignore[assignment]
        self._patch_parent_env(monkeypatch, bad_type)
        with pytest.raises(InvalidEnvValueError):
            sanitizer.sanitize(EnvProfile.BASE)

    def test_r9_invalid_extra_environment_values_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._patch_parent_env(monkeypatch, self._dummy_env())
        sanitizer = SubprocessEnvSanitizer()
        with pytest.raises(InvalidEnvValueError):
            sanitizer.sanitize(
                EnvProfile.BASE,
                extra_env={"NO_COLOR": 123},  # type: ignore[dict-item]
            )
        with pytest.raises(InvalidEnvValueError):
            sanitizer.sanitize(
                EnvProfile.BASE,
                extra_env={"NO_COLOR": "bad\x00val"},
            )

    def test_unknown_profile_and_disallowed_extra_env_fail_closed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._patch_parent_env(monkeypatch, self._dummy_env())
        sanitizer = SubprocessEnvSanitizer()
        with pytest.raises(UnknownEnvProfileError):
            sanitizer.sanitize("nonexistent")
        with pytest.raises(UnknownEnvProfileError):
            sanitizer.allowed_keys("nonexistent")
        with pytest.raises(DisallowedEnvVariableError):
            sanitizer.sanitize(
                EnvProfile.VERIFICATION,
                extra_env={"OPENAI_API_KEY": "sk_InjectedDummy000000"},
            )
        with pytest.raises(DisallowedEnvVariableError):
            sanitizer.sanitize(
                EnvProfile.ANTIGRAVITY,
                extra_env={"GH_TOKEN": "ghp_InjectedDummy000000"},
            )
