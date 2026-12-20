"""Pluggable web search providers (Tavily, Brave Search, Exa) + WebSearchService."""

from __future__ import annotations

import hashlib
import json
import time
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx

from app.credentials.manager import CredentialManager
from app.research.schemas import SearchQuery, SearchResponse, SearchResult
from app.tools.schemas import ToolCostClass

_TRACKING_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "ref",
        "fbclid",
        "gclid",
    }
)


def canonicalize_url(raw_url: str) -> str:
    """Normalize URL for duplicate removal (strip fragment, tracking params, trailing slash)."""
    parsed = urlparse(raw_url.strip())
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"
    clean_qs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS
    ]
    clean_qs.sort()
    return urlunparse((scheme, netloc, path, "", urlencode(clean_qs), ""))


def _extract_domain(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


class WebSearchProvider(ABC):
    provider_type: str
    cost_class: ToolCostClass = ToolCostClass.UNKNOWN

    @abstractmethod
    async def search(self, query: SearchQuery) -> list[SearchResult]:
        raise NotImplementedError

    async def close(self) -> None:
        return None


def _resolve_search_key(
    provider_type: str,
    api_key: str | None,
    credential_manager: CredentialManager | None,
    env_var: str,
) -> str | None:
    if api_key is not None:
        return api_key
    if credential_manager is not None:
        secret, _ = credential_manager.retrieve_credential(
            provider_type,
            authorized_provider=provider_type,
            env_var=env_var,
        )
        return secret
    import os

    return os.environ.get(env_var)


class TavilySearchProvider(WebSearchProvider):
    """Tavily REST Search API (`POST https://api.tavily.com/search`)."""

    provider_type = "tavily"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        credential_manager: CredentialManager | None = None,
        http_client: httpx.AsyncClient | None = None,
        cost_class: ToolCostClass = ToolCostClass.UNKNOWN,
    ) -> None:
        self._api_key = _resolve_search_key("tavily", api_key, credential_manager, "TAVILY_API_KEY")
        self._client = http_client
        self._owns_client = http_client is None
        self.cost_class = cost_class

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20.0)
        return self._client

    async def search(self, query: SearchQuery) -> list[SearchResult]:
        if not self._api_key:
            raise RuntimeError("Tavily API key is not configured.")
        payload: dict[str, object] = {
            "query": query.query,
            "search_depth": "advanced" if query.search_depth == "deep" else "basic",
            "max_results": query.max_results,
        }
        if query.include_domains:
            payload["include_domains"] = query.include_domains
        if query.exclude_domains:
            payload["exclude_domains"] = query.exclude_domains
        resp = await self._get_client().post(
            "https://api.tavily.com/search",
            headers={"Authorization": f"Bearer {self._api_key}"},
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
        now = datetime.now(UTC)
        results: list[SearchResult] = []
        for idx, item in enumerate(data.get("results", []), start=1):
            url = str(item.get("url", "")).strip()
            if not url:
                continue
            results.append(
                SearchResult(
                    url=url,
                    canonical_url=canonicalize_url(url),
                    title=str(item.get("title", "")).strip() or url,
                    snippet=str(item.get("content", "")).strip(),
                    provider=self.provider_type,
                    rank=idx,
                    published_at=item.get("published_date"),
                    retrieved_at=now,
                    domain=_extract_domain(url),
                    language=query.language,
                    metadata={"score": item.get("score")},
                )
            )
        return results

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()


class BraveSearchProvider(WebSearchProvider):
    """Brave Web Search REST API (`GET https://api.search.brave.com/res/v1/web/search`)."""

    provider_type = "brave_search"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        credential_manager: CredentialManager | None = None,
        http_client: httpx.AsyncClient | None = None,
        cost_class: ToolCostClass = ToolCostClass.UNKNOWN,
    ) -> None:
        self._api_key = _resolve_search_key(
            "brave_search", api_key, credential_manager, "BRAVE_API_KEY"
        )
        self._client = http_client
        self._owns_client = http_client is None
        self.cost_class = cost_class

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20.0)
        return self._client

    async def search(self, query: SearchQuery) -> list[SearchResult]:
        if not self._api_key:
            raise RuntimeError("Brave Search API key is not configured.")
        params: dict[str, object] = {"q": query.query, "count": query.max_results}
        if query.language:
            params["search_lang"] = query.language
        resp = await self._get_client().get(
            "https://api.search.brave.com/res/v1/web/search",
            headers={"X-Subscription-Token": self._api_key, "Accept": "application/json"},
            params=params,
        )
        resp.raise_for_status()
        data = resp.json()
        now = datetime.now(UTC)
        items = data.get("web", {}).get("results", [])
        results: list[SearchResult] = []
        for idx, item in enumerate(items, start=1):
            url = str(item.get("url", "")).strip()
            if not url:
                continue
            results.append(
                SearchResult(
                    url=url,
                    canonical_url=canonicalize_url(url),
                    title=str(item.get("title", "")).strip() or url,
                    snippet=str(item.get("description", "")).strip(),
                    provider=self.provider_type,
                    rank=idx,
                    published_at=item.get("age") or item.get("page_age"),
                    retrieved_at=now,
                    domain=_extract_domain(url),
                    language=query.language,
                    metadata={"extra_snippets": item.get("extra_snippets", [])},
                )
            )
        return results

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()


class ExaSearchProvider(WebSearchProvider):
    """Exa Search REST API (`POST https://api.exa.ai/search`)."""

    provider_type = "exa"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        credential_manager: CredentialManager | None = None,
        http_client: httpx.AsyncClient | None = None,
        cost_class: ToolCostClass = ToolCostClass.UNKNOWN,
    ) -> None:
        self._api_key = _resolve_search_key("exa", api_key, credential_manager, "EXA_API_KEY")
        self._client = http_client
        self._owns_client = http_client is None
        self.cost_class = cost_class

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20.0)
        return self._client

    async def search(self, query: SearchQuery) -> list[SearchResult]:
        if not self._api_key:
            raise RuntimeError("Exa API key is not configured.")
        payload: dict[str, object] = {
            "query": query.query,
            "numResults": query.max_results,
            "type": "auto",
            "contents": {"text": {"maxCharacters": 800}},
        }
        if query.include_domains:
            payload["includeDomains"] = query.include_domains
        if query.exclude_domains:
            payload["excludeDomains"] = query.exclude_domains
        if query.published_after:
            payload["startPublishedDate"] = query.published_after
        resp = await self._get_client().post(
            "https://api.exa.ai/search",
            headers={"x-api-key": self._api_key, "Content-Type": "application/json"},
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
        now = datetime.now(UTC)
        results: list[SearchResult] = []
        for idx, item in enumerate(data.get("results", []), start=1):
            url = str(item.get("url", "")).strip()
            if not url:
                continue
            results.append(
                SearchResult(
                    url=url,
                    canonical_url=canonicalize_url(url),
                    title=str(item.get("title", "")).strip() or url,
                    snippet=str(item.get("text", "")).strip()[:500],
                    provider=self.provider_type,
                    rank=idx,
                    published_at=item.get("publishedDate"),
                    retrieved_at=now,
                    domain=_extract_domain(url),
                    language=query.language,
                    metadata={"author": item.get("author"), "score": item.get("score")},
                )
            )
        return results

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()


class SearchProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, WebSearchProvider] = {}

    def register(self, provider: WebSearchProvider) -> None:
        self._providers[provider.provider_type.lower()] = provider

    def get(self, provider_type: str) -> WebSearchProvider | None:
        return self._providers.get(provider_type.lower())

    def list_all(self) -> list[WebSearchProvider]:
        return list(self._providers.values())


class WebSearchService:
    """Normalizes, deduplicates, caches, and cost-gates multi-provider web search."""

    def __init__(
        self,
        registry: SearchProviderRegistry,
        *,
        cache_ttl_seconds: int = 300,
    ) -> None:
        self.registry = registry
        self.cache_ttl_seconds = max(0, cache_ttl_seconds)
        self._cache: dict[str, tuple[float, SearchResponse]] = {}

    def clear_cache(self) -> None:
        self._cache.clear()

    def _cache_key(self, query: SearchQuery, providers: list[str], allow_paid: bool) -> str:
        raw = json.dumps(
            {
                "query": query.model_dump(mode="json"),
                "providers": sorted(providers),
                "allow_paid": allow_paid,
            },
            sort_keys=True,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    async def search(
        self,
        query: SearchQuery,
        *,
        provider_names: list[str] | None = None,
        allow_paid: bool = False,
    ) -> SearchResponse:
        targets = (
            [p for p in (self.registry.get(n) for n in provider_names) if p is not None]
            if provider_names
            else self.registry.list_all()
        )
        cache_k = self._cache_key(query, [p.provider_type for p in targets], allow_paid)
        if self.cache_ttl_seconds > 0 and cache_k in self._cache:
            exp, cached = self._cache[cache_k]
            if time.monotonic() < exp:
                return cached.model_copy(update={"cache_hit": True})
            del self._cache[cache_k]

        collected: list[SearchResult] = []
        used: list[str] = []
        errors: dict[str, str] = {}

        for provider in targets:
            # FREE_ONLY gating: API key alone never implies free; block PAID/UNKNOWN by default.
            if not allow_paid and provider.cost_class in {
                ToolCostClass.PAID_METERED,
                ToolCostClass.UNKNOWN,
            }:
                errors[provider.provider_type] = (
                    f"Blocked under FREE_ONLY: cost_class='{provider.cost_class.value}'."
                )
                continue
            try:
                batch = await provider.search(query)
                used.append(provider.provider_type)
                collected.extend(batch)
            except Exception as exc:
                errors[provider.provider_type] = f"{type(exc).__name__}: {exc}"

        # Domain filtering + canonical URL deduplication.
        seen_urls: set[str] = set()
        deduped: list[SearchResult] = []
        duplicates_removed = 0
        inc = {d.lower() for d in query.include_domains}
        exc = {d.lower() for d in query.exclude_domains}
        for item in sorted(collected, key=lambda r: (r.rank, r.provider)):
            if inc and not any(item.domain == d or item.domain.endswith(f".{d}") for d in inc):
                continue
            if exc and any(item.domain == d or item.domain.endswith(f".{d}") for d in exc):
                continue
            if item.canonical_url in seen_urls:
                duplicates_removed += 1
                continue
            seen_urls.add(item.canonical_url)
            deduped.append(item)

        final = [
            r.model_copy(update={"rank": i})
            for i, r in enumerate(deduped[: query.max_results], start=1)
        ]
        response = SearchResponse(
            query=query.query,
            results=final,
            providers_used=used,
            cache_hit=False,
            duplicates_removed=duplicates_removed,
            errors=errors,
        )
        if self.cache_ttl_seconds > 0 and final:
            self._cache[cache_k] = (time.monotonic() + self.cache_ttl_seconds, response)
        return response
