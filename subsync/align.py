"""Fit a subtitle to the speech heard in a few windows of the video.

Model: video_time = ratio * subtitle_time + offset, where the offset can change between windows (another cut, an
advert break). For each window and ratio the speech curve is correlated with the subtitle's on/off curve over all
offsets. Each correlation is expressed in standard deviations of its own background, so windows can be added up.
Dynamic programming then picks one offset per window and pays a price for each change.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .subtitles import Cue

STEP = 0.032  # seconds per frame, the frame length of the speech detector
MAX_OFFSET = 180.0
_FILM, _PAL = 24000 / 1001, 25.0
RATIOS = (1.0, _PAL / _FILM, _FILM / _PAL, 24 / _FILM, _FILM / 24, _PAL / 24, 24 / _PAL)
MIN_Z = 6.0          # evidence to touch a subtitle; 1120 wrong pairs scored at most 5.4 (tests/negatives.py)
SMALL_SHIFT = 6.0    # seconds; a plain shift this small is common and does little harm when wrong, so it
SMALL_Z = 5.0        # needs less evidence: 1 of 3360 wrong pairs passed
RATIO_PRICE = 0.6    # a speed change must beat plain speed by this much
SUPPORT = 2.0        # what a window must score at an offset to count as a witness for it
SPLIT_PRICE = 7.0    # a jump inside the file must earn this much,
SPLIT_PER_S = 1 / 12 # and this much more per second of its size, because large jumps are rare


@dataclass
class Window:
    start: float          # seconds in the video
    speech: np.ndarray    # speech probability per frame

    @property
    def end(self) -> float:
        return self.start + len(self.speech) * STEP


@dataclass
class Fit:
    ok: bool
    z: float
    ratio: float = 1.0
    # (video time from which it counts, offset in seconds)
    pieces: list[tuple[float, float]] = field(default_factory=lambda: [(0.0, 0.0)])
    # (end of the last window before a jump, start of the first window after it)
    gaps: list[tuple[float, float]] = field(default_factory=list)
    windows_used: int = 0
    lone: bool = False  # a window pointed to another offset, but no second window agreed with it

    def describe(self) -> str:
        if not self.ok:
            return f"no reliable fit (score {self.z:.1f}), original kept"
        text = " then ".join(f"{o:+.2f} s" for _, o in self.pieces)
        if abs(self.ratio - 1) > 1e-6:
            text += f", speed x{1 / self.ratio:.4f}"
        return f"{text} (score {self.z:.1f})"


def _activity(cues: list[Cue], ratio: float, t0: float, frames: int) -> np.ndarray:
    """Fraction of each frame that a subtitle covers, for frames that start at t0."""
    edges = np.zeros(frames + 1)
    a = np.clip((np.array([c.start for c in cues]) * ratio - t0) / STEP, 0, frames)
    b = np.clip((np.array([c.end for c in cues]) * ratio - t0) / STEP, 0, frames)
    cover = np.zeros(frames + 2)
    for x, sign in ((a, 1.0), (b, -1.0)):
        i = x.astype(int)
        frac = x - i
        np.add.at(cover, i, sign * (1 - frac))
        np.add.at(cover, i + 1, sign * frac)
    edges = np.cumsum(cover)[:frames]
    return np.clip(edges, 0, 1)


def _curve(w: Window, cues, ratio: float, reach: int, signal=_activity) -> np.ndarray:
    """Correlation in standard deviations. Index k means offset = (k - reach) * STEP."""
    n = len(w.speech)
    x = w.speech - w.speech.mean()
    if x.std() < 0.05:
        return np.zeros(2 * reach + 1)  # silence or constant noise tells nothing
    # offset o puts subtitle time s at s*ratio + o, so frame t of the video sees the subtitle at t - o
    s = signal(cues, ratio, w.start - reach * STEP, n + 2 * reach)
    size = 1 << int(np.ceil(np.log2(len(s) + n)))
    raw = np.fft.irfft(np.fft.rfft(s, size) * np.conj(np.fft.rfft(x, size)), size)[:2 * reach + 1]
    c1 = np.concatenate(([0.0], np.cumsum(s)))
    c2 = np.concatenate(([0.0], np.cumsum(s * s)))
    mean = (c1[n:] - c1[:-n]) / n
    var = (c2[n:] - c2[:-n]) / n - mean ** 2
    rho = raw / (n * x.std() * np.sqrt(np.maximum(var, 0.02)))
    rho = rho[::-1]
    spread = rho.std()
    if spread < 1e-9:
        return np.zeros(2 * reach + 1)
    # Few independent samples make a curve look peaky, so its spread has a floor.
    return (rho - rho.mean()) / max(spread, 0.06)


def _running_best(v: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    top = np.maximum.accumulate(v)
    return top, np.maximum.accumulate(np.where(v >= top, np.arange(len(v)), 0))


def _path(curves: np.ndarray) -> tuple[float, list[int]]:
    """Best sum over windows with a price per change of offset. Returns (sum, offset index per window)."""
    best = curves[0].copy()
    slope = np.arange(len(best)) * STEP * SPLIT_PER_S
    back = []
    for c in curves[1:]:
        # For each offset: the best place to jump from, from below and from above.
        up, i_up = _running_best(best + slope)
        down, i_down = _running_best((best - slope)[::-1])
        up, down, i_down = up - slope, down[::-1] + slope, len(best) - 1 - i_down[::-1]
        moved = np.maximum(up, down) - SPLIT_PRICE
        came = np.where(best >= moved, np.arange(len(best)), np.where(up >= down, i_up, i_down))
        back.append(came)
        best = np.maximum(best, moved) + c
    k = int(best.argmax())
    total, path = float(best[k]), [k]
    for came in reversed(back):
        k = int(came[k])
        path.append(k)
    return total, path[::-1]


def _supported_path(curves: np.ndarray) -> tuple[float, list[int], bool]:
    """Like _path, but each offset needs two windows that agree. One window alone can match by chance."""
    curves = curves.copy()
    lone = False
    while True:
        total, path = _path(curves)
        groups: list[list[int]] = [[0]]
        for i in range(1, len(path)):
            groups[-1].append(i) if path[i] == path[i - 1] else groups.append([i])
        weak = [g for g in groups if sum(curves[i][path[i]] >= SUPPORT for i in g) < 2]
        if len(groups) == 1 or not weak:
            return total, path, lone
        for g in weak:
            for i in g:
                curves[i] = 0.0
        lone = True


def _refine(windows: list[Window], cues: list[Cue], ratio: float, offset: float) -> float:
    """Shift by up to 0.6 s so that subtitle starts meet the moments at which speech starts."""
    starts = np.array([c.start for c in cues]) * ratio + offset
    shifts = np.arange(-0.6, 0.6001, 0.02)
    gain = np.zeros(len(shifts))
    used = 0
    for w in windows:
        smooth = np.concatenate(([0.0], np.cumsum(w.speech)))
        def mean(a, b):
            grid = np.arange(len(smooth)) * STEP
            return (np.interp(b, grid, smooth) - np.interp(a, grid, smooth)) * STEP / (b - a)
        inside = starts[(starts > w.start + 1.5) & (starts < w.end - 1.5)] - w.start
        used += len(inside)
        for i, d in enumerate(shifts):
            t = inside + d
            gain[i] += float(np.sum(mean(t, t + 0.4) - mean(t - 0.4, t)))
    if used < 8 or gain.max() <= 0:
        return offset
    weight = np.clip(gain - 0.9 * gain.max(), 0, None)
    return offset + float((weight * shifts).sum() / weight.sum())


def fit(windows: list[Window], cues: list[Cue]) -> Fit:
    windows = sorted(windows, key=lambda w: w.start)
    spoken = [c for c in cues if c.spoken]
    if not windows or len(spoken) < 10:
        return Fit(False, 0.0, windows_used=len(windows))
    reach = int(MAX_OFFSET / STEP)
    best = None
    for ratio in RATIOS:
        curves = np.stack([_curve(w, spoken, ratio, reach) for w in windows])
        total, path, lone = _supported_path(curves)
        heard = int(np.sum(curves.any(axis=1)))
        z = total / np.sqrt(max(heard, 1))
        rank = z - (RATIO_PRICE if ratio != 1.0 else 0.0)
        if best is None or rank > best[0]:
            best = (rank, z, ratio, path, heard, lone)
    _, z, ratio, path, heard, lone = best
    small = ratio == 1.0 and len(set(path)) == 1 and abs(path[0] - reach) * STEP <= SMALL_SHIFT
    if z < (min(SMALL_Z, MIN_Z) if small else MIN_Z) or heard < 2:
        return Fit(False, z, windows_used=len(windows), lone=lone)
    groups: list[list[int]] = [[0]]
    for i in range(1, len(path)):
        if path[i] == path[i - 1]:
            groups[-1].append(i)
        else:
            groups.append([i])
    pieces, gaps = [], []
    for g in groups:
        offset = _refine([windows[i] for i in g], spoken, ratio, (path[g[0]] - reach) * STEP)
        if pieces:
            lo, hi = windows[g[0] - 1].end, windows[g[0]].start
            gaps.append((lo, hi))
            pieces.append((_quiet_spot(spoken, ratio, pieces[-1][1], lo, hi), offset))
        else:
            pieces.append((0.0, offset))
    return Fit(True, z, ratio, pieces, gaps, len(windows), lone)


def _quiet_spot(cues: list[Cue], ratio: float, offset: float, lo: float, hi: float) -> float:
    """The middle of the longest pause between subtitles in the gap where the jump happened."""
    marks = [lo] + [t for c in cues for t in (c.start * ratio + offset, c.end * ratio + offset) if lo < t < hi] + [hi]
    i = max(range(0, len(marks) - 1), key=lambda i: marks[i + 1] - marks[i])
    return (marks[i] + marks[i + 1]) / 2


def apply(cues: list[Cue], result: Fit) -> list[Cue]:
    if not result.ok:
        return cues
    out = []
    for c in cues:
        offset = result.pieces[0][1]
        previous = offset
        for since, o in result.pieces[1:]:
            if c.start * result.ratio + previous >= since:
                offset = o
            previous = o
        start, end = c.start * result.ratio + offset, c.end * result.ratio + offset
        if end > 0:
            out.append(Cue(max(start, 0.0), end, c.text))
    out.sort(key=lambda c: c.start)
    return out
