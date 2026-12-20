# Research Engine

`ResearchEngine` (`backend/app/research/engine.py`) executes a bounded, evidence-preserving workflow across 7 `ResearchType` modes (`technical`, `architecture_comparison`, `documentation`, `academic`, `market`, `product`, `general_factual`):

1. Decompose objective into focused subquestions (`decompose_objective()`).
2. Execute bounded queries via `WebSearchService`.
3. Deduplicate canonical URLs across providers.
4. Retrieve top pages via SSRF-hardened `PageRetriever`.
5. Record `ResearchClaim` entries distinguishing `page_extracted` vs `snippet_only` and `published_at` vs `retrieved_at`.
6. Flag weak/outdated sources (snippet-only or missing publication date) and prompt-injection warnings.
7. Detect conflicting polarity statements across sources (`SourceDisagreement`).
8. Produce a compact `ResearchBrief` with synthesis, uncertainties, and limitations (never invents URLs or claims unread pages were read).
