"""Public pages that only show something after their scripts have run.

The text of a page is read without a browser first, as always. Only if hardly anything stands there,
the page is opened in the invisible browser. That one has no network: each file that the page wants
is fetched here, with the checks for public addresses, and nothing but text and data. No cookie is
kept, nothing is sent but the request itself, and no form, sign-in or download gets through.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
from urllib.parse import urlsplit

from app.core.page_view import OWN, Answer, PageViewError, Seen, open_page, why_not
from app.core.resources import AdaptiveResourceManager, ExecutionCategory
from app.observability.logger import log_event
from app.research.browser import PageRetriever, quarantine_injection_text
from app.research.schemas import PageRetrievalResult
from app.security.policy_service import PolicyService

HARDLY_ANYTHING = 400  # Characters. "Please enable JavaScript to use this page" has 41.
MAX_OPENED = 2  # For one question. Each takes some seconds and much memory.
MAX_PIECE_BYTES = 4_000_000
# What a page needs to put its text together. Pictures, fonts, films and trackers are not fetched.
_WANTED = frozenset({"Document", "Script", "XHR", "Fetch"})
_KINDS = ("text/html", "application/xhtml+xml", "text/plain", "text/javascript", "text/xml",
          "application/javascript", "application/x-javascript", "application/ecmascript",
          "application/json", "application/ld+json", "application/xml")  # fmt: skip


class BrowsingRetriever(PageRetriever):
    """``PageRetriever``, with a browser for the pages where reading finds nothing."""

    def __init__(self, resources: AdaptiveResourceManager) -> None:
        super().__init__(max_redirects=3)  # Each address on the way is checked.
        self._resources = resources
        self._opened = 0

    async def fetch(self, url: str) -> PageRetrievalResult:
        page = await super().fetch(url)
        if (
            page.cached
            or page.http_status != 200
            or page.content_type not in {"text/html", "application/xhtml+xml"}
            or len(page.extracted_text) >= HARDLY_ANYTHING
            or self._opened >= MAX_OPENED
        ):
            return page
        policy, damaged = PolicyService().load_with_status()
        if damaged or not policy.open_pages or why_not():
            return page
        self._opened += 1
        seen = await self._open(page.final_url)
        if seen is None or len(seen.text) <= len(page.extracted_text):
            return page
        text, flags = quarantine_injection_text(seen.text)
        title, more = quarantine_injection_text(seen.title)
        flags += more
        return page.model_copy(
            update={
                # Its scripts can lead on, also to another site. The source is what was read.
                "final_url": seen.address,
                "title": title or page.title,
                "extracted_text": text,
                "content_hash": hashlib.sha256(text.encode()).hexdigest(),
                "prompt_injection_flags": list(
                    dict.fromkeys([*page.prompt_injection_flags, *flags])
                ),
            }
        )

    async def _open(self, url: str) -> Seen | None:
        _decision, lease = await self._resources.lease_when_free(
            ExecutionCategory.PAGE_BROWSER, provider_type="browser"
        )
        if lease is None:
            return None
        loop, stop = asyncio.get_running_loop(), threading.Event()

        def answer(address: str, kind: str, origin: str) -> Answer | None:
            if kind not in _WANTED or address.startswith(OWN):
                return None
            work = asyncio.run_coroutine_threadsafe(
                self.piece(address, _KINDS, MAX_PIECE_BYTES, origin), loop
            )
            piece = work.result(timeout=self.timeout_seconds + 6)
            more = [("access-control-allow-origin", piece.lets)] if piece.lets else []
            if piece.leads_to and urlsplit(piece.leads_to).scheme not in {"http", "https"}:
                return None  # Such as mailto: the browser does not even hear of that address.
            if piece.leads_to:
                more.append(("location", piece.leads_to))
            return Answer(piece.body, piece.kind, piece.status, tuple(more))

        with lease:
            try:
                seen = await asyncio.to_thread(open_page, url, answer, stop=stop)
            except asyncio.CancelledError:
                stop.set()
                raise
            except PageViewError as exc:
                log_event("page_not_opened", component="research", fields={"why": str(exc)})
                return None
        log_event("page_opened", component="research",
                  fields={"files": len(seen.asked), "refused": len(seen.refused)})  # fmt: skip
        return seen
