"""Targeted context packet builder with file-hash caching, repo summaries, and dedup."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.core.pictures import PICTURE_TOKENS
from app.inference.schemas.request import ChatMessage, ToolDefinition
from app.security.file_policy import FileOperation, FilePolicyConfig, SafeFilePolicy
from app.security.redaction import SecretRedactor

# Role markers and separators a chat template adds around each message.
MESSAGE_OVERHEAD_TOKENS = 8
# Tokens for each byte. Real requests with code needed 0.27 to 0.33 (measured on 23 December 2026
# with Groq, Gemini and Cloudflare). Counting the worst case of 1.1 left free models with a quarter
# of the code that fits into a request.
USUAL_TOKENS_PER_BYTE = 0.4


class ContextPacket(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_description: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    relevant_files: list[dict[str, str]] = Field(default_factory=list)
    relevant_functions: list[str] = Field(default_factory=list)
    architecture_constraints: list[str] = Field(default_factory=list)
    api_contracts: list[str] = Field(default_factory=list)
    allowed_paths: list[str] = Field(default_factory=list)
    verification_commands: list[str] = Field(default_factory=list)
    diff_excerpt: str | None = None
    repository_summary: str | None = None
    packet_hash: str = ""


class ContextManager:
    def __init__(
        self,
        *,
        max_file_chars: int = 4000,
        max_diff_chars: int = 4000,
        redactor: SecretRedactor | None = None,
        tokens_per_byte: float | None = None,
    ) -> None:
        # Only for models at senior level, where the provider's own count is known.
        self.tokens_per_byte = tokens_per_byte
        self.max_file_chars = max_file_chars
        self.max_diff_chars = max_diff_chars
        self.redactor = redactor or SecretRedactor()
        self.file_policy = SafeFilePolicy()
        self._file_hash_cache: dict[str, tuple[str, str]] = {}  # path -> (sha256, excerpt)
        self._repo_summary_cache: dict[str, tuple[str, str]] = {}  # root -> (sig, summary)
        self._seen_request_hashes: set[str] = set()

    @staticmethod
    def _sha256(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def invalidate_file(self, path: str | Path) -> None:
        self._file_hash_cache.pop(str(Path(path).resolve()), None)

    def invalidate_repository(self, root: str | Path) -> None:
        self._repo_summary_cache.pop(str(Path(root).resolve()), None)

    def get_file_excerpt(
        self,
        file_path: str | Path,
        *,
        project_root: str | Path,
    ) -> dict[str, str]:
        """Read a file for a model. The rules depend on its place below ``project_root``."""
        root = Path(project_root).resolve()
        decision = self.file_policy.evaluate(
            root,
            file_path,
            FileOperation.READ,
            FilePolicyConfig(),
        )
        if not decision.allowed or decision.resolved_path is None:
            raise PermissionError(
                f"ContextManager read denied ({decision.reason_code}): {decision.reason}"
            )
        resolved = Path(decision.resolved_path)
        content = resolved.read_text(encoding="utf-8", errors="replace")
        safe_content = self.redactor.redact_text(content)
        digest = self._sha256(safe_content)
        cached = self._file_hash_cache.get(str(resolved))
        if cached is not None and cached[0] == digest:
            return {"path": str(resolved), "sha256": digest, "excerpt": cached[1], "cached": "true"}

        excerpt = safe_content[: self.max_file_chars]
        if len(safe_content) > self.max_file_chars:
            excerpt += f"\n... [truncated {len(safe_content) - self.max_file_chars} chars]"
        self._file_hash_cache[str(resolved)] = (digest, excerpt)
        return {"path": str(resolved), "sha256": digest, "excerpt": excerpt, "cached": "false"}

    def get_repository_summary(self, root: str | Path, *, max_entries: int = 40) -> str:
        repo = Path(root).resolve()
        cfg = FilePolicyConfig()
        candidates = [str(p.relative_to(repo)) for p in sorted(repo.rglob("*")) if p.is_file()]
        allowed = self.file_policy.filter_list_entries(repo, candidates, cfg)
        entries = [d.relative_path for d in allowed if d.allowed and d.relative_path][:max_entries]
        sig = self._sha256("\n".join(entries))
        cached = self._repo_summary_cache.get(str(repo))
        if cached is not None and cached[0] == sig:
            return cached[1]
        summary = f"Repository {repo.name} ({len(entries)} indexed files shown):\n" + "\n".join(
            f"- {entry}" for entry in entries
        )
        self._repo_summary_cache[str(repo)] = (sig, summary)
        return summary

    def build_packet(
        self,
        *,
        task_description: str,
        acceptance_criteria: list[str] | None = None,
        project_root: str | Path | None = None,
        relevant_file_paths: list[str | Path] | None = None,
        relevant_functions: list[str] | None = None,
        architecture_constraints: list[str] | None = None,
        api_contracts: list[str] | None = None,
        allowed_paths: list[str] | None = None,
        verification_commands: list[str] | None = None,
        diff_text: str | None = None,
    ) -> ContextPacket:
        """Build a minimal targeted context packet while preserving constraints and criteria."""
        files_payload: list[dict[str, str]] = []
        root_resolved = Path(project_root).resolve() if project_root else None
        for fp in relevant_file_paths or []:
            if root_resolved is None:
                continue
            decision = self.file_policy.evaluate(
                root_resolved,
                fp,
                FileOperation.READ,
                FilePolicyConfig(),
            )
            if not decision.allowed or decision.resolved_path is None:
                continue
            candidate = Path(decision.resolved_path)
            if candidate.is_file():
                files_payload.append(
                    self.get_file_excerpt(candidate, project_root=root_resolved)
                )

        diff_excerpt = None
        if diff_text:
            safe_diff = self.redactor.redact_text(diff_text)
            diff_excerpt = safe_diff[: self.max_diff_chars]
            if len(safe_diff) > self.max_diff_chars:
                diff_excerpt += f"\n... [truncated {len(safe_diff) - self.max_diff_chars} chars]"

        summary = self.get_repository_summary(root_resolved) if root_resolved else None

        packet = ContextPacket(
            task_description=task_description,
            acceptance_criteria=list(acceptance_criteria or []),
            relevant_files=files_payload,
            relevant_functions=list(relevant_functions or []),
            architecture_constraints=list(architecture_constraints or []),
            api_contracts=list(api_contracts or []),
            allowed_paths=list(allowed_paths or []),
            verification_commands=list(verification_commands or []),
            diff_excerpt=diff_excerpt,
            repository_summary=summary,
        )
        hash_payload = packet.model_dump(exclude={"packet_hash"})
        hash_payload["relevant_files"] = [
            {k: v for k, v in item.items() if k != "cached"} for item in files_payload
        ]
        serialized = json.dumps(hash_payload, sort_keys=True)
        packet.packet_hash = self._sha256(serialized)
        return packet

    def is_duplicate_request(self, packet_hash: str) -> bool:
        if packet_hash in self._seen_request_hashes:
            return True
        self._seen_request_hashes.add(packet_hash)
        return False

    def estimate_tokens(self, text: str) -> int:
        """Conservative fallback when the selected model tokenizer is unavailable.

        UTF-8 bytes are treated as a token upper-bound estimate and padded by 10%.
        This deliberately over-rejects some prompts rather than undercounting them.
        """
        byte_count = len(text.encode("utf-8"))
        if self.tokens_per_byte is not None:
            return max(1, math.ceil(byte_count * self.tokens_per_byte))
        return max(1, (byte_count * 11 + 9) // 10)

    def estimate_request_tokens(
        self,
        messages: Sequence[ChatMessage],
        *,
        tools: Sequence[ToolDefinition] = (),
        response_format: dict[str, object] | str | None = None,
    ) -> int:
        """Estimate everything sent to the model: every message, tool schema and format."""
        total = sum(
            self.estimate_tokens(message.content)
            + MESSAGE_OVERHEAD_TOKENS
            + PICTURE_TOKENS * len(message.pictures)
            for message in messages
        )
        for tool in tools:
            total += self.estimate_tokens(tool.model_dump_json())
        if isinstance(response_format, dict):
            total += self.estimate_tokens(json.dumps(response_format))
        return total
