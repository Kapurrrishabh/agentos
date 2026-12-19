"""Targeted context packet builder with file-hash caching, repo summaries, and dedup."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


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
    def __init__(self, *, max_file_chars: int = 4000, max_diff_chars: int = 4000) -> None:
        self.max_file_chars = max_file_chars
        self.max_diff_chars = max_diff_chars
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

    def get_file_excerpt(self, file_path: str | Path) -> dict[str, str]:
        resolved = Path(file_path).resolve()
        content = resolved.read_text(encoding="utf-8", errors="replace")
        digest = self._sha256(content)
        cached = self._file_hash_cache.get(str(resolved))
        if cached is not None and cached[0] == digest:
            return {"path": str(resolved), "sha256": digest, "excerpt": cached[1], "cached": "true"}

        excerpt = content[: self.max_file_chars]
        if len(content) > self.max_file_chars:
            excerpt += f"\n... [truncated {len(content) - self.max_file_chars} chars]"
        self._file_hash_cache[str(resolved)] = (digest, excerpt)
        return {"path": str(resolved), "sha256": digest, "excerpt": excerpt, "cached": "false"}

    def get_repository_summary(self, root: str | Path, *, max_entries: int = 40) -> str:
        repo = Path(root).resolve()
        entries = sorted(
            str(p.relative_to(repo))
            for p in repo.rglob("*")
            if ".git" not in p.parts
            and "__pycache__" not in p.parts
            and ".venv" not in p.parts
            and p.is_file()
        )[:max_entries]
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
            candidate = Path(fp)
            if not candidate.is_absolute() and root_resolved is not None:
                candidate = (root_resolved / candidate).resolve()
            else:
                candidate = candidate.resolve()
            if root_resolved is not None and not candidate.is_relative_to(root_resolved):
                continue
            if candidate.is_file():
                files_payload.append(self.get_file_excerpt(candidate))

        diff_excerpt = None
        if diff_text:
            diff_excerpt = diff_text[: self.max_diff_chars]
            if len(diff_text) > self.max_diff_chars:
                diff_excerpt += f"\n... [truncated {len(diff_text) - self.max_diff_chars} chars]"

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
        return max(1, len(text) // 4)
