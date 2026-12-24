"""Accuracy of embedded.fit on real subtitle tracks. Run: python -m tests.tracks

It needs track lists of several videos, saved with pickle as data/bench/tracks*.pkl (mkv.read_index(...).tracks). Each
text track plays the part of a downloaded subtitle: with seeded faults for its own video, and as it is for another one.
"""
import glob
import pickle
import time

from subsync import embedded
from subsync.align import apply
from subsync.subtitles import Cue
from tests.bench import faults, warp

films = []
for path in sorted(glob.glob("data/bench/tracks*.pkl")):
    with open(path, "rb") as f:
        films.append(pickle.load(f))


def as_subtitles(tracks):
    text = [(t, [Cue(at, at + (length or 2), "some words") for at, length in t.events]) for t in tracks if not t.bitmap]
    return text or [(t, [Cue(at, at + 2, "some words") for at in embedded.starts_of(t)]) for t in embedded.choose(tracks)]


minimum, embedded.MIN_Z = embedded.MIN_Z, 0
wrong, right, bad, slowest = [], [], [], 0
for a, film in enumerate(films):
    references = embedded.choose(film)
    for ref in (references[0], references[-1]):
        times = embedded.starts_of(ref)
        for b, other in enumerate(films):
            for track, cues in as_subtitles(other):
                if a != b:
                    wrong.append((round(float(embedded.fit(times, cues).z), 1), a, b, track.language))
                    continue
                if track is ref:
                    continue
                own = embedded.fit(times, cues).pieces[0][1]  # a track can have a small offset of its own
                for label, f in faults(3000).items():
                    broken = warp(cues, f)
                    started = time.monotonic()
                    result = embedded.fit(times, broken)
                    slowest = max(slowest, time.monotonic() - started)
                    kept = [c for c in cues if f(c.start) is not None and f(c.end) is not None and f(c.start) >= 0]
                    fixed = apply(broken, result)
                    good = 0.0
                    if len(fixed) == len(kept):
                        good = sum(abs(x.start - y.start - own) <= 0.3 for x, y in zip(fixed, kept)) / len(kept)
                    right.append(float(result.z))
                    if good < 0.97 or result.z < minimum:
                        bad.append((label, a, ref.number, track.language, track.number, round(good, 2), result.describe()))
wrong.sort(reverse=True)
print("wrong pairs", len(wrong), "highest", wrong[:6])
print("right pairs", len(right), "lowest", [round(x, 1) for x in sorted(right)[:10]])
print(f"slowest fit {slowest:.1f} s, right pairs that are not good: {len(bad)}")
for x in bad[:25]:
    print(" ", x)
