"""Try the syncer on the streams that Stremio played last on this PC. Prints no links and no file names.

Run: python -m tests.check_history [count]
"""
import json
import sys
import time

from subsync import stremio
from subsync.engine import Video
from subsync.localstorage import read_items
from subsync.server import _fetch
from subsync.subtitles import parse

count = int(sys.argv[1]) if len(sys.argv) > 1 else 3
folder = stremio.storage_folders()[0]
items = json.loads(read_items(folder, ["streams"])["streams"])["items"]
items.sort(key=lambda x: x[1]["_mtime"], reverse=True)
language = stremio.subtitle_language()
addons = [a for a in stremio.subtitle_addons(11490) if a["base"]]
print("subtitle addons:", [a["name"] for a in addons], "| language:", language)
for n, (key, value) in enumerate(items[:count], 1):
    hints = value["stream"].get("behaviorHints") or {}
    extra = {"filename": hints.get("filename")}
    stream = stremio.find_stream(key["videoId"], extra, wait=0)
    print(f"\nvideo {n} ({value['type']}): stream {'found, ' + stream.source if stream else 'NOT found'}")
    if not stream:
        continue
    video = Video(stream.url, stream.headers)
    started = time.monotonic()
    try:
        done = video.prepare()
    except Exception as e:
        print("  could not be read:", type(e).__name__)
        continue
    print(f"  {done}, {time.monotonic() - started:.1f} s")
    subs = [s for a in addons for s in stremio.ask_addon(a, value["type"], key["videoId"], "") if s.get("lang") == language]
    for s in subs[:4]:
        t = time.monotonic()
        try:
            result = video.sync(parse(_fetch(s["url"]), video.fps))
            print(f"  {result.describe()} | {result.windows_used} windows, {time.monotonic() - t:.1f} s")
        except Exception as e:
            print("  subtitle failed:", type(e).__name__, e if isinstance(e, ValueError) else "")
