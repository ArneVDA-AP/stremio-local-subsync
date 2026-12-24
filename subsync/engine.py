"""Combine speech windows and a subtitle into a synced subtitle. Listens to more of the video only when needed."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from . import embedded, mkv
from .align import MIN_Z, Fit, fit
from .audio import ROUNDS, SpeechMap
from .subtitles import Cue

log = logging.getLogger("subsync")
SURE = 10.0
DOUBT = 4.5  # wrong subtitles rarely reach this, so a refused one above it deserves the last, longest round
MAX_EXTRA_ROUNDS = 5


class Video:
    """One playing video. Syncs of different subtitles share its speech windows."""

    def __init__(self, url: str, headers: dict[str, str] | None = None) -> None:
        self.speech = SpeechMap(url, headers)
        self._lock = threading.Lock()
        self._opened = False
        self._prepared = False
        self.tracks: list[mkv.Track] = []  # subtitle tracks inside the file, best first
        self.trusted = False               # two of those tracks agree
        self.fps: float | None = None

    def prepare(self) -> str:
        """Read the index of the file. Without subtitle tracks in it, listen to the first places. Says what was done."""
        with self._lock:
            if not self._prepared:
                self._prepared = True
                self.speech.resolve()
                try:
                    url = self.speech.url
                    read = mkv.web_reader(url, self.speech.headers) if url.startswith("http") else mkv.file_reader(url)
                    index = mkv.read_index(read)
                    self.fps, self.tracks = index.fps, embedded.choose(index.tracks)
                    self.trusted = len(self.tracks) > 1 and embedded.confirmed(self.tracks)
                except Exception as e:  # a strange file must not stop the sync, the sound is still there
                    log.warning("the index of the video could not be read: %s", type(e).__name__)
        if self.tracks:
            t = self.tracks[0]
            return f"{len(self.tracks)} subtitle tracks inside the file, uses {t.codec} {t.language}, {'' if self.trusted else 'not '}confirmed"
        self.listen(1)
        self.fps = self.fps or self.speech.fps
        return f"heard {len(self.speech.windows)} windows of {self.speech.length:.0f} s {self.speech.errors or ''}"

    def listen(self, rounds: int) -> None:
        """Make sure that the first rounds were heard. Places that were heard before are skipped."""
        with self._lock:
            if not self._opened:
                self.speech.open()
                self._opened = True
            for places in ROUNDS[:rounds]:
                self.speech.listen(places)

    def sync(self, cues: list[Cue], report: Callable[[Fit], None] = lambda _: None) -> Fit:
        """report gets each fit on the way, so that a caller in a hurry can use the best one so far."""
        self.prepare()
        if self.tracks:
            inside = embedded.fit(embedded.starts_of(self.tracks[0]), cues)
            if inside.ok or self.trusted:
                report(inside)
                return inside

        def attempt() -> Fit:
            result = fit(self.speech.snapshot(), cues)
            report(result)
            return result

        result = attempt() if self.speech.snapshot() else None
        for rounds in range(1, len(ROUNDS) + 1):
            if result and result.ok and result.z >= SURE and not result.lone:
                break
            if rounds == len(ROUNDS) and not DOUBT < result.z < MIN_Z:
                break
            self.listen(rounds)
            result = attempt()
        # A jump lies somewhere between two windows. Listen in between until its place is known well enough.
        for _ in range(MAX_EXTRA_ROUNDS):
            wide = [(lo, hi) for lo, hi in result.gaps if hi - lo > self.speech.length * 0.75]
            if not result.ok or not wide:
                break
            before = len(self.speech.snapshot())
            with self._lock:
                self.speech.listen_at([(lo + hi) / 2 for lo, hi in wide])
            if len(self.speech.snapshot()) == before:
                break
            result = attempt()
        return result
