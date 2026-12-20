# Web Search Providers

`backend/app/research/search.py` defines a common `WebSearchProvider` interface, `SearchProviderRegistry`, and `WebSearchService`:

| Provider | Endpoint | Auth Source (`CredentialManager` + env) | Default Cost Class |
| --- | --- | --- | --- |
| `TavilySearchProvider` | `POST https://api.tavily.com/search` | `tavily` / `TAVILY_API_KEY` | `UNKNOWN` (blocked under `FREE_ONLY` until verified) |
| `BraveSearchProvider` | `GET https://api.search.brave.com/res/v1/web/search` | `brave_search` / `BRAVE_API_KEY` | `UNKNOWN` |
| `ExaSearchProvider` | `POST https://api.exa.ai/search` | `exa` / `EXA_API_KEY` | `UNKNOWN` |

Features: multi-domain include/exclude filtering, canonical URL deduplication (strips fragments and tracking query params), TTL caching, normalized `SearchResult` with `published_at` vs `retrieved_at`, and explicit `FREE_ONLY` cost gating (an API key alone never implies free usage).
