"""Read the times of the subtitle tracks inside a Matroska file from its index, without reading the video.

The muxer that nearly everyone uses (mkvmerge) writes an index entry for every subtitle block. The index is one small
piece of the file, so this takes two or three requests, also for a file of 50 GB.
"""
from __future__ import annotations

import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

HEAD = 1 << 20
LATEST = 86400  # seconds; a later time is a fault in the file
MOST = 40_000_000  # an index larger than this is not worth the wait
SEGMENT, SEEK_HEAD, INFO, TRACKS, CUES, CLUSTER = 0x18538067, 0x114D9B74, 0x1549A966, 0x1654AE6B, 0x1C53BB6B, 0x1F43B675
SUBTITLE = 0x11

Read = Callable[[int, int], bytes]  # (position, length) -> bytes


@dataclass
class Track:
    number: int
    codec: str = ""
    language: str = "eng"  # the default of the format
    forced: bool = False
    events: list[tuple[float, float | None]] = field(default_factory=list)  # (time, duration if the index has it)

    @property
    def bitmap(self) -> bool:
        """Bitmap subtitles have a separate block that clears the screen, so an event is a start or an end."""
        return not self.codec.startswith("S_TEXT")


def _number(b: bytes, i: int, keep_marker: bool) -> tuple[int, int]:
    """A variable-length number at i. Returns (value, next position)."""
    first = b[i]
    if first == 0:
        raise ValueError("not a Matroska number")
    size = 9 - first.bit_length()
    if i + size > len(b):
        raise IndexError
    value = int.from_bytes(b[i:i + size], "big")
    if not keep_marker:
        value &= (1 << (7 * size)) - 1
        if value == (1 << (7 * size)) - 1:
            value = -1  # unknown size
    return value, i + size


def _children(b: bytes, i: int = 0, end: int | None = None) -> Iterator[tuple[int, int, int]]:
    """(id, start of the content, size) of each element, also of a last one that is cut off."""
    end = len(b) if end is None else min(end, len(b))
    while i < end:
        try:
            kind, i = _number(b, i, True)
            size, i = _number(b, i, False)
        except IndexError:
            return
        yield kind, i, size
        if size < 0:
            return
        i += size


def _uint(b: bytes) -> int:
    return int.from_bytes(b, "big")


@dataclass
class Index:
    tracks: list[Track] = field(default_factory=list)  # the subtitle tracks that the index covers
    fps: float | None = None


def read_index(read: Read) -> Index:
    """The subtitle tracks with their event times. Empty when this is no Matroska file or its index has none."""
    head = read(0, HEAD)
    if head[:4] != b"\x1a\x45\xdf\xa3":
        return Index()
    segment = next((at for kind, at, _ in _children(head) if kind == SEGMENT), None)
    if segment is None:
        return Index()
    places: dict[int, int] = {}
    whole: dict[int, bytes] = {}

    def note(b: bytes, at: int, size: int) -> None:
        for kind, i, n in _children(b, at, at + size):
            if kind == 0x4DBB:
                entry = {k: _uint(b[j:j + m]) for k, j, m in _children(b, i, i + n)}
                if 0x53AB in entry and 0x53AC in entry:
                    places.setdefault(entry[0x53AB], segment + entry[0x53AC])

    for kind, at, size in _children(head, segment):
        if kind == CLUSTER:
            break
        if kind == SEEK_HEAD:
            note(head, at, size)
        elif kind in (INFO, TRACKS, CUES) and 0 <= size <= len(head) - at:
            whole[kind] = head[at:at + size]

    def element(kind: int) -> bytes:
        if kind in whole:
            return whole[kind]
        if kind not in places:
            return b""
        start = read(places[kind], 1 << 16)
        found, at, size = next(_children(start), (0, 0, 0))
        if found != kind or not 0 < size <= MOST:
            return b""
        body = start[at:at + size]
        if len(body) < size:
            body += read(places[kind] + at + len(body), size - len(body))
        return body

    if CUES not in places and SEEK_HEAD in places:  # some files keep a second list of places at the end
        start = read(places[SEEK_HEAD], 1 << 16)
        for kind, at, size in _children(start):
            if kind == SEEK_HEAD:
                note(start, at, size)
            break
    listed = element(TRACKS)
    index = Index(fps=_fps(listed))
    tracks = {t.number: t for t in _tracks(listed)}
    if not tracks:
        return index
    scale = 1_000_000
    info = element(INFO)
    for kind, at, size in _children(info):
        if kind == 0x2AD7B1:
            scale = _uint(info[at:at + size])
    _events(element(CUES), tracks, scale / 1e9)
    index.tracks = [t for t in tracks.values() if t.events]
    return index


def _fps(b: bytes) -> float | None:
    for kind, at, size in _children(b):
        if kind == 0xAE:
            e = {k: _uint(b[i:i + n]) for k, i, n in _children(b, at, at + size) if k in (0x83, 0x23E383)}
            if e.get(0x83) == 1 and e.get(0x23E383):
                return 1e9 / e[0x23E383]
    return None


def _tracks(b: bytes) -> Iterator[Track]:
    for kind, at, size in _children(b):
        if kind != 0xAE:
            continue
        e = {k: b[i:i + n] for k, i, n in _children(b, at, at + size)}
        if _uint(e.get(0x83, b"")) == SUBTITLE:
            language = (e.get(0x22B59C) or b"eng").rstrip(b"\0").decode("ascii", "replace")
            yield Track(_uint(e.get(0xD7, b"")), e.get(0x86, b"").decode("ascii", "replace"), language,
                        bool(_uint(e.get(0x55AA, b""))))


def _events(b: bytes, tracks: dict[int, Track], unit: float) -> None:
    for kind, at, size in _children(b):
        if kind != 0xBB:
            continue
        time = None
        for k, i, n in _children(b, at, at + size):
            if k == 0xB3:
                time = _uint(b[i:i + n]) * unit
            elif k == 0xB7 and time is not None:
                e = {q: _uint(b[j:j + m]) for q, j, m in _children(b, i, i + n)}
                track = tracks.get(e.get(0xF7, 0))
                if track and time < LATEST:
                    track.events.append((time, e[0xB2] * unit if 0xB2 in e else None))
    for t in tracks.values():
        t.events.sort(key=lambda x: x[0])


def web_reader(url: str, headers: dict[str, str]) -> Read:
    def read(position: int, length: int) -> bytes:
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **headers,
                                                       "Range": f"bytes={position}-{position + length - 1}"})
        with urllib.request.urlopen(request, timeout=30) as r:
            if position and r.status != 206:
                raise OSError("this server cannot send a part of a file")
            return r.read(length)
    return read


def file_reader(path: str) -> Read:
    def read(position: int, length: int) -> bytes:
        with open(path, "rb") as f:
            f.seek(position)
            return f.read(length)
    return read
