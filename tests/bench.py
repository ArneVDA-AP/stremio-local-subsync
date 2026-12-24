"""Accuracy check on public-domain films from archive.org. Needs the network. Run: python -m tests.bench

Truth: a subtitle that belongs to the exact file. Each film gets that subtitle with a seeded fault, all the English
OpenSubtitles files for the film, and the subtitle of another film (which must be refused).
"""
from __future__ import annotations

import pickle
import random
import re
import statistics
import sys
import time
import urllib.parse
from pathlib import Path

from subsync import stremio
from subsync.align import apply
from subsync.engine import Video
from subsync.server import _fetch
from subsync.subtitles import Cue, parse

FILMS = {
    "friday": ("tt0032599", "his_girl_friday/his_girl_friday.mp4", "his_girl_friday/his_girl_friday.asr.srt"),
    "charade": ("tt0056923", "charade_fhd/charade_fhd.mp4", "charade_fhd/charade_fhd.srt"),
    "stranger": ("tt0038991", "TheStranger720p/TheStranger720p.mp4", "TheStranger720p/TheStranger720p.asr.srt"),
    "doa": ("tt0042369", "D.o.a.VideoQualityUpgrade/D.o.a.VideoQualityUpgrade.mp4", "D.o.a.VideoQualityUpgrade/D.o.a.VideoQualityUpgrade.asr.srt"),
    "detour": ("tt0037638", "Detour/Detour.mp4", "Detour/Detour.asr.srt"),
    "livingdead": ("tt0063350", "NightOfTheLivingDead1968-Restored/Notld1968Restoration-desktop.mp4",
                   "NightOfTheLivingDead1968-Restored/Notld1968Restoration-desktop.asr.srt"),
}
BASE = "https://archive.org/download/"
CACHE = Path(__file__).resolve().parent.parent / "data" / "bench"


def warp(cues, f):
    return [Cue(f(c.start), f(c.end), c.text) for c in cues if f(c.start) is not None and f(c.end) is not None and f(c.start) >= 0]


def faults(duration):
    half = duration * 0.47
    return {
        "none": lambda t: t,
        "shift +37.4 s": lambda t: t + 37.4,
        "shift -3.2 s": lambda t: t - 3.2,
        "PAL speed": lambda t: t * 24000 / 1001 / 25,
        "23.976 as 24, +5 s": lambda t: t * 24000 / 1001 / 24 + 5,
        "25 s missing halfway": lambda t: t if t < half else (None if t < half + 25 else t - 25),
        "advert break 90 s": lambda t: t if t < half else t + 90,
    }


def words(text):
    return re.findall(r"[a-z']+", re.sub(r"<[^>]*>|\[[^\]]*\]|\([^)]*\)", "", text.lower()))


def errors_by_text(cues, truth):
    """Start time differences of lines whose first words occur in both files, once within 200 s."""
    index = {}
    for c in truth:
        w = words(c.text)
        if len(w) >= 3:
            index.setdefault(tuple(w[:3]), []).append(c.start)
    out = []
    for c in cues:
        w = words(c.text)
        near = [t for t in index.get(tuple(w[:3]), []) if abs(t - c.start) < 200] if len(w) >= 3 else []
        if len(near) == 1:
            out.append(c.start - near[0])
    return out


def summary(err):
    if len(err) < 8:
        return "too few matching lines"
    good = sum(abs(e) <= 0.7 for e in err) / len(err)
    return f"median {statistics.median(err):+6.2f} s, within 0.7 s {good:4.0%} of {len(err)}"


def main() -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    names = sys.argv[1:] or list(FILMS)
    truth = {n: parse(_fetch(BASE + urllib.parse.quote(FILMS[n][2]))) for n in FILMS}
    for name in names:
        imdb, video_path, _ = FILMS[name]
        saved = CACHE / f"{name}.pickle"
        video = Video(BASE + video_path)
        if saved.exists():
            video.speech.__dict__.update(pickle.loads(saved.read_bytes()))
            video._opened = video._prepared = True
        started = time.monotonic()
        video.listen(1)
        print(f"\n== {name}: {video.speech.duration:.0f} s, {len(video.speech.windows)} windows of {video.speech.length:.0f} s, "
              f"{time.monotonic() - started:.1f} s to listen {video.speech.errors or ''}")
        for label, f in faults(video.speech.duration).items():
            broken = warp(truth[name], f)
            t = time.monotonic()
            result = video.sync(broken)
            fixed = apply(broken, result)
            kept = [c for c in truth[name] if f(c.start) is not None and f(c.end) is not None and f(c.start) >= 0]
            err = [a.start - b.start for a, b in zip(fixed, kept)] if len(fixed) == len(kept) else errors_by_text(fixed, truth[name])
            print(f"  {label:22} {summary(err)} | {result.describe()} [{time.monotonic() - t:.1f} s]")
        other = random.Random(name).choice([n for n in FILMS if n != name])
        result = video.sync(truth[other])
        print(f"  WRONG FILM {other:11} {'ACCEPTED, FAULT' if result.ok else 'refused'} | {result.describe()}")
        addon = {"base": "https://opensubtitles-v3.strem.io", "types": [], "idPrefixes": []}
        for s in [s for s in stremio.ask_addon(addon, "movie", imdb, "") if s.get("lang") == "eng"][:6]:
            try:
                cues = parse(_fetch(s["url"]))
            except Exception as e:
                print("  OpenSubtitles file failed:", type(e).__name__)
                continue
            result = video.sync(cues)
            print(f"  OS {s['id']:>10}  before: {summary(errors_by_text(cues, truth[name]))}\n"
                  f"                 after:  {summary(errors_by_text(apply(cues, result), truth[name]))} | {result.describe()}")
        state = {k: v for k, v in video.speech.__dict__.items() if k != "_lock"}
        saved.write_bytes(pickle.dumps(state))


if __name__ == "__main__":
    main()
