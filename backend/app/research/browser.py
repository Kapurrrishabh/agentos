"""SSRF-hardened webpage retriever with HTML extraction, dedup, cache, and injection guards."""

from __future__ import annotations

import hashlib
import ipaddress
import re
import socket
import time
from collections.abc import Callable
from datetime import UTC, datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx

from app.research.schemas import PageRetrievalResult

ALLOWED_CONTENT_TYPES = ("text/html", "text/plain", "application/xhtml+xml", "text/markdown")

_BLOCKED_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "metadata.google.internal"})

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_instructions",
        re.compile(r"ignore\s+(all\s+|any\s+)?(previous|prior|above)\s+instructions", re.I),
    ),
    ("system_prompt_override", re.compile(r"\b(system\s+prompt|developer\s+message)\b", re.I)),
    (
        "shell_execution_attempt",
        re.compile(r"\b(execute|run)\s+(shell|bash|rm\s+-rf|sudo)\b", re.I),
    ),
    ("secret_exfiltration", re.compile(r"\b(exfiltrate|reveal\s+api\s+key|print\s+env)\b", re.I)),
)


class UnsafeURLError(ValueError):
    """Raised when a URL violates SSRF, scheme, or private-network protections."""


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_safe_url(
    url: str,
    *,
    resolver: Callable[[str], list[str]] | None = None,
) -> None:
    """Validate that URL is http(s) and does not resolve to localhost/private/link-local IPs."""
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        raise UnsafeURLError(f"Unsupported URL scheme '{parsed.scheme}'; only http/https allowed.")
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise UnsafeURLError("URL hostname is missing.")
    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(".local"):
        raise UnsafeURLError(f"Blocked internal hostname '{hostname}'.")

    # Direct IP literal check.
    try:
        ip_lit = ipaddress.ip_address(hostname)
    except ValueError:
        ip_lit = None
    if ip_lit is not None and _is_forbidden_ip(ip_lit):
        raise UnsafeURLError(f"Blocked non-public IP address '{hostname}'.")

    if ip_lit is None:
        try:
            if resolver is not None:
                ips = resolver(hostname)
            else:
                infos = socket.getaddrinfo(hostname, None)
                ips = [str(info[4][0]) for info in infos]
        except OSError as exc:
            raise UnsafeURLError(f"DNS resolution failed for '{hostname}': {exc}") from None
        for ip_str in ips:
            try:
                ip_obj = ipaddress.ip_address(ip_str)
            except ValueError:
                continue
            if _is_forbidden_ip(ip_obj):
                raise UnsafeURLError(
                    f"Hostname '{hostname}' resolves to forbidden IP '{ip_str}'."
                )


def detect_prompt_injections(text: str) -> list[str]:
    flags: list[str] = []
    for label, pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            flags.append(label)
    return flags


class _ArticleExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.author: str | None = None
        self.published_at: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        if low in {"script", "style", "noscript", "nav", "footer", "svg"}:
            self._skip_depth += 1
            return
        if low == "title":
            self._in_title = True
            return
        if low == "meta":
            attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
            key = (attr_map.get("name") or attr_map.get("property") or "").lower()
            content = attr_map.get("content", "")
            if content:
                if key in {"author", "article:author"} and not self.author:
                    self.author = content
                elif (
                    key in {"article:published_time", "date", "pubdate", "dc.date"}
                    and not self.published_at
                ):
                    self.published_at = content

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in {"script", "style", "noscript", "nav", "footer", "svg"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif low == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        stripped = " ".join(data.split())
        if not stripped:
            return
        if self._in_title:
            self.title_parts.append(stripped)
        elif self._skip_depth == 0:
            self.text_parts.append(stripped)


def extract_html_content(html: str) -> tuple[str, str, str | None, str | None]:
    parser = _ArticleExtractor()
    parser.feed(html)
    title = " ".join(parser.title_parts).strip()
    text = "\n".join(parser.text_parts).strip()
    return title, text, parser.author, parser.published_at


class PageRetriever:
    """Fetches public webpages safely with SSRF checks, redirect validation, dedup, and cache."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
        resolver: Callable[[str], list[str]] | None = None,
        max_bytes: int = 200_000,
        max_redirects: int = 5,
        cache_ttl_seconds: int = 300,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._client = http_client
        self._owns_client = http_client is None
        self._resolver = resolver
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.cache_ttl_seconds = max(0, cache_ttl_seconds)
        self.timeout_seconds = timeout_seconds
        self._cache: dict[str, tuple[float, PageRetrievalResult]] = {}
        self._hash_to_url: dict[str, str] = {}

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout_seconds, follow_redirects=False)
        return self._client

    def clear_cache(self) -> None:
        self._cache.clear()
        self._hash_to_url.clear()

    async def fetch(self, url: str) -> PageRetrievalResult:
        if self.cache_ttl_seconds > 0 and url in self._cache:
            exp, stored = self._cache[url]
            if time.monotonic() < exp:
                return stored.model_copy(update={"cached": True})
            del self._cache[url]

        current = url.strip()
        client = self._get_client()
        for _hop in range(self.max_redirects + 1):
            validate_safe_url(current, resolver=self._resolver)
            resp = await client.get(current, follow_redirects=False, timeout=self.timeout_seconds)
            if resp.status_code in {301, 302, 303, 307, 308}:
                loc = resp.headers.get("location")
                if not loc:
                    break
                current = urljoin(current, loc)
                continue

            ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype and not any(ctype.startswith(allowed) for allowed in ALLOWED_CONTENT_TYPES):
                raise ValueError(f"Unsupported content-type '{ctype}'.")

            raw_bytes = resp.content
            truncated = len(raw_bytes) > self.max_bytes
            if truncated:
                raw_bytes = raw_bytes[: self.max_bytes]
            decoded = raw_bytes.decode(resp.encoding or "utf-8", errors="replace")

            if ctype in {"text/html", "application/xhtml+xml"} or "<html" in decoded.lower()[:200]:
                title, text, author, published_at = extract_html_content(decoded)
            else:
                title, text, author, published_at = "", decoded.strip(), None, None

            content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
            duplicate_of = self._hash_to_url.get(content_hash)
            if duplicate_of is None:
                self._hash_to_url[content_hash] = current
            elif duplicate_of == current:
                duplicate_of = None

            flags = detect_prompt_injections(text)
            result = PageRetrievalResult(
                requested_url=url,
                final_url=current,
                http_status=resp.status_code,
                content_type=ctype or "text/plain",
                title=title,
                author=author,
                published_at=published_at,
                retrieved_at=datetime.now(UTC),
                extracted_text=text,
                content_hash=content_hash,
                cached=False,
                duplicate_of=duplicate_of,
                truncated=truncated,
                prompt_injection_flags=flags,
            )
            if self.cache_ttl_seconds > 0 and resp.status_code == 200:
                self._cache[url] = (time.monotonic() + self.cache_ttl_seconds, result)
            return result

        raise ValueError(f"Exceeded maximum redirects ({self.max_redirects}) fetching '{url}'.")

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
