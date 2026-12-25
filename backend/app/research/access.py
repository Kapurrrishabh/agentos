"""Sources for a research step: pages the person named, and search if it was allowed as free.

AgentOS decides what is asked and opened. The search text is what the person typed, never text
from the project, and a page is only opened if the person named it or a search returned it. A
model never chooses an address, so it cannot send anything out that way. Whatever comes back is
untrusted: it is quarantined here and marked as data for every reader.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.resources import AdaptiveResourceManager, ExecutionCategory
from app.core.switched_off import is_off
from app.credentials.manager import CredentialManager
from app.inference.free_models import approved_models
from app.observability.logger import log_event
from app.research.browser import PageRetriever
from app.research.browsing import BrowsingRetriever
from app.research.engine import ResearchEngine
from app.research.schemas import ResearchType
from app.research.search import (
    BraveSearchProvider,
    ExaSearchProvider,
    SearchProviderRegistry,
    TavilySearchProvider,
    WebSearchProvider,
    WebSearchService,
)
from app.tools.schemas import ToolCostClass

SEARCH_PROVIDERS: dict[str, type[WebSearchProvider]] = {
    "tavily": TavilySearchProvider,
    "brave_search": BraveSearchProvider,
    "exa": ExaSearchProvider,
}
# The name under which the search of a provider is approved, like a model.
SEARCH = "search"
_URL = re.compile(r"https?://[^\s<>\"'`)\]]+")
MAX_PAGES = 3
MAX_PAGE_CHARS = 5000


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    title: str = ""
    text: str = ""
    found_by: str


class Sources(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[Source] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)

    def urls(self) -> list[str]:
        return [item.url for item in self.items]


class ResearchAccess:
    def __init__(
        self,
        db: Session,
        *,
        resources: AdaptiveResourceManager | None = None,
        retriever: PageRetriever | None = None,
        credentials: CredentialManager | None = None,
    ) -> None:
        self.db = db
        self.resources = resources or AdaptiveResourceManager()
        self.retriever = retriever or BrowsingRetriever(self.resources)
        self.credentials = credentials or CredentialManager(db)

    def allowed_searches(self) -> list[str]:
        approved = approved_models(self.db)
        return [
            name
            for name in SEARCH_PROVIDERS
            if (name, SEARCH) in approved and not is_off(self.db, name)
        ]

    async def gather(self, question: str, *, project_id: str) -> Sources:
        """Read the pages the person named, and search the web if a provider is allowed."""
        found = Sources()
        try:
            urls = [url.rstrip(".,;:!?") for url in _URL.findall(question)]
            for url in list(dict.fromkeys(urls))[:MAX_PAGES]:
                await self._read(url, project_id, found)
            names = self.allowed_searches()
            if names:
                await self._search(names, question, project_id, found)
            elif not urls:
                found.problems.append(
                    "No web search is set up, so only the project's own files were read. "
                    "Name a page in your question, or allow a search: "
                    "agentos models allow-search tavily"
                )
        finally:
            await self.retriever.close()
        return found

    async def _read(self, url: str, project_id: str, found: Sources) -> None:
        _decision, lease = await self.resources.lease_when_free(
            ExecutionCategory.BROWSER_SEARCH, provider_type="web", project_id=project_id
        )
        if lease is None:
            found.problems.append(f"{url} was not read: no free slot.")
            return
        with lease:
            try:
                page = await self.retriever.fetch(url)
            except Exception as exc:  # A page that cannot be read is said, not hidden.
                found.problems.append(f"{url} could not be read: {exc}")
                return
        if page.http_status != 200 or not page.extracted_text.strip():
            found.problems.append(f"{url} gave no text (status {page.http_status}).")
            return
        text = page.extracted_text[:MAX_PAGE_CHARS]
        found.items.append(Source(url=page.final_url, title=page.title, text=text, found_by="you"))

    async def _search(
        self, names: list[str], question: str, project_id: str, found: Sources
    ) -> None:
        registry = SearchProviderRegistry()
        for name in names:
            # Approved by a person for the free plan, like a hosted model.
            registry.register(
                SEARCH_PROVIDERS[name](  # type: ignore[call-arg]
                    credential_manager=self.credentials, cost_class=ToolCostClass.FREE_QUOTA
                )
            )
        engine = ResearchEngine(WebSearchService(registry), self.retriever)
        _decision, lease = await self.resources.lease_when_free(
            ExecutionCategory.BROWSER_SEARCH, provider_type="search", project_id=project_id
        )
        if lease is None:
            found.problems.append("The web was not searched: no free slot.")
            return
        with lease:
            brief = await engine.research(
                _URL.sub("", question).strip(), research_type=ResearchType.TECHNICAL
            )
        read = {page.final_url: page for page in brief.pages_retrieved}
        known = set(found.urls())
        for item in brief.sources:
            if item.url in known:
                continue
            page = read.get(item.url)
            text = page.extracted_text[:MAX_PAGE_CHARS] if page is not None else item.snippet
            found.items.append(
                Source(url=item.url, title=item.title, text=text, found_by=item.provider)
            )
        found.problems.extend(brief.limitations)
        log_event(
            "web_searched",
            component="research",
            fields={"providers": ",".join(names), "sources": len(brief.sources)},
        )
