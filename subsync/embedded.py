"""Fit a subtitle to the times of a subtitle track that is inside the video file.

The language does not matter: a translation starts its lines at nearly the same moments. The whole file is compared, so
this is quicker and sharper than listening.
"""
from __future__ import annotations

import numpy as np

from .align import MAX_OFFSET, RATIO_PRICE, RATIOS, STEP, Fit, Window, _curve, _supported_path
from .mkv import Track
from .subtitles import Cue

SPAN = 150.0       # seconds per window
FEW = 80           # a track with fewer events holds only signs or foreign lines
MIN_Z = 7.0        # 300 wrong pairs scored at most 4.1, 1022 right ones at least 11.2 (tests/tracks.py)
CLOSE = 0.25       # seconds; how near two starts must be to count as the same line
CLEAR_GAP = 0.2    # a bitmap event this short before the next one only clears the screen


def starts_of(track: Track) -> np.ndarray:
    times = np.unique([t for t, _ in track.events])
    if track.bitmap and len(times) > 1:
        times = times[np.append(np.diff(times) > CLEAR_GAP, True)]
    return times


def choose(tracks: list[Track]) -> list[Track]:
    """The usable tracks, best first. Bitmap tracks come from the same disc as the picture, text is often added later."""
    full = [t for t in tracks if not t.forced and len(t.events) >= FEW]
    most = max((len(starts_of(t)) for t in full), default=0)
    full = [t for t in full if len(starts_of(t)) >= most * 0.4]
    return sorted(full, key=lambda t: not t.bitmap)


def confirmed(tracks: list[Track]) -> bool:
    """Whether a second track has the same timing. Then a subtitle that does not fit is wrong, not the reference."""
    first = starts_of(tracks[0])
    for t in tracks[1:4]:
        other = fit(first, [Cue(at, at + 1, "line") for at in starts_of(t)])
        if other.ok and len(other.pieces) == 1 and abs(other.pieces[0][1]) < 0.5:
            return True
    return False


def _bumps(times: np.ndarray, t0: float, frames: int) -> np.ndarray:
    """A curve with a small triangle at each time."""
    hits = np.zeros(frames)
    at = np.round((times - t0) / STEP).astype(int)
    hits[at[(at >= 0) & (at < frames)]] = 1.0
    half = int(CLOSE / STEP)
    shape = 1 - np.abs(np.arange(-half, half + 1)) / (half + 1)
    return np.clip(np.convolve(hits, shape, "same"), 0, 1)


def _miss(times: np.ndarray, reference: np.ndarray) -> np.ndarray:
    """Distance to the nearest reference time, with its sign."""
    i = np.clip(np.searchsorted(reference, times), 1, len(reference) - 1)
    before, after = reference[i - 1] - times, reference[i] - times
    return np.where(np.abs(before) < np.abs(after), before, after)


def _closeness(times: np.ndarray, reference: np.ndarray) -> np.ndarray:
    """1 for a time that is on a reference time, 0 for one that is CLOSE or more away."""
    return np.clip(1 - np.abs(_miss(times, reference)) / CLOSE, 0, 1)


def fit(reference: np.ndarray, cues: list[Cue]) -> Fit:
    """reference holds the start times of the embedded lines, in order."""
    lines = np.unique([c.start for c in cues if c.spoken])
    if len(lines) < 10 or len(reference) < 10:
        return Fit(False, 0.0)
    reach = int(MAX_OFFSET / STEP)
    count = max(int(np.ceil((reference[-1] + 1) / SPAN)), 1)
    windows = [Window(i * SPAN, _bumps(reference, i * SPAN, int(SPAN / STEP))) for i in range(count)]

    def signal(times, ratio, t0, frames):
        return _bumps(times * ratio, t0, frames)

    best = None
    for ratio in RATIOS:
        curves = np.stack([_curve(w, lines, ratio, reach, signal) for w in windows])
        total, path, lone = _supported_path(curves)
        heard = int(np.sum(curves.any(axis=1)))
        z = total / np.sqrt(max(heard, 1))
        rank = z - (RATIO_PRICE if ratio != 1.0 else 0.0)
        if best is None or rank > best[0]:
            best = (rank, z, ratio, path, heard, lone)
    _, z, ratio, path, heard, lone = best
    if z < MIN_Z or heard < 2:
        return Fit(False, z, windows_used=count, lone=lone)
    lines = lines * ratio
    pieces: list[tuple[float, float]] = []
    first = 0
    for i in range(1, count + 1):
        if i < count and path[i] == path[first]:
            continue
        offset = (path[first] - reach) * STEP
        here = lines[(lines + offset >= first * SPAN) & (lines + offset < i * SPAN)] + offset
        miss = _miss(here, reference)
        if np.any(np.abs(miss) < CLOSE):
            offset += float(np.median(miss[np.abs(miss) < CLOSE]))
        if pieces:
            since = _split(lines, reference, pieces[-1][1], offset, (first - 1) * SPAN, (first + 1) * SPAN)
            pieces.append((since, offset))
        else:
            pieces.append((0.0, offset))
        first = i
    return Fit(True, z, ratio, pieces, windows_used=count, lone=lone)


def _split(lines: np.ndarray, reference: np.ndarray, old: float, new: float, begin: float, end: float) -> float:
    """The video time, under the old offset, from which the new offset meets the reference better."""
    here = lines[(lines + old >= begin) & (lines + old < end)]
    if not len(here):
        return begin
    gain = _closeness(here + old, reference) - _closeness(here + new, reference)
    total = np.concatenate(([0.0], np.cumsum(gain)))  # what it earns when the lines before k keep the old offset
    # A line that meets neither offset leaves a tie. A jump mostly lies in a pause, so the longest pause wins.
    pause = np.diff(np.concatenate(([begin], here + old, [end])))
    k = int(np.argmax(np.where(total >= total.max() - 0.5, pause, -1.0)))
    if k == len(here):
        return end
    return float(here[k] + old - (0.01 if k == 0 else (here[k] - here[k - 1]) / 2))
