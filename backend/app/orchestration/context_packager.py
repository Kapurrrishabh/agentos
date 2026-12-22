"""Compact, checksummed, token-bounded task packages for senior coding agents."""

from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, ConfigDict, Field


def _estimate_tokens(text: str) -> int:
    """Conservative upper bound: UTF-8 bytes plus 10%, as for worker prompts."""
    return (len(text.encode("utf-8")) * 11 + 9) // 10


_TRUNCATED = "\n...[truncated]"
_HEADING_TOKENS = 24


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
        # Leave room for the section headings that render() adds.
        remaining = max(64, token_budget - _HEADING_TOKENS * len(sections))
        packed: dict[str, str] = {}
        truncated: list[str] = []

        ordered_keys = [k for k in self.SECTION_PRIORITY if k in sections]
        ordered_keys.extend(k for k in sections if k not in ordered_keys)

        for key in ordered_keys:
            raw = (sections.get(key) or "").strip()
            if not raw:
                continue
            if remaining <= 0:
                truncated.append(key)
                continue
            cost = _estimate_tokens(raw)
            if cost <= remaining:
                packed[key] = raw
                remaining -= cost
                continue
            truncated.append(key)
            room = max(0, remaining * 10 // 11 - len(_TRUNCATED))
            cut = raw.encode("utf-8")[:room].decode("utf-8", errors="ignore").rstrip()
            if cut:
                packed[key] = cut + _TRUNCATED
            remaining = 0

        canonical = json.dumps(packed, sort_keys=True, ensure_ascii=False)
        checksum = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        total_tokens = _estimate_tokens(
            "\n\n".join(f"### {key}\n{value}" for key, value in packed.items())
        )
        return SeniorContextPackage(
            checksum=checksum,
            estimated_tokens=total_tokens,
            token_budget=token_budget,
            truncated_sections=truncated,
            provenance=dict(provenance or {}),
            sections=packed,
        )
