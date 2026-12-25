"""What a sound, picture or video file is, read from its own header.

No program is started and nothing is decoded. Only the few fields that say how long and how large
it is are read, so a damaged or hostile file can do no more than be called unknown.
"""

from __future__ import annotations

import os
import struct
import wave
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

MEDIA_SUFFIXES = frozenset(
    ".mp4 .mov .m4v .m4a .mp3 .wav .aac .flac .ogg .webm .mkv .avi .gif .png .jpg .jpeg .webp "
    ".heic .tiff .psd .svgz .pdf".split()
)
# What a camera, a phone or a scanner makes, so that it can show a person or a paper.
PHOTO_SUFFIXES = frozenset(
    ".png .jpg .jpeg .jfif .gif .webp .avif .heic .heif .tiff .tif .bmp .psd .raw .dng .cr2 .cr3 "
    ".nef .arw .orf .rw2 .pdf".split()
)
# Kinds that ``read_media`` knows. If it cannot read one of these, the file is broken.
READABLE = frozenset(".mp4 .mov .m4v .m4a .wav .gif .png .jpg .jpeg".split())
_BOXES = frozenset({b"moov", b"trak", b"mdia"})
MAX_BOXES = 5000


@dataclass(frozen=True)
class Media:
    seconds: float | None = None
    width: int | None = None
    height: int | None = None
    video: bool = False
    audio: bool = False
    subtitles: bool = False

    def __str__(self) -> str:
        parts = [f"{self.seconds:.1f} seconds"] if self.seconds is not None else []
        if self.width and self.height:
            parts.append(f"{self.width}x{self.height}")
        kinds = (("video", self.video), ("sound", self.audio), ("subtitles", self.subtitles))
        return ", ".join([*parts, *(name for name, there in kinds if there)])


def read_media(path: Path) -> Media | None:
    """The facts about ``path``, or ``None`` if its kind is not known here."""
    suffix = path.suffix.lower()
    try:
        if suffix in {".mp4", ".mov", ".m4v", ".m4a"}:
            return _mp4(path)
        if suffix == ".wav":
            with wave.open(str(path), "rb") as sound:
                return Media(seconds=sound.getnframes() / (sound.getframerate() or 1), audio=True)
        with path.open("rb") as stream:
            return _picture(stream)
    except (OSError, EOFError, ValueError, IndexError, struct.error, wave.Error):
        return None
    except ZeroDivisionError:
        return None


def _picture(stream: BinaryIO) -> Media | None:
    head = stream.read(32)
    if head.startswith(b"\x89PNG\r\n\x1a\n") and head[12:16] == b"IHDR":
        width, height = struct.unpack(">II", head[16:24])
        return Media(width=width, height=height)
    if head[:6] in {b"GIF87a", b"GIF89a"}:
        width, height = struct.unpack("<HH", head[6:10])
        return Media(width=width, height=height)
    if head.startswith(b"\xff\xd8"):
        stream.seek(2)
        for _step in range(200):
            mark = stream.read(4)
            if len(mark) < 4 or mark[0] != 0xFF:
                return None
            size = struct.unpack(">H", mark[2:])[0]
            if mark[1] in {0xC0, 0xC1, 0xC2, 0xC3}:
                height, width = struct.unpack(">xHH", stream.read(5))
                return Media(width=width, height=height)
            stream.seek(size - 2, os.SEEK_CUR)
    return None


def _boxes(stream: BinaryIO, end: int) -> Iterator[tuple[bytes, int, int]]:
    """Name, start and end of the content of each box up to ``end``, also of those inside."""
    for _step in range(MAX_BOXES):
        at = stream.tell()
        if at + 8 > end:
            return
        size, name = struct.unpack(">I4s", stream.read(8))
        start = at + 8
        if size == 1:
            size, start = struct.unpack(">Q", stream.read(8))[0], at + 16
        stop = end if size == 0 else at + size
        if stop < start or stop > end:
            return
        yield name, start, stop
        stream.seek(start if name in _BOXES else stop)


def _mp4(path: Path) -> Media | None:
    seconds = None
    width = height = 0
    kinds: set[bytes] = set()
    with path.open("rb") as stream:
        for name, start, stop in _boxes(stream, path.stat().st_size):
            stream.seek(start)
            body = stream.read(min(stop - start, 120))
            if name == b"mvhd":
                long = body[0] == 1
                scale, length = struct.unpack(
                    ">IQ" if long else ">II", body[20:32] if long else body[12:20]
                )
                seconds = length / scale
            elif name == b"tkhd":
                w, h = struct.unpack(">II", body[88:96] if body[0] == 1 else body[76:84])
                width, height = max(width, w >> 16), max(height, h >> 16)
            elif name == b"hdlr":
                kinds.add(body[8:12])
            stream.seek(start if name in _BOXES else stop)
    if seconds is None:
        return None
    return Media(
        seconds=seconds,
        width=width or None,
        height=height or None,
        video=b"vide" in kinds,
        audio=b"soun" in kinds,
        subtitles=bool(kinds & {b"sbtl", b"subt", b"text"}),
    )
