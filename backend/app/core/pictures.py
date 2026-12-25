"""A picture as a model gets it: only what can be seen, without where, when and by whom.

Nothing is decoded and no program is started. The parts of the file are read one after the other,
and only those that are needed to show the picture are kept.
"""

from __future__ import annotations

import base64
import os
import random
import shutil
import stat
import struct
import tempfile
import time
import zlib
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PICTURE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg"})
# Groq takes 4 MB with the letters around it, and a letter holds only six bits.
MAX_PICTURE_BYTES = 2_800_000
MAX_PIXELS = 33_000_000
# What the providers count for one picture. Nobody can work it out from the size of the file.
PICTURE_TOKENS = 2_100

_PNG = b"\x89PNG\r\n\x1a\n"
# All that a PNG needs to look right. Text, time and place stand in other parts.
# How long each may be: nothing can hide in a part that has room for its own facts only.
_SEEN = {
    b"IHDR": 13, b"PLTE": 768, b"tRNS": 256, b"gAMA": 4, b"cHRM": 32, b"sRGB": 1, b"IEND": 0,
}  # fmt: skip
_COLOURS_OF = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}  # Values for each dot, by the kind of picture.
_FRAMES = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
# All that a JPEG needs to be drawn. Programs and cameras write the rest into other parts.
_DRAWN = _FRAMES | {0xC4, 0xCC, 0xDA, 0xDB, 0xDC, 0xDD}


class Picture(BaseModel):
    """Its bytes are never printed: a log or an error would hold the whole picture."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    media_type: Literal["image/png", "image/jpeg"]
    width: int
    height: int
    data: bytes = Field(repr=False, exclude=True)

    def as_url(self) -> str:
        return f"data:{self.media_type};base64,{base64.b64encode(self.data).decode()}"


class PictureError(ValueError):
    """Why a file cannot be shown to a model, in words for a person."""


def picture_of(data: bytes) -> Picture:
    """The picture in ``data`` without anything that cannot be seen in it."""
    try:
        if data.startswith(_PNG):
            kind, (clean, width, height) = "image/png", _png(data)
        elif data.startswith(b"\xff\xd8"):
            kind, (clean, width, height) = "image/jpeg", _jpeg(data)
        else:
            raise PictureError("it is no PNG or JPEG picture")
    except (struct.error, IndexError):
        raise PictureError("it is damaged") from None
    _not_too_large(width, height)
    if len(clean) > MAX_PICTURE_BYTES:
        raise PictureError("it is too large")
    return Picture(media_type=kind, width=width, height=height, data=clean)  # type: ignore[arg-type]


def _png(data: bytes) -> tuple[bytes, int, int]:
    at, before, after, drawn = len(_PNG), [], [], []
    kept: set[bytes] = set()
    head: tuple[int, ...] = ()
    while True:
        if at + 12 > len(data):
            raise PictureError("it is damaged")
        length, name = struct.unpack(">I4s", data[at : at + 8])
        body, at = data[at + 8 : at + 8 + length], at + 12 + length
        if at > len(data) or (not head and name != b"IHDR") or (head and name == b"IHDR"):
            raise PictureError("it is damaged")
        if name == b"IHDR":
            if length != 13:
                raise PictureError("it is damaged")
            head = struct.unpack(">IIBBBBB", body)
            _not_too_large(head[0], head[1])
        if name == b"IDAT":
            drawn.append(body)
        elif name in _SEEN and length <= _SEEN[name] and name not in kept:
            kept.add(name)
            (after if drawn else before).append(_chunk(name, body))
        if name == b"IEND":
            break  # What stands behind the end is no part of the picture.
    dots = _chunk(b"IDAT", _only_dots(b"".join(drawn), head))
    return b"".join([_PNG, *before, dots, *after]), head[0], head[1]


def is_one_colour(picture: Picture) -> bool:
    """Whether nothing at all can be seen in a picture. In doubt it is not so."""
    data, at, packed = picture.data, len(_PNG), []
    if picture.media_type != "image/png":
        return False
    width, height, depth, kind, _pack, _filter, woven = struct.unpack(">IIBBBBB", data[16:29])
    if depth != 8 or woven or kind not in {2, 6}:
        return False
    while at < len(data):
        length, name = struct.unpack(">I4s", data[at : at + 8])
        if name == b"IDAT":
            packed.append(data[at + 8 : at + 8 + length])
        at += 12 + length
    dots, size, first = zlib.decompress(b"".join(packed)), _COLOURS_OF[kind], b""
    above = bytes(size)
    for row in range(height):
        start = row * (width * size + 1)
        way, dot = dots[start], dots[start + 1 : start + 1 + size]
        rest = dots[start + 1 + size : start + 1 + width * size]
        # Each row says how it was packed: as it is, or as a difference to the left or to above.
        if way in {0, 1}:
            now = dot
        elif way in {2, 4}:
            now = bytes((a + b) % 256 for a, b in zip(dot, above, strict=True))
        elif way == 3:
            now = bytes((a + b // 2) % 256 for a, b in zip(dot, above, strict=True))
        else:
            return False
        same = {
            0: now, 1: bytes(size), 4: bytes(size),
            2: bytes((a - b) % 256 for a, b in zip(now, above, strict=True)),
            3: bytes((a - (a + b) // 2) % 256 for a, b in zip(now, above, strict=True)),
        }[way]  # fmt: skip
        first = first or now
        if now != first or rest != same * (width - 1):
            return False
        above = now
    return True


def _chunk(name: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))


def _only_dots(packed: bytes, head: tuple[int, ...]) -> bytes:
    """The packed dots, if they are exactly as many as the picture has. Without anything behind."""
    width, height, depth, kind, _pack, _filter, woven = head
    bits = depth * _COLOURS_OF.get(kind, 0)
    if not bits or woven > 1:
        raise PictureError("it is damaged")
    sizes = [(width, height)]
    if woven:  # It gets sharper in seven steps, and each of them is a small picture.
        steps = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4),
                 (1, 0, 2, 2), (0, 1, 1, 2))  # fmt: skip
        sizes = [((width - x + dx - 1) // dx, (height - y + dy - 1) // dy)
                 for x, y, dx, dy in steps]  # fmt: skip
    wanted = sum(((w * bits + 7) // 8 + 1) * h for w, h in sizes if w > 0 and h > 0)
    reader, got, left = zlib.decompressobj(), 0, packed
    try:
        while not reader.eof and got <= wanted:
            dots = reader.decompress(left, 1_000_000)
            got, left = got + len(dots), reader.unconsumed_tail
            if not dots and not left:
                break
    except zlib.error:
        raise PictureError("it is damaged") from None
    if got != wanted or not reader.eof:
        raise PictureError("it is damaged")
    return packed[: len(packed) - len(reader.unused_data)]


def _not_too_large(width: int, height: int) -> None:
    if width < 1 or height < 1:
        raise PictureError("it is empty")
    if width * height > MAX_PIXELS:
        raise PictureError("it is too large")


def _jpeg(data: bytes) -> tuple[bytes, int, int]:
    at, kept, size, turned = 2, [], (0, 0), 1
    while True:
        if data[at] != 0xFF:
            raise PictureError("it is damaged")
        while data[at + 1] == 0xFF:  # Any number of these may stand before a part.
            at += 1
        mark = data[at + 1]
        if mark == 0xD9:
            break
        length = struct.unpack(">H", data[at + 2 : at + 4])[0]
        part, at = data[at : at + 2 + length], at + 2 + length
        if length < 2 or at >= len(data):
            raise PictureError("it is damaged")
        if mark in _FRAMES:
            if size != (0, 0):
                raise PictureError("it is damaged")  # Two sizes: nobody knows which one counts.
            height, width = struct.unpack(">HH", part[5:9])
            size = (width, height)
            _not_too_large(width, height)
        if mark == 0xE1:
            turned = _turned(part[4:]) or turned
        if mark in _DRAWN:
            if not _is_whole_table(mark, part[4:]):
                raise PictureError("it is damaged")
            kept.append(part)
        elif mark == 0xE0 and part[4:9] == b"JFIF\0" and length >= 16:
            # How large a dot is. Without the small preview that can stand behind it.
            kept.append(b"\xff\xe0\0\x10" + part[4:16] + b"\0\0")
        elif mark == 0xEE and part[4:9] == b"Adobe" and length >= 14:
            kept.append(b"\xff\xee\0\x0e" + part[4:16])  # How the colours are meant.
        if mark == 0xDA:
            begin = at
            while not (data[at] == 0xFF and data[at + 1] not in {0, 0xFF, *range(0xD0, 0xD8)}):
                at += 1
            kept.append(data[begin:at])
        if sum(map(len, kept[-2:])) > MAX_PICTURE_BYTES:
            raise PictureError("it is too large")
    first = [b"\xff\xd8", _only_turned(turned)] if turned != 1 else [b"\xff\xd8"]
    return b"".join([*first, *kept, b"\xff\xd9"]), *size


def _is_whole_table(mark: int, body: bytes) -> bool:
    """Whether a part is exactly as long as it says itself. Else a text can hide in it."""
    at = 0
    if mark == 0xDB:  # How coarse the colours are: 64 values of one or two bytes.
        while at < len(body):
            at += 129 if body[at] >> 4 else 65
    elif mark == 0xC4:  # The short words for frequent values: 16 counts, and then the values.
        while at < len(body):
            at += 17 + sum(body[at + 1 : at + 17])
    elif mark == 0xDD:
        at = 2
    elif mark in _FRAMES:
        at = 6 + 3 * body[5]
    elif mark == 0xDA:
        at = 4 + 2 * body[0]
    else:
        return len(body) <= 64
    return at == len(body)


def _turned(facts: bytes) -> int | None:
    """How a camera was held. Without this, a photo lies on its side."""
    if not facts.startswith(b"Exif\0\0"):
        return None
    tiff = facts[6:]
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    try:
        if order is None:
            return None
        at = struct.unpack(f"{order}I", tiff[4:8])[0]
        for number in range(min(struct.unpack(f"{order}H", tiff[at : at + 2])[0], 200)):
            entry = tiff[at + 2 + number * 12 : at + 14 + number * 12]
            tag, _kind, _count, value = struct.unpack(f"{order}HHIH", entry[:10])
            if tag == 0x0112:
                return value if 1 <= value <= 8 else None
    except struct.error:
        return None
    return None


def _only_turned(value: int) -> bytes:
    tiff = b"MM\0*" + struct.pack(">IHHHIHHI", 8, 1, 0x0112, 3, 1, value, 0, 0)
    facts = b"Exif\0\0" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(facts) + 2) + facts


# -- does a model really see? ---------------------------------------------------------------------

COLOURS = {
    "red": (220, 20, 20), "green": (20, 150, 40), "blue": (30, 60, 220), "yellow": (250, 220, 20),
    "black": (0, 0, 0), "white": (255, 255, 255),
}  # fmt: skip


def striped_picture(names: list[str], *, width: int = 120, height: int = 100) -> Picture:
    """Stripes in these colours, from left to right. Nothing in the file names them."""
    row = b"\0" + b"".join(bytes(COLOURS[name]) * width for name in names)
    head = struct.pack(">IIBBBBB", width * len(names), height, 8, 2, 0, 0, 0)
    parts = [(b"IHDR", head), (b"IDAT", zlib.compress(row * height)), (b"IEND", b"")]
    return picture_of(_PNG + b"".join(_chunk(name, body) for name, body in parts))


def some_colours() -> list[str]:
    """In an order that nobody guesses: "red, green, blue" is what a blind model says."""
    while (names := random.sample(sorted(COLOURS), 4))[:3] == ["red", "green", "blue"]:
        pass
    return names


@contextmanager
def own_temporary_folder(prefix: str) -> Iterator[Path]:
    """A folder for copies of pictures. What a crash has left of an earlier one goes away, too."""
    for old in Path(tempfile.gettempdir()).glob(f"{prefix}*"):
        with suppress(OSError):
            facts = old.lstat()
            mine = facts.st_uid == os.getuid() and stat.S_ISDIR(facts.st_mode)
            if mine and time.time() - facts.st_mtime > 3600:
                shutil.rmtree(old, ignore_errors=True)
    with tempfile.TemporaryDirectory(prefix=prefix) as folder:
        yield Path(folder)
