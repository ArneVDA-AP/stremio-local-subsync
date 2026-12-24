"""Subtitle files: decode, parse, retime, write. The output is always UTF-8 SRT, which every player reads."""
from __future__ import annotations

import gzip
import io
import re
import zipfile
from dataclasses import dataclass

import pysubs2
from charset_normalizer import from_bytes

EXTENSIONS = (".srt", ".vtt", ".ass", ".ssa", ".sub", ".txt")
_NOT_SPEECH = re.compile(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}|<[^>]*>|^\s*[A-Z][A-Z .'-]+:", re.M)
_CREDITS = re.compile(r"opensubtitles|subscene|addic7ed|www\.|https?:|\.(com|org|net)\b|sync(ed|hronized)? (and|by|&)", re.I)


@dataclass
class Cue:
    start: float  # seconds
    end: float
    text: str

    @property
    def spoken(self) -> bool:
        """False for sound descriptions, lyrics and credits, which do not coincide with speech."""
        if "♪" in self.text or "♫" in self.text or _CREDITS.search(self.text):
            return False
        return bool(re.search(r"\w", _NOT_SPEECH.sub("", self.text)))


def _unpack(data: bytes) -> bytes:
    if data[:2] == b"\x1f\x8b":
        return gzip.decompress(data)
    if data[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if n.lower().endswith(EXTENSIONS)]
            if not names:
                raise ValueError("the zip holds no subtitle file")
            return z.read(names[0])
    return data


def decode(data: bytes) -> str:
    data = _unpack(data)
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(bom):
            return data.decode(enc, "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        best = from_bytes(data).best()
        return str(best) if best else data.decode("cp1252", "replace")


def parse(data: bytes, fps: float | None = None) -> list[Cue]:
    text = decode(data).replace("\r\n", "\n").replace("\r", "\n")
    try:
        subs = pysubs2.SSAFile.from_string(text)
    except pysubs2.exceptions.UnknownFPSError:
        subs = pysubs2.SSAFile.from_string(text, fps=fps or 23.976)
    cues = []
    for e in subs:
        if e.is_comment or e.is_drawing:
            continue
        body = e.plaintext.strip() if subs.format in ("ass", "ssa") else pysubs2_to_srt(e.text)
        if body and e.end > e.start >= 0:
            cues.append(Cue(e.start / 1000, e.end / 1000, body))
    if not cues:
        raise ValueError("no subtitle lines found")
    cues.sort(key=lambda c: c.start)
    return cues


def pysubs2_to_srt(text: str) -> str:
    """Keep italics, bold and underline as SRT tags. Drop other override tags."""
    text = re.sub(r"\{\\([ibu])1\}", r"<\1>", text)
    text = re.sub(r"\{\\([ibu])0\}", r"</\1>", text)
    text = re.sub(r"\{\\[^}]*\}", "", text)
    text = text.replace(r"\N", "\n").replace(r"\n", "\n").replace(r"\h", " ")
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def _stamp(t: float) -> str:
    ms = max(0, round(t * 1000))
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def to_srt(cues: list[Cue]) -> bytes:
    parts = [f"{i}\n{_stamp(c.start)} --> {_stamp(c.end)}\n{c.text}\n" for i, c in enumerate(cues, 1)]
    return "\n".join(parts).encode("utf-8")
