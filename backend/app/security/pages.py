"""Whether a page only shows something, or also loads or does something when it is opened.

A program in the sandbox has no network. But a page that it writes could name a picture on a server
and carry data in the address, and the browser of the person would then send it. Browsers read HTML
in ways that no small parser follows. So this does not ask what a page means: apart from plain
links, no address outside may stand in it at all, wherever that is. In doubt a page is not quiet,
which only costs a sentence to the person.
"""

from __future__ import annotations

import re

_TAGS = frozenset(
    "!doctype html head title meta style body header main footer section article nav aside div "
    "span p h1 h2 h3 h4 h5 h6 ul ol li dl dt dd table thead tbody tfoot tr th td caption colgroup "
    "col a img figure figcaption blockquote pre code em strong b i u s small sub sup br hr time "
    "abbr address details summary mark q cite svg path rect circle line polyline polygon g text "
    "tspan defs lineargradient radialgradient stop ellipse desc ?xml".split()
)
# A link is followed only if the person clicks on it. Nothing else may stand in such a tag.
_LINK = re.compile(
    r"<a(?:\s+(?:href\s*=\s*\"(?:https?://|mailto:|tel:)[^\"<>\\]*\"|"
    r"(?:class|id|title|target|rel|aria-label)\s*=\s*\"[^\"<>\\&:/]*\"))+\s*>",
    re.I,
)
_NAMESPACE = re.compile(r"\sxmlns(?::xlink)?\s*=\s*\"http://www\.w3\.org/(?:2000/svg|1999/xlink)\"")
_ANY_TAG = re.compile(r"<\s*/?\s*([!?]?[^\s/>]*)")
_COMMENT = re.compile(r"<!--(?!-?>)[^<>]*-->")
_STYLE = re.compile(r"<style(?:\s[^<>/]*)?>([^<]*)</style\s*>", re.I)
_ENTITY = re.compile(
    r"&(?!(?:amp|lt|gt|quot|apos|nbsp|copy|reg|euro|pound|yen|ndash|mdash|hellip|middot|bull|"
    r"[lr][sd]quo|times|deg|rarr|larr|[a-zA-Z]uml|szlig|[a-zA-Z]acute|[a-zA-Z]grave);)",
)
_ACTS = re.compile(
    r"[\s\"'/]on[a-z]+\s*=|http-equiv|srcset|srcdoc|\bping\s*=|javascript|vbscript|@import|"
    r"image-set|expression\s*\(",
    re.I,
)


def _no_address(text: str) -> bool:
    # Browsers leave out blanks and line breaks inside of an address.
    squeezed = re.sub(r"[\s\x00-\x20]+", "", text).lower()
    signs = ("//", "\\", "http", "ftp:", "javascript:", "vbscript:", "data:text")
    return not any(sign in squeezed for sign in signs)


def style_is_quiet(text: str) -> bool:
    return _no_address(text) and not _ACTS.search(text) and "&" not in text and "<" not in text


def page_is_quiet(text: str) -> bool:
    rest = _NAMESPACE.sub(" ", _LINK.sub("<a>", text))
    # Before any comment is taken out: in a style, browsers use what stands inside of one.
    if not _no_address(rest) or _ACTS.search(rest) or _ENTITY.search(rest):
        return False
    rest = _COMMENT.sub(" ", rest)
    if "<!--" in rest or "]]>" in rest or "<![" in rest:
        return False
    if any(tag.lower().rstrip("/") not in _TAGS for tag in _ANY_TAG.findall(rest) if tag):
        return False
    styles = _STYLE.findall(rest)
    if len(styles) != len(re.findall(r"<\s*style", rest, re.I)):
        return False  # One of them is written in a way that a browser may read differently.
    return all(map(style_is_quiet, styles))


_LOCAL_PICTURE = re.compile(
    r"!\[[^\[\]]*\]\([\w. %-]+(?:/[\w. %-]+)*(?:\s+\"[^\"\n]*\")?\)"  # No "//" and no colon.
)


def markdown_is_quiet(text: str) -> bool:
    """Apps that show Markdown load its pictures, and HTML in it."""
    rest = _LOCAL_PICTURE.sub("", text)
    return "![" not in rest and re.search(r"<\s*[a-z!/?]", rest, re.I) is None


def points_outside(content: bytes) -> bool:
    """Whether a clip names an address. The format lets one file lead to data somewhere else."""
    lower = content.lower()  # A packed header (cmov) could hide one.
    return any(sign in lower for sign in (b"http:", b"https:", b"rtsp:", b"rmra", b"rdrf", b"cmov"))
