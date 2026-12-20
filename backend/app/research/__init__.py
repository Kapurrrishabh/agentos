"""AgentOS Web Search, SSRF-Safe Browser Retrieval, and ResearchEngine."""

from app.research.browser import (
    PageRetriever,
    UnsafeURLError,
    detect_prompt_injections,
    extract_html_content,
    validate_safe_url,
)
from app.research.engine import ResearchEngine, decompose_objective, register_research_tools
from app.research.schemas import (
    PageRetrievalResult,
    ResearchBrief,
    ResearchClaim,
    ResearchType,
    SearchQuery,
    SearchResponse,
    SearchResult,
    SourceDisagreement,
)
from app.research.search import (
    BraveSearchProvider,
    ExaSearchProvider,
    SearchProviderRegistry,
    TavilySearchProvider,
    WebSearchProvider,
    WebSearchService,
    canonicalize_url,
)

__all__ = [
    "BraveSearchProvider",
    "ExaSearchProvider",
    "PageRetrievalResult",
    "PageRetriever",
    "ResearchBrief",
    "ResearchClaim",
    "ResearchEngine",
    "ResearchType",
    "SearchProviderRegistry",
    "SearchQuery",
    "SearchResponse",
    "SearchResult",
    "SourceDisagreement",
    "TavilySearchProvider",
    "UnsafeURLError",
    "WebSearchProvider",
    "WebSearchService",
    "canonicalize_url",
    "decompose_objective",
    "detect_prompt_injections",
    "extract_html_content",
    "register_research_tools",
    "validate_safe_url",
]
