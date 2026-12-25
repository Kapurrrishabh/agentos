"""A real browser for one page: what it shows, what goes wrong in it, and a picture of it.

It is the Chrome that a person has installed anyway, invisible, with an empty profile that is thrown
away afterwards. The browser has no network of its own. Whatever a page asks for comes to AgentOS
first, which answers it from the files of the change or fetches it with all checks of a public
page, and refuses the rest. So a page cannot reach this Mac, the home network or an account.

There is no way to click, to type or to send something here, and that is on purpose.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import select
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.core.alone import BusyError, one_at_a_time
from app.core.resources import default_free_memory_mb
from app.paths import resolve_app_paths

_PLACES = (
    "Google Chrome.app/Contents/MacOS/Google Chrome",
    "Brave Browser.app/Contents/MacOS/Brave Browser",
    "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "Chromium.app/Contents/MacOS/Chromium",
)
NEEDED_MB = 900  # One page took about 700 MB.
PAGE_SECONDS = 20.0  # For all of it, with the start of the browser.
QUIET_SECONDS = 0.7  # Nothing more was asked for in this time, so the page is done.
MAX_REQUESTS = 120
MAX_ANSWER_BYTES = 8_000_000
MAX_ALL_BYTES = 40_000_000
MAX_WAITING_BYTES = 60_000_000
MAX_HEIGHT = 2_400
MAX_NOTES = 12
# A name that exists nowhere, for the pages of a change. It ends in .invalid for that reason. With
# https: without it a browser takes some functions away that a page has on every real server.
OWN = "https://page.agentos.invalid"

_FLAGS = (
    "--headless=new", "--remote-debugging-pipe", "--no-first-run", "--no-default-browser-check",
    "--disable-extensions", "--disable-sync", "--disable-background-networking",
    "--disable-component-update", "--disable-domain-reliability", "--disable-breakpad",
    "--disable-default-apps", "--no-pings", "--mute-audio", "--hide-scrollbars",
    "--use-mock-keychain", "--deny-permission-prompts", "--renderer-process-limit=1",
    "--js-flags=--max-old-space-size=256",
    # No network: a proxy that is not there, also for this Mac itself, and no names.
    "--proxy-server=http://127.0.0.1:1", "--proxy-bypass-list=<-loopback>",
    "--host-resolver-rules=MAP * ~NOTFOUND",
    # Calls between browsers do not ask the proxy. A switch with a wrong name is passed over without
    # a word, so a test looks each of these names up in the browser itself.
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
)  # fmt: skip
# The second wall for the same, in each frame and before any script of the page.
_NO_CALLS = (
    "for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'WebTransport', "
    "'RTCDataChannel', 'RTCIceTransport']) { try { delete window[name]; "
    "Object.defineProperty(window, name, {value: undefined, configurable: false}) } catch (e) {} }"
)
# No app has this kind of address.
_NOWHERE = "x-agentos-nothing:"


class PageViewError(RuntimeError):
    """Why no browser could open the page, in words for a person."""


@dataclass(frozen=True)
class Answer:
    """What the browser gets for one address. ``None`` instead of it means that it is refused."""

    body: bytes
    kind: str = "text/html"
    status: int = 200
    headers: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Refused:
    address: str
    kind: str  # As the browser calls it: "Script", "Image", "Fetch" and so on.


PHONE = 375  # Pixels.
# A list gets a long entry, as a person would give it one. An empty one hides that it is too wide.
_ON_A_PHONE = """(() => {
  if (!document.querySelector('meta[name="viewport" i]') || !document.body) return [0, ''];
  for (const box of document.querySelectorAll('select')) {
    if ([...box.options].some((one) => one.value.trim())) continue;
    const one = document.createElement('option');
    one.textContent = 'A name that is quite long for the small screen of a phone, as people do';
    box.append(one);
  }
  // Not innerWidth: a phone zooms out for a page that is too wide, and then it "fits".
  const wide = document.documentElement.scrollWidth;
  if (wide <= 376) return [wide, ''];
  const out = [...document.body.querySelectorAll('*'), document.body].filter(
    (one) => one.getBoundingClientRect().right > 376);
  const last = out.find((one) => !out.some((other) => other !== one && one.contains(other)));
  const name = last || document.body;
  return [wide, name.tagName.toLowerCase() + (name.id ? '#' + name.id : '')];
})()"""


@dataclass
class Seen:
    title: str = ""
    text: str = ""
    address: str = ""
    picture: bytes = b""
    asked: list[str] = field(default_factory=list)  # Every address that was answered.
    refused: list[Refused] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # Of the page's own scripts.
    whole: bool = True  # Whether it was done in time.
    blank: bool = False  # Nothing to read, and nothing that could be seen or used.
    hidden: str = ""  # What stands there only after a click, or never.
    # On a phone, if the page says that it is made for one: how wide it gets, and what sticks out.
    wide: int = 0
    sticks_out: str = ""


# The address, what it is for ("Document"), and the site that asks for it, if another one answers.
Fetch = Callable[[str, str, str], Answer | None]


def installed() -> Path | None:
    for folder in (Path("/Applications"), Path.home() / "Applications"):
        for place in _PLACES:
            if (path := folder / place).is_file() and os.access(path, os.X_OK):
                return path
    return None


def why_not() -> str:
    """Why no page can be opened now. Empty if one can."""
    if installed() is None:
        return "no Chrome, Brave, Edge or Chromium is installed"
    free = default_free_memory_mb()
    if free is not None and free < NEEDED_MB:
        return f"only {free:.0f} MB of memory are free, and a browser needs {NEEDED_MB}"
    return ""


def open_page(
    address: str, fetch: Fetch, *, picture: bool = False, width: int = 1280, height: int = 800,
    stop: threading.Event | None = None,
) -> Seen:  # fmt: skip
    """Open one page and close the browser again. Blocks, so it belongs into a thread.

    ``stop`` ends it early: whoever waits for the thread cannot do that otherwise.
    """
    if reason := why_not():
        raise PageViewError(f"The page was not opened: {reason}.")
    folder = resolve_app_paths().data_dir / "browser"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        with one_at_a_time(folder / "lock", seconds=PAGE_SECONDS):
            _sweep()
            with _running() as talk:
                visit = _Visit(talk, fetch, time.monotonic() + PAGE_SECONDS, stop)
                return visit.see(address, picture=picture, width=width, height=height)
    except BusyError:
        raise PageViewError("Another window is using the browser right now.") from None
    except (OSError, EOFError, ValueError) as exc:
        raise PageViewError(f"The browser stopped: {type(exc).__name__}.") from None


def profiles() -> Path:
    """What the names of the profiles of this AgentOS begin with.

    They lie in the temporary folder: for one below "Application Support", a browser puts its
    cache somewhere else, and nobody would clean up there.
    """
    own = hashlib.sha256(str(resolve_app_paths().data_dir).encode()).hexdigest()[:12]
    return Path(tempfile.gettempdir()).resolve() / f"agentos-browser-{own}-"


def _sweep() -> None:
    """Profiles that a crash has left. Nobody else can be using them: we hold the lock."""
    start = profiles()
    for item in start.parent.glob(f"{start.name}*"):
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item, ignore_errors=True)


# -- the browser itself ---------------------------------------------------------------------------


# What can be read on a page, and what can be read there only after a click.
_WORDS = """(() => {
  const no = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'LINK', 'META', 'HEAD', 'TITLE']);
  const seen = [], hidden = [];
  const css = {visibilityProperty: true, checkVisibilityCSS: true};
  // Such an element has no box of its own, but what is in it is shown.
  const there = e => e.checkVisibility(css) || getComputedStyle(e).display === 'contents';
  const parts = 'p,div,li,h1,h2,h3,h4,h5,h6,td,th,dt,dd,section,article,button,label,option';
  const lines = e => {
    const walk = document.createTreeWalker(e, NodeFilter.SHOW_TEXT), found = [];
    let last = null;
    while (walk.nextNode()) {
      const above = walk.currentNode.parentElement, part = above.closest(parts);
      if (no.has(above.tagName)) continue;
      if (found.length && part === last) found[found.length - 1] += walk.currentNode.data;
      else found.push(walk.currentNode.data);
      last = part;
    }
    return found.map(said => said.replace(/\\s+/g, ' ').trim()).filter(Boolean);
  };
  const read = root => {
    for (const e of root.querySelectorAll('details')) e.open = true;
    if (root === document) seen.push(document.body ? document.body.innerText : '');
    else for (const e of root.children) if (!no.has(e.tagName) && there(e)) seen.push(e.innerText);
    for (const e of root.querySelectorAll('*')) {
      if (e.shadowRoot) read(e.shadowRoot);
      const above = e.parentElement;
      if (!no.has(e.tagName) && !there(e) && (!above || there(above))) hidden.push(...lines(e));
    }
  };
  read(document);
  return [seen.join('\\n').slice(0, 400000), hidden.join('\\n').slice(0, 20000)];
})()"""


class _Talk:
    """Sends commands and reads what comes back. Through a pipe: a port is open to every program."""

    def __init__(self, to: int, from_: int) -> None:
        self.to, self.from_, self.number, self.rest = to, from_, 0, b""
        self.waiting: deque[tuple[dict[str, Any], int]] = deque()
        self.held = self.last = 0  # Characters that wait, and those of the last message.

    def send(self, method: str, session: str | None = None, **facts: object) -> int:
        self.number += 1
        said: dict[str, object] = {"id": self.number, "method": method, "params": facts}
        if session:
            said["sessionId"] = session
        left = json.dumps(said).encode() + b"\0"
        while left:
            left = left[os.write(self.to, left) :]
        return self.number

    def read(self, seconds: float) -> dict[str, Any] | None:
        until = time.monotonic() + seconds
        while b"\0" not in self.rest:
            left = until - time.monotonic()
            if left <= 0 or not select.select([self.from_], [], [], left)[0]:
                return None
            piece = os.read(self.from_, 1 << 20)
            if not piece:
                raise EOFError
            self.rest += piece
            if len(self.rest) + self.held > MAX_WAITING_BYTES:
                raise PageViewError("The page was not opened: it floods the browser.")
        one, _, self.rest = self.rest.partition(b"\0")
        self.last = len(one)
        found = json.loads(one)
        return found if isinstance(found, dict) else {}

    def next(self, seconds: float) -> dict[str, Any] | None:
        if not self.waiting:
            return self.read(seconds)
        said, size = self.waiting.popleft()
        self.held -= size
        return said

    def ask(
        self, method: str, session: str | None = None, *, seconds: float = 10.0, **facts: object
    ) -> dict[str, Any]:
        number, until = self.send(method, session, **facts), time.monotonic() + seconds
        while (left := until - time.monotonic()) > 0:
            said = self.read(left)
            if said is None:
                break
            if said.get("id") == number:
                if "error" in said:
                    raise PageViewError(f"The browser refused {method}.")
                return dict(said.get("result") or {})
            self.waiting.append((said, self.last))
            self.held += self.last
        raise PageViewError("The browser did not answer in time.")


@contextmanager
def _running() -> Iterator[_Talk]:
    program = installed()
    assert program is not None
    profile = profiles().with_name(f"{profiles().name}{uuid.uuid4().hex}")
    profile.mkdir(mode=0o700)
    ends = [end for pair in (os.pipe(), os.pipe()) for end in pair]
    try:
        # The browser wants 3 and 4. These have to be out of the way before.
        its_in, its_out = (fcntl.fcntl(end, fcntl.F_DUPFD, 20) for end in (ends[0], ends[3]))
        try:
            process = subprocess.Popen(  # noqa: S603 - fixed program, no text of a page in it
                ["/bin/sh", "-c", f'exec "$@" 3<&{its_in} 4>&{its_out}', "sh", str(program),
                 *_FLAGS, f"--user-data-dir={profile}", f"--disk-cache-dir={profile}/cache",
                 "about:blank"],
                pass_fds=(its_in, its_out), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True, cwd=profile,
                # Nothing of ours: no key, no proxy, no setting.
                env={"HOME": str(profile), "TMPDIR": str(profile), "PATH": "/usr/bin:/bin"},
            )  # fmt: skip
        finally:
            os.close(its_in)
            os.close(its_out)
        for end in (ends[0], ends[3]):
            os.close(end)
        try:
            yield _Talk(ends[1], ends[2])
        finally:
            _stop(process)
            for end in (ends[1], ends[2]):
                os.close(end)
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def _stop(process: subprocess.Popen[bytes]) -> None:
    """The browser and all its helpers. They are a group of their own, and nobody else's Chrome."""
    for number in (signal.SIGTERM, signal.SIGKILL):
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, number)
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=2.0)
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


def _no_other_app(talk: _Talk, page: str) -> None:
    """Take away the page's one chance to start another app, such as Mail with a finished letter.

    A browser lets a page do that once without a click. This chance is used up here, with an
    address that no app has. If that does not work any more, no page is opened.
    """
    talk.ask("Log.enable", page)
    until, tries = time.monotonic() + 8, 0
    while time.monotonic() < until:
        talk.send("Runtime.evaluate", page, expression=f"location = {_NOWHERE!r}")
        tries += 1
        heard = time.monotonic() + 1.5
        while time.monotonic() < heard:
            said = talk.next(0.1) or {}
            entry = ((said.get("params") or {}).get("entry") or {}).get("text", "")
            if _NOWHERE in entry and "user gesture" in entry:
                talk.ask("Log.disable", page)
                return
            if _NOWHERE in entry:
                break  # That was the chance. The next try has to be refused.
    raise PageViewError("The page was not opened: this browser would let it start other apps.")


# -- one page -------------------------------------------------------------------------------------


class _Visit:
    def __init__(
        self, talk: _Talk, fetch: Fetch, until: float, stop: threading.Event | None = None
    ) -> None:
        self.talk, self.fetch, self.until, self.stop = talk, fetch, until, stop
        self.seen = Seen()
        self.count = self.size = 0
        self.open: dict[Future[Answer | None], tuple[str, str, str]] = {}  # Being fetched now.
        self.target = ""

    def see(self, address: str, *, picture: bool, width: int, height: int) -> Seen:
        talk = self.talk
        talk.ask("Browser.setDownloadBehavior", behavior="deny")
        for name in ("clipboard-read", "clipboard-write"):
            talk.ask("Browser.setPermission", permission={"name": name}, setting="denied")
        self.target = talk.ask("Target.createTarget", url="about:blank")["targetId"]
        page = talk.ask("Target.attachToTarget", targetId=self.target, flatten=True)["sessionId"]
        _no_other_app(talk, page)
        # WebAuthn: nobody is asked for a fingerprint.
        for method in ("Page.enable", "Runtime.enable", "Network.enable", "WebAuthn.enable"):
            talk.ask(method, page)
        talk.ask("Target.setDiscoverTargets", discover=True)
        talk.ask("Page.addScriptToEvaluateOnNewDocument", page, source=_NO_CALLS)
        talk.ask("Network.setBypassServiceWorker", page, bypass=True)
        talk.ask("Fetch.enable", page, patterns=[{"urlPattern": "*"}])
        talk.ask("Emulation.setDeviceMetricsOverride", page, width=width, height=height,
                 deviceScaleFactor=1, mobile=False)  # fmt: skip
        talk.send("Page.navigate", page, url=address)
        with ThreadPoolExecutor(max_workers=4) as workers:
            try:
                self._until_quiet(page, workers)
            finally:
                for work in self.open:
                    work.cancel()
        self._look(page, picture, width)
        return self.seen

    def _until_quiet(self, page: str, workers: ThreadPoolExecutor) -> None:
        loaded, quiet = False, time.monotonic()
        while time.monotonic() < self.until:
            if self.stop is not None and self.stop.is_set():
                raise PageViewError("The page was not opened: it was stopped.")
            for work in [work for work in self.open if work.done()]:
                self._answer(page, work, *self.open.pop(work))
                quiet = time.monotonic()
            if loaded and not self.open and time.monotonic() - quiet > QUIET_SECONDS:
                return
            said = self.talk.next(0.05)
            if said is None:
                continue
            what, facts = said.get("method"), said.get("params") or {}
            if what == "Fetch.requestPaused":
                self._asked(page, facts, workers)
                quiet = time.monotonic()
            elif what == "Page.loadEventFired":
                loaded = True
            elif what == "Target.targetCreated":
                self._only_this_one(facts.get("targetInfo") or {})
            elif what == "Page.javascriptDialogOpening":  # Nobody is there to answer it.
                self.talk.send("Page.handleJavaScriptDialog", page, accept=False)
            elif what == "Runtime.exceptionThrown":
                self._note_error(facts.get("exceptionDetails") or {})
        self.seen.whole = False

    def _only_this_one(self, facts: dict[str, Any]) -> None:
        """A window that the page has opened. Nobody watches it, so it is closed."""
        if facts.get("type") == "page" and facts.get("targetId") != self.target:
            self.talk.send("Target.closeTarget", targetId=facts.get("targetId"))

    def _asked(self, page: str, facts: dict[str, Any], workers: ThreadPoolExecutor) -> None:
        request, number = facts.get("request") or {}, str(facts.get("requestId"))
        address, kind = str(request.get("url")), str(facts.get("resourceType"))
        self.count += 1
        allowed = (
            request.get("method") in {"GET", "HEAD"}
            and urlsplit(address).scheme in {"http", "https"}
            and self.count <= MAX_REQUESTS
            and self.size <= MAX_ALL_BYTES
            # A frame of another site runs in a process of its own, where nobody has taken
            # anything away. Its text is not read anyway.
            and (kind != "Document" or facts.get("frameId") == self.target
                 or address.startswith(f"{OWN}/"))
        )  # fmt: skip
        if allowed:
            headers = {str(k).lower(): str(v) for k, v in (request.get("headers") or {}).items()}
            work = workers.submit(self.fetch, address, kind, headers.get("origin", ""))
            self.open[work] = number, address, kind
        else:
            self._refuse(page, number, address, kind)

    def _refuse(self, page: str, number: str, address: str, kind: str) -> None:
        if len(self.seen.refused) < 200:
            self.seen.refused.append(Refused(address[:300], kind))
        # "Aborted" for a page: then the one that is there stays, and no error page takes its place.
        why = "Aborted" if kind == "Document" else "BlockedByClient"
        self.talk.send("Fetch.failRequest", page, requestId=number, errorReason=why)

    def _answer(
        self, page: str, work: Future[Answer | None], number: str, address: str, kind: str
    ) -> None:
        try:
            answer = work.result()
        except Exception:  # Whatever went wrong there, the page only learns that it gets nothing.
            answer = None
        if answer is None or len(answer.body) > MAX_ANSWER_BYTES:
            self._refuse(page, number, address, kind)
            return
        self.size += len(answer.body)
        self.seen.asked.append(address[:300])
        self.talk.send(
            "Fetch.fulfillRequest",
            page,
            requestId=number,
            responseCode=answer.status,
            responseHeaders=[
                {"name": name, "value": value}
                for name, value in (("content-type", answer.kind), *answer.headers)
            ],
            body=base64.b64encode(answer.body).decode(),
        )

    def _note_error(self, facts: dict[str, Any]) -> None:
        said = str((facts.get("exception") or {}).get("description") or facts.get("text") or "")
        line = " ".join(said.split("\n")[0].split())[:200]
        if line and line not in self.seen.errors and len(self.seen.errors) < MAX_NOTES:
            self.seen.errors.append(line)

    def _look(self, page: str, picture: bool, width: int) -> None:
        talk = self.talk
        frame = talk.ask("Page.getFrameTree", page)["frameTree"]["frame"]
        self.seen.address = str(frame.get("url"))
        if urlsplit(self.seen.address).scheme not in {"http", "https"}:
            # What the browser shows instead is a page of its own, with words of its own.
            raise PageViewError("The page was not opened: it is too large, or it is not there.")
        # A world of its own: the page may have given these words another meaning.
        world = talk.ask("Page.createIsolatedWorld", page, frameId=frame["id"])
        def ask(words: str) -> Any:
            found = talk.ask(
                "Runtime.evaluate", page, contextId=world["executionContextId"],
                returnByValue=True, expression=f"JSON.stringify({words})",
            )  # fmt: skip
            # It threw. Then nobody knows what stands there.
            if "exceptionDetails" in found or "value" not in found["result"]:
                raise PageViewError("The page was not opened: its words cannot be read.")
            return json.loads(found["result"]["value"])

        title, tall, things = ask(
            "[document.title.slice(0, 300), Math.max(document.documentElement.scrollHeight, 1), "
            "document.querySelectorAll('img,svg,canvas,video,audio,picture,object,embed,input,"
            "button,textarea,select,progress,meter,iframe').length]"
        )
        if picture:
            clip = {"x": 0, "y": 0, "width": width, "height": min(int(tall), MAX_HEIGHT),
                    "scale": 1}  # fmt: skip
            shot = talk.ask("Page.captureScreenshot", page, format="png", clip=clip,
                            captureBeyondViewport=True)  # fmt: skip
            self.seen.picture = base64.b64decode(shot["data"])
        # After the picture: what is folded up is opened for reading.
        text, hidden = ask(_WORDS)
        self.seen.title, self.seen.text, self.seen.hidden = str(title), str(text), str(hidden)
        self.seen.blank = not self.seen.text.strip() and not things
        # Last of all, because it changes the page.
        talk.ask("Emulation.setDeviceMetricsOverride", page, width=PHONE, height=800,
                 deviceScaleFactor=1, mobile=True)  # fmt: skip
        with suppress(PageViewError):  # What was read before is worth more than this.
            wide, who = ask(_ON_A_PHONE)
            self.seen.wide, self.seen.sticks_out = int(wide), str(who)[:60]
