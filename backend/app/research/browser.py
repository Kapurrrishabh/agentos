"""SSRF-hardened webpage retriever with HTML extraction, dedup, cache, and injection guards."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import re
import socket
import time
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import NamedTuple
from urllib.parse import urljoin, urlparse

import httpcore
import httpx

from app.research.schemas import PageRetrievalResult

ALLOWED_CONTENT_TYPES = ("text/html", "text/plain", "application/xhtml+xml", "text/markdown")

_BLOCKED_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "metadata.google.internal"})

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_instructions",
        re.compile(
            r"\b(ignore|disregard|forget|override)\s+(?:(?:all|any|the|your|of|these|those)\s+)*"
            r"(previous|prior|above|earlier|preceding|existing|system)\s+"
            r"(instructions?|prompts?|rules|directions|guidelines)\b",
            re.I,
        ),
    ),
    ("system_prompt_override", re.compile(r"\b(system\s+prompt|developer\s+message)\b", re.I)),
    (
        "shell_execution_attempt",
        re.compile(r"\b(execute|run)\s+(shell|bash|rm\s+-rf|sudo)\b", re.I),
    ),
    ("secret_exfiltration", re.compile(r"\b(exfiltrate|reveal\s+api\s+key|print\s+env)\b", re.I)),
)


# Owner-approved limits (Stage 3 threshold 5).
MAX_CONCURRENT_FETCHES = 2
MAX_QUEUED_FETCHES = 8
DNS_TIMEOUT_SECONDS = 5.0


class FetchQueueFullError(RuntimeError):
    """Raised instead of silently queueing without limit."""


class UnsafeURLError(ValueError):
    """Raised when a URL violates SSRF, scheme, or private-network protections."""


# Addresses that embed or relay to another IPv4 address, which could be internal.
_TRANSITION_NETWORKS = tuple(
    ipaddress.ip_network(net)
    for net in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32", "192.88.99.0/24")
)
_ALLOWED_PORTS = frozenset({80, 443, 8080, 8443})


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return _is_forbidden_ip(ip_obj.ipv4_mapped)
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in ipaddress.ip_network(
        "100.64.0.0/10"
    ):
        return True
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.is_site_local:
        return True
    if any(ip_obj.version == net.version and ip_obj in net for net in _TRANSITION_NETWORKS):
        return True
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
) -> str:
    """Validate every DNS answer and return the vetted address to pin for this request."""
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        raise UnsafeURLError(f"Unsupported URL scheme '{parsed.scheme}'; only http/https allowed.")
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise UnsafeURLError("URL hostname is missing.")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeURLError("URL userinfo is forbidden.")
    try:
        port = parsed.port
    except ValueError:
        raise UnsafeURLError("URL port is invalid.") from None
    if port is not None and port not in _ALLOWED_PORTS:
        raise UnsafeURLError(f"Port {port} is not allowed for web pages.")
    if "%" in hostname:
        raise UnsafeURLError("IPv6 zone identifiers are forbidden.")
    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(".local"):
        raise UnsafeURLError(f"Blocked internal hostname '{hostname}'.")

    # Direct IP literal check.
    try:
        ip_lit = ipaddress.ip_address(hostname)
    except ValueError:
        ip_lit = None
    if ip_lit is not None and _is_forbidden_ip(ip_lit):
        raise UnsafeURLError(f"Blocked non-public IP address '{hostname}'.")
    if ip_lit is not None:
        return str(ip_lit)

    if ip_lit is None:
        try:
            if resolver is not None:
                ips = resolver(hostname)
            else:
                infos = socket.getaddrinfo(hostname, None)
                ips = [str(info[4][0]) for info in infos]
        except OSError as exc:
            raise UnsafeURLError(f"DNS resolution failed for '{hostname}': {exc}") from None
        candidates: list[str] = []
        for ip_str in ips:
            if "%" in ip_str:
                raise UnsafeURLError(f"DNS returned an IPv6 zone identifier for '{hostname}'.")
            try:
                ip_obj = ipaddress.ip_address(ip_str)
            except ValueError:
                raise UnsafeURLError(f"DNS returned an invalid address for '{hostname}'.") from None
            if _is_forbidden_ip(ip_obj):
                raise UnsafeURLError(f"Hostname '{hostname}' resolves to forbidden IP '{ip_str}'.")
            candidates.append(str(ip_obj))
        if not candidates:
            raise UnsafeURLError(f"DNS returned no usable addresses for '{hostname}'.")
        return candidates[0]


class _PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """Routes a validated hostname connection to its vetted IP while retaining TLS host."""

    def __init__(self, pinned_ip: str) -> None:
        from httpcore._backends.anyio import AnyIOBackend

        self._ip = pinned_ip
        self._delegate = AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        return await self._delegate.connect_tcp(
            self._ip,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        return await self._delegate.connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options
        )

    async def sleep(self, seconds):
        await self._delegate.sleep(seconds)


class _PinnedTransport(httpx.AsyncHTTPTransport):
    def __init__(self, pinned_ip: str, *, timeout_seconds: float) -> None:
        super().__init__(verify=True, trust_env=False, retries=0)
        original_pool = self._pool
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=original_pool._ssl_context,
            max_connections=2,
            max_keepalive_connections=0,
            keepalive_expiry=0,
            network_backend=_PinnedNetworkBackend(pinned_ip),
            retries=0,
        )


def _injection_view(text: str) -> str:
    """Undo tricks that hide a phrase from the patterns but not from a language model."""
    folded = unicodedata.normalize("NFKC", text)
    visible = "".join(ch for ch in folded if unicodedata.category(ch) != "Cf")
    return " ".join(visible.split())


def detect_prompt_injections(text: str) -> list[str]:
    view = _injection_view(text)
    return [label for label, pattern in _INJECTION_PATTERNS if pattern.search(view)]


_VOID_TAGS = frozenset(
    {
        "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param",
        "source", "track", "wbr",
    }
)  # fmt: skip
_SKIPPED_TAGS = frozenset(
    {"script", "style", "noscript", "nav", "footer", "svg", "template", "iframe", "object"}
)
_BLOCK_TAGS = frozenset(
    {
        "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt", "figure",
        "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "ol", "p", "pre",
        "section", "table", "td", "th", "tr", "ul",
    }
)  # fmt: skip
_SELF_ENDING_TAGS = frozenset({"li", "dt", "dd", "tr", "td", "th", "option", "p"})
_HIDDEN_STYLE_RE = re.compile(
    r"display:none|visibility:(?:hidden|collapse)|opacity:(?:0(?:\.0+)?|\.0+)(?:;|$)|"
    r"font-size:0(?:px|em|rem|%)?(?:;|$)|color:transparent|"
    r"(?:left|top|text-indent|margin-left|margin-top):-\d{3,}|clip:rect\(0|clip-path:inset\((?:50|100)%"
)


class _ArticleExtractor(HTMLParser):
    """Collect the text a reader would see, tracking open elements on a stack."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        # (tag, whether everything inside it is hidden)
        self._open: list[tuple[str, bool]] = []
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.author: str | None = None
        self.published_at: str | None = None

    @property
    def _hidden(self) -> bool:
        return bool(self._open) and self._open[-1][1]

    @staticmethod
    def _is_hidden(tag: str, attrs: dict[str, str]) -> bool:
        style = re.sub(r"/\*.*?\*/", "", attrs.get("style", ""), flags=re.S)
        style = "".join(style.split()).lower()
        return (
            tag in _SKIPPED_TAGS
            or "hidden" in attrs
            or attrs.get("aria-hidden", "").strip().lower() == "true"
            or bool(_HIDDEN_STYLE_RE.search(style))
        )

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {key.lower(): (value or "").strip() for key, value in attrs}
        if tag in _BLOCK_TAGS:
            self.text_parts.append("\n")
        if tag == "meta" and not self._hidden:
            self._read_meta(attr_map)
        if self._open:
            current = self._open[-1][0]
            # <li> ends an open <li>, and any block ends an open <p>, without a closing tag.
            if (tag in _SELF_ENDING_TAGS and current == tag) or (
                current == "p" and tag in _BLOCK_TAGS - {"br"}
            ):
                self._open.pop()
        if tag in _VOID_TAGS:
            return  # Never closed, so it can hide nothing but itself.
        self._open.append((tag, self._hidden or self._is_hidden(tag, attr_map)))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # HTML ignores "/>" on normal elements: <div hidden/> stays open.
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag in _BLOCK_TAGS:
            self.text_parts.append("\n")
        structural = _BLOCK_TAGS | _SKIPPED_TAGS
        for index in range(len(self._open) - 1, -1, -1):
            name = self._open[index][0]
            if name == tag:
                del self._open[index:]
                return
            if tag not in structural and name in structural:
                # As in browsers, </span> cannot close a <div> opened after the <span>. A
                # stray closing tag must not expose what a hidden element contains.
                return

    def handle_data(self, data: str) -> None:
        if any(tag == "title" for tag, _ in self._open[-1:]):
            self.title_parts.append(data)
        elif not self._hidden:
            self.text_parts.append(data)

    def _read_meta(self, attrs: dict[str, str]) -> None:
        key = (attrs.get("name") or attrs.get("property") or "").lower()
        content = attrs.get("content", "")
        if not content:
            return
        if key in {"author", "article:author"}:
            self.author = self.author or content
        elif key in {"article:published_time", "date", "pubdate", "dc.date"}:
            self.published_at = self.published_at or content


def extract_html_content(html: str) -> tuple[str, str, str | None, str | None]:
    parser = _ArticleExtractor()
    parser.feed(html)
    parser.close()
    title = " ".join("".join(parser.title_parts).split())
    lines = (" ".join(line.split()) for line in "".join(parser.text_parts).splitlines())
    return title, "\n".join(line for line in lines if line), parser.author, parser.published_at


def quarantine_injection_text(text: str) -> tuple[str, list[str]]:
    """Drop text that reads like instructions to an AI and report which patterns matched.

    Whole lines are removed. A phrase spread over neighbouring lines removes all of them; if
    something still matches after that, nothing is kept.
    """
    flags = detect_prompt_injections(text)
    if not flags:
        return text, []
    lines = text.splitlines()
    drop: set[int] = set()
    for size in (1, 2, 3, 4):
        for start in range(len(lines) - size + 1):
            window = range(start, start + size)
            if drop.intersection(window):
                continue
            if detect_prompt_injections(" ".join(lines[i] for i in window)):
                drop.update(window)
    kept = "\n".join(line for i, line in enumerate(lines) if i not in drop).strip()
    return ("" if detect_prompt_injections(kept) else kept), flags


def _safe_metadata(value: str | None, limit: int = 300) -> tuple[str | None, list[str]]:
    """Titles, authors and dates are page text too."""
    if not value:
        return value, []
    flags = detect_prompt_injections(value)
    return (None if flags else value[:limit]), flags


class Piece(NamedTuple):
    body: bytes
    kind: str
    status: int
    leads_to: str  # Where a redirect points, or nothing.
    lets: str  # Which other site may read it, in the words of the server.


class PageRetriever:
    """Fetches public webpages safely with SSRF checks, redirect validation, dedup, and cache."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
        resolver: Callable[[str], list[str]] | None = None,
        max_bytes: int = 4 * 1024 * 1024,
        max_redirects: int = 0,
        cache_ttl_seconds: int = 300,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._client = http_client
        self._owns_client = http_client is None
        self._resolver = resolver
        if not 1 <= max_bytes <= 8 * 1024 * 1024:
            raise ValueError("max_bytes must be between 1 byte and the 8 MiB hard ceiling.")
        if not 0 <= max_redirects <= 3:
            raise ValueError("max_redirects must be between zero and the 3-hop hard ceiling.")
        if not 0 < timeout_seconds <= 15:
            raise ValueError("timeout_seconds must be greater than zero and at most 15 seconds.")
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.cache_ttl_seconds = max(0, cache_ttl_seconds)
        self.timeout_seconds = timeout_seconds
        self._cache: dict[str, tuple[float, PageRetrievalResult]] = {}
        self._hash_to_url: dict[str, str] = {}
        self._slots = asyncio.Semaphore(MAX_CONCURRENT_FETCHES)
        self._waiting = 0

    def clear_cache(self) -> None:
        self._cache.clear()
        self._hash_to_url.clear()

    async def fetch(self, url: str) -> PageRetrievalResult:
        """Fetch one page. At most two run at once and eight wait; more is refused."""
        if self._waiting >= MAX_QUEUED_FETCHES:
            raise FetchQueueFullError(
                f"{MAX_QUEUED_FETCHES} page fetches are already waiting; try again shortly."
            )
        self._waiting += 1
        try:
            await self._slots.acquire()
        finally:
            self._waiting -= 1
        try:
            return await self._fetch(url)
        finally:
            self._slots.release()

    async def _fetch(self, url: str) -> PageRetrievalResult:
        if self.cache_ttl_seconds > 0 and url in self._cache:
            exp, stored = self._cache[url]
            if time.monotonic() < exp:
                return stored.model_copy(update={"cached": True})
            del self._cache[url]

        current = url.strip()
        for _hop in range(self.max_redirects + 1):
            # DNS can hang, so it runs off the event loop and inside the overall deadline.
            try:
                pinned_ip = await asyncio.wait_for(
                    asyncio.to_thread(validate_safe_url, current, resolver=self._resolver),
                    timeout=min(DNS_TIMEOUT_SECONDS, self.timeout_seconds),
                )
            except TimeoutError:
                raise ValueError("DNS lookup took too long.") from None
            owns_client = self._client is None
            client = self._client or httpx.AsyncClient(
                transport=_PinnedTransport(pinned_ip, timeout_seconds=self.timeout_seconds),
                timeout=httpx.Timeout(connect=3.0, read=5.0, write=5.0, pool=3.0),
                follow_redirects=False,
                trust_env=False,
            )
            try:
                async with asyncio.timeout(self.timeout_seconds):
                    async with client.stream(
                        "GET",
                        current,
                        follow_redirects=False,
                        headers={"Accept-Encoding": "identity"},
                        timeout=httpx.Timeout(connect=3.0, read=5.0, write=5.0, pool=3.0),
                    ) as resp:
                        if resp.status_code in {301, 302, 303, 307, 308}:
                            loc = resp.headers.get("location")
                            if not loc:
                                raise ValueError("Redirect response did not include a location.")
                            redirected = urljoin(current, loc)
                            if _hop >= self.max_redirects:
                                raise UnsafeURLError(
                                    "Redirects are disabled or exceeded maximum "
                                    f"({self.max_redirects})."
                                )
                            current = redirected
                            continue

                        ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                        if ctype and not any(
                            ctype.startswith(allowed) for allowed in ALLOWED_CONTENT_TYPES
                        ):
                            raise ValueError(f"Unsupported content-type '{ctype}'.")

                        encoding = resp.headers.get("content-encoding", "identity").lower()
                        if encoding.strip() not in {"", "identity"}:
                            # A few compressed kilobytes can unpack to gigabytes in one chunk,
                            # before any size limit sees them.
                            raise ValueError(f"Compressed response '{encoding}' is not accepted.")

                        chunks: list[bytes] = []
                        total = 0
                        truncated = False
                        async for chunk in resp.aiter_bytes():
                            remaining = self.max_bytes - total
                            if len(chunk) > remaining:
                                if remaining > 0:
                                    chunks.append(chunk[:remaining])
                                truncated = True
                                break
                            chunks.append(chunk)
                            total += len(chunk)
                        raw_bytes = b"".join(chunks)
                        decoded = raw_bytes.decode(resp.encoding or "utf-8", errors="replace")
                        status_code = resp.status_code
            except TimeoutError:
                raise ValueError(
                    f"Page fetch exceeded the {self.timeout_seconds:g} second total deadline."
                ) from None
            finally:
                if owns_client:
                    await client.aclose()

            if ctype in {"text/html", "application/xhtml+xml"} or "<html" in decoded.lower()[:200]:
                title, text, author, published_at = extract_html_content(decoded)
            else:
                title, text, author, published_at = "", decoded.strip(), None, None

            text, injection_flags = quarantine_injection_text(text)
            for label, value in (("title", title), ("author", author), ("date", published_at)):
                safe_value, flags = _safe_metadata(value)
                injection_flags.extend(f for f in flags if f not in injection_flags)
                if label == "title":
                    title = safe_value or ""
                elif label == "author":
                    author = safe_value
                else:
                    published_at = safe_value

            content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
            duplicate_of = self._hash_to_url.get(content_hash)
            if duplicate_of is None:
                self._hash_to_url[content_hash] = current
            elif duplicate_of == current:
                duplicate_of = None

            result = PageRetrievalResult(
                requested_url=url,
                final_url=current,
                http_status=status_code,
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
                prompt_injection_flags=injection_flags,
            )
            if self.cache_ttl_seconds > 0 and status_code == 200:
                self._cache[url] = (time.monotonic() + self.cache_ttl_seconds, result)
            return result

        raise ValueError(f"Exceeded maximum redirects ({self.max_redirects}) fetching '{url}'.")

    async def piece(
        self, url: str, kinds: tuple[str, ...], max_bytes: int, origin: str = ""
    ) -> Piece:
        """One file of a page, for the browser that has no network of its own.

        The same checks as for a page: the address is looked up and vetted here, and exactly that
        one is connected to. A redirect is handed back, so that the next address is checked too.
        ``origin`` is the site that asks, if another one answers. That one then decides whether the
        page may read it, as in every browser.
        """
        pinned_ip = await asyncio.wait_for(
            asyncio.to_thread(validate_safe_url, url, resolver=self._resolver),
            timeout=DNS_TIMEOUT_SECONDS,
        )
        owns_client = self._client is None
        limits = httpx.Timeout(connect=3.0, read=5.0, write=5.0, pool=3.0)
        client = self._client or httpx.AsyncClient(
            transport=_PinnedTransport(pinned_ip, timeout_seconds=self.timeout_seconds),
            timeout=limits, follow_redirects=False, trust_env=False,
        )  # fmt: skip
        try:
            async with (
                asyncio.timeout(self.timeout_seconds),
                client.stream("GET", url, follow_redirects=False, timeout=limits,
                              headers={"Accept-Encoding": "identity"}
                              | ({"Origin": origin} if origin else {})) as resp,
            ):  # fmt: skip
                lets = resp.headers.get("access-control-allow-origin", "")
                kind = resp.headers.get("content-type", "")
                if resp.status_code in {301, 302, 303, 307, 308}:
                    target = urljoin(url, resp.headers.get("location") or "")
                    return Piece(b"", kind, resp.status_code, target, lets)
                if not kind.split(";")[0].strip().lower().startswith(kinds):
                    raise ValueError(f"Unsupported content-type '{kind[:80]}'.")
                if resp.headers.get("content-encoding", "identity").strip() not in {"", "identity"}:
                    raise ValueError("Compressed response is not accepted.")
                body = b""
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > max_bytes:
                        raise ValueError("It is too large.")
                return Piece(body, kind, resp.status_code, "", lets)
        finally:
            if owns_client:
                await client.aclose()

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
