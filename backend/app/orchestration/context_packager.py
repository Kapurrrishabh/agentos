"""Compact, checksummed, token-bounded task packages for senior coding agents."""

from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, ConfigDict, Field


def _estimate_tokens(text: str) -> int:
    return max(0, (len(text) + 3) // 4)


class SeniorContextPackage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checksum: str
    estimated_tokens: int
    token_budget: int
    truncated_sections: list[str] = Field(default_factory=list)
    provenance: dict[str, str] = Field(default_factory=dict)
    sections: dict[str, str] = Field(default_factory=dict)

    def render(self) -> str:
        parts = [f"### {key}\n{val}" for key, val in self.sections.items() if val]
        return "\n\n".join(parts)


class SeniorContextPackager:
    """Packs high-signal context strictly within `token_budget` (never dumps full repos)."""

    SECTION_PRIORITY: tuple[str, ...] = (
        "task_spec",
        "acceptance_criteria",
        "memory_rules",
        "architecture",
        "graph_relationships",
        "diffs",
        "test_results",
        "research_brief",
        "worker_findings",
        "selected_files",
        "uncertainties",
    )

    def package(
        self,
        sections: dict[str, str],
        *,
        token_budget: int = 2500,
        provenance: dict[str, str] | None = None,
    ) -> SeniorContextPackage:
        remaining_chars = max(256, token_budget * 4)
        packed: dict[str, str] = {}
        truncated: list[str] = []

        ordered_keys = [k for k in self.SECTION_PRIORITY if k in sections]
        ordered_keys.extend(k for k in sections if k not in ordered_keys)

        for key in ordered_keys:
            raw = (sections.get(key) or "").strip()
            if not raw:
                continue
            if remaining_chars <= 0:
                truncated.append(key)
                continue
            if len(raw) <= remaining_chars:
                packed[key] = raw
                remaining_chars -= len(raw)
            else:
                packed[key] = raw[:remaining_chars].rstrip() + "\n...[truncated]"
                remaining_chars = 0
                truncated.append(key)

        canonical = json.dumps(packed, sort_keys=True, ensure_ascii=False)
        checksum = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        total_tokens = _estimate_tokens("\n\n".join(packed.values()))
        return SeniorContextPackage(
            checksum=checksum,
            estimated_tokens=total_tokens,
            token_budget=token_budget,
            truncated_sections=truncated,
            provenance=dict(provenance or {}),
            sections=packed,
        )
