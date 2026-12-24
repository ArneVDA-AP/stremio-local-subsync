"""The local Stremio addon. Start with: python -m subsync.server"""
from __future__ import annotations

import argparse
import hashlib
import html
import http.client
import json
import logging
import re
import threading
import time
import traceback
import urllib.parse
import urllib.request
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout, wait
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import stremio
from .align import Fit, apply
from .engine import Video
from .subtitles import EXTENSIONS, MAX_BYTES, Cue, parse, to_srt

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = {
    "id": "local.subsync",
    "version": "1.2.0",
    "name": "SubSync",
    "description": "Aligns the subtitles of your other addons to the video that you play. Runs on this PC.",
    "resources": ["subtitles"],
    "types": ["movie", "series", "anime", "other"],
    "catalogs": [],
}
ANSWER_WITHIN = 8   # seconds; Stremio's server gives up on a subtitle after 10
HOLD_LIST = 60      # seconds at most that the list waits for the first subtitles to be synced
HOLD_SLOW = 25      # after this many seconds a first good fit is enough
SYNC_AHEAD = 2      # subtitles in the user's language that are synced before the list appears
PER_LANGUAGE = 3    # subtitles per language in the list, the first ones that the addons give
KEEP_DAYS = 60
MAX_PATH = 4000      # characters in a request
STREMIO_PAGE = re.compile(r"https://([a-z0-9-]+\.)*(stremio\.com|strem\.io)")  # where the app is loaded from
log = logging.getLogger("subsync")


class FetchError(RuntimeError):
    """The subtitle could not be downloaded or read."""


class App:
    def __init__(self, data: Path, port: int, storage: list[str] = ()) -> None:
        self.data, self.port, self.storage = data, port, list(storage)
        self.cache = data / "cache"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.own_files = ROOT / "my-subs"
        self.videos: OrderedDict[str, Video | None] = OrderedDict()
        self.jobs: dict[str, object] = {}
        self.so_far: dict[str, Fit] = {}
        self.history: list[dict] = []
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(6, "sync")
        self.find_pool = ThreadPoolExecutor(4, "find")  # its own pool: a sync waits for a find
        self.finders: dict[str, object] = {}
        for old in self.cache.iterdir():
            if time.time() - old.stat().st_mtime > KEEP_DAYS * 86400:
                old.unlink()

    # The video
    def video(self, video_key: str, video_id: str, extra: dict):
        """A future of the Video that plays, or of None when Stremio does not tell which one it is."""
        with self.lock:
            future = self.finders.get(video_key)
            if future is None or (future.done() and (future.exception() or future.result() is None)):
                future = self.finders[video_key] = self.find_pool.submit(self._find, video_id, extra)
                while len(self.finders) > 8:
                    self.finders.pop(next(iter(self.finders)))
            return future

    def _find(self, video_id: str, extra: dict) -> Video | None:
        stream = stremio.find_stream(video_id, extra, self.storage)
        if stream is None:
            log.warning("%s: the playing stream was not found", video_id)
            return None
        started = time.monotonic()
        video = Video(stream.url, stream.headers)
        done = video.prepare()
        log.info("%s: %s, %s, %.1f s", video_id, stream.source, done, time.monotonic() - started)
        return video

    # The list that Stremio shows
    def subtitles(self, kind: str, video_id: str, extra_path: str) -> list[dict]:
        extra = dict(urllib.parse.parse_qsl(extra_path))
        # Stremio asks twice, the second time with the size added. Both must give the same key.
        # With neither, another file of the same episode looks the same, so then the key holds for some minutes only.
        video_key = _hash(video_id, extra.get("filename") or extra.get("videoSize") or f"unknown {time.time() // 300}")
        self.video(video_key, video_id, extra)
        found = []
        if self.own_files.is_dir():
            files = [p for p in self.own_files.iterdir() if p.suffix.lower() in EXTENSIONS]
            for p in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:10]:
                found.append((f"my-subs: {p.name}", {"url": p.as_uri(), "lang": f"My file: {p.stem}"[:40]}))
        addons = stremio.subtitle_addons(self.port, self.storage)
        with ThreadPoolExecutor(max(len(addons), 1)) as pool:
            asked = [(a, pool.submit(stremio.ask_addon, a, kind, video_id, extra_path)) for a in addons]
            for addon, future in asked:
                try:
                    # Only web links: an addon must not make this program read a file of this PC.
                    found += [(addon["name"], s) for s in future.result()
                              if str(s.get("url", "")).lower().startswith(("http://", "https://"))]
                except Exception as e:
                    log.warning("%s did not answer: %s", addon["name"], type(e).__name__)
        out, seen, keys, count = [], set(), [], Counter()
        for source, s in found:
            language = str(s.get("lang") or "")
            if s["url"] in seen or count[language] >= PER_LANGUAGE:
                continue
            seen.add(s["url"])
            count[language] += 1
            key = _hash(video_key, s["url"])
            job = {"url": s["url"], "video_key": video_key, "video_id": video_id, "extra": extra,
                   "lang": language, "source": source}
            (self.cache / f"{key}.json").write_text(json.dumps(job), "utf-8")
            out.append({"id": f"subsync-{key}", "url": f"http://127.0.0.1:{self.port}/sub/{key}.srt",
                        "lang": language})
            keys.append((key, language))
        self._sync_ahead(keys)
        log.info("%s: %d subtitles from %d addons", video_id, len(out), len(addons))
        return out

    def _sync_ahead(self, keys: list[tuple[str, str]]) -> None:
        """Stremio picks the first subtitle in the user's language as soon as it has the list, so that one is made ready.

        The video plays on while the list waits.
        """
        language = stremio.subtitle_language(self.storage)
        first = [k for k, lang in keys if lang == language or not language][:SYNC_AHEAD]
        jobs = [f for f in map(self._job, first) if f]
        started = time.monotonic()
        while wait(jobs, 1).not_done and time.monotonic() - started < HOLD_LIST:
            if time.monotonic() - started > HOLD_SLOW and first[0] in self.so_far:
                break  # a slow host: a good first fit now is better than the last word later

    # One subtitle
    def _job(self, key: str):
        """The running or a new sync of this subtitle. None when it is done or unknown."""
        note = self.cache / f"{key}.json"
        if (self.cache / f"{key}.srt").exists() or not note.exists():
            return None
        with self.lock:
            future = self.jobs.get(key)
            if future is None:
                future = self.jobs[key] = self.pool.submit(self._sync, key, json.loads(note.read_text("utf-8")))
        future.add_done_callback(lambda _: self.jobs.pop(key, None))
        return future

    def subtitle(self, key: str) -> bytes | None:
        future = self._job(key)
        if future is None:
            done = self.cache / f"{key}.srt"
            return done.read_bytes() if done.exists() else None
        try:
            return future.result(ANSWER_WITHIN)
        except FutureTimeout:
            job = json.loads((self.cache / f"{key}.json").read_text("utf-8"))
            result = self.so_far.get(key) or Fit(False, 0.0)
            log.warning("%s: sync still runs, for now Stremio gets: %s", job["video_id"], result.describe())
            return to_srt(apply(_read(_fetch(job["url"])), result))

    def _sync(self, key: str, job: dict) -> bytes:
        started = time.monotonic()
        raw = _fetch(job["url"])
        entry = {"when": time.strftime("%Y-%m-%d %H:%M"), "video": job["video_id"], "file": job["extra"].get("filename", ""),
                 "lang": job["lang"], "source": job["source"]}
        cues = _read(raw)
        try:
            video = self.video(job["video_key"], job["video_id"], job["extra"]).result()
            if video is None:
                raise LookupError("Stremio did not tell which stream plays, original kept")
            cues = parse(raw, video.fps)
            def report(fit: Fit) -> None:
                if fit.ok:
                    self.so_far[key] = fit
            result = video.sync(cues, report)
            body = to_srt(apply(cues, result))
            if result.ok:
                (self.cache / f"{key}.srt").write_bytes(body)
            entry.update(ok=result.ok, result=result.describe())
        except Exception as e:
            body = to_srt(cues)
            # An ffmpeg command line holds the private stream link, so only the type of such an error is kept.
            entry.update(ok=False, result=str(e) if isinstance(e, (LookupError, RuntimeError)) else f"{type(e).__name__}, original kept")
        entry["seconds"] = round(time.monotonic() - started, 1)
        # The log can be shared, so it does not name the user's own files.
        name = "own file" if job["url"].startswith("file:") else f"{job['lang']} from {job['source']}"
        log.info("%s %s: %s in %.1f s", entry["video"], name, entry["result"], entry["seconds"])
        self.history = [entry, *self.history][:50]
        return body

    def page(self) -> str:
        rows = "".join(
            "<tr class='{}'>{}</tr>".format("ok" if e["ok"] else "no", "".join(
                f"<td>{html.escape(str(e[k]))}</td>" for k in ("when", "video", "file", "lang", "source", "result", "seconds")))
            for e in self.history)
        return PAGE.format(port=self.port, version=MANIFEST["version"], rows=rows or "<tr><td colspan=7>No subtitle was picked since the start.</td></tr>")


PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><title>SubSync</title>
<style>body{{font:15px system-ui;margin:2rem auto;max-width:1100px;padding:0 1rem;background:#14121f;color:#e8e6f0}}
a{{color:#a99bff}}table{{border-collapse:collapse;width:100%}}td,th{{padding:.45rem .6rem;text-align:left;border-bottom:1px solid #332f4a;
overflow-wrap:anywhere}}.ok td:nth-child(6){{color:#7fdc9b}}.no td:nth-child(6){{color:#ffb86b}}</style>
<h1>SubSync runs</h1><p>Version {version}</p><p><a href="stremio://127.0.0.1:{port}/manifest.json">Install in Stremio</a>
or paste <code>http://127.0.0.1:{port}/manifest.json</code> in the addon search box of Stremio.</p>
<h2>Synced subtitles</h2><table><tr><th>When<th>Video<th>File<th>Language<th>Source<th>Result<th>Seconds</tr>{rows}</table></html>"""


def _hash(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:24]


def _fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=20) as r:
            return r.read(MAX_BYTES + 1)
    except (OSError, http.client.HTTPException) as e:
        raise FetchError(f"the subtitle could not be downloaded: {type(e).__name__}") from e


def _read(data: bytes) -> list[Cue]:
    try:
        return parse(data)
    except Exception as e:
        raise FetchError(f"the subtitle could not be read: {type(e).__name__}") from e


def handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send(self, body: bytes, kind: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            # The app is a web page, so it needs this permission for the addon protocol. No other web page gets it.
            origin = self.headers.get("Origin", "")
            self.send_header("Vary", "Origin")
            if STREMIO_PAGE.fullmatch(origin) and self.path.startswith(("/manifest.json", "/subtitles/", "/sub/")):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Headers", "*")
                self.send_header("Access-Control-Allow-Private-Network", "true")
            else:
                self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_OPTIONS(self) -> None:
            self._send(b"", "text/plain")

        def do_GET(self) -> None:
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            if host not in ("127.0.0.1", "localhost"):
                return self._send(b"local use only", "text/plain", 403)
            origin = self.headers.get("Origin")
            foreign = not STREMIO_PAGE.fullmatch(origin) if origin else self.headers.get("Sec-Fetch-Site") == "cross-site"
            if foreign and self.path != "/":  # a link to the status page is fine
                return self._send(b"only for Stremio", "text/plain", 403)
            if len(self.path) > MAX_PATH:
                return self._send(b"too long", "text/plain", 414)
            path = self.path.split("?")[0]
            try:
                if path == "/":
                    return self._send(app.page().encode(), "text/html; charset=utf-8")
                if path == "/manifest.json":
                    return self._send(json.dumps(MANIFEST).encode(), "application/json")
                parts = path.strip("/").removesuffix(".json").split("/", 3)
                if parts[0] == "subtitles" and len(parts) >= 3:
                    extra = parts[3] if len(parts) > 3 else ""
                    subs = app.subtitles(parts[1], urllib.parse.unquote(parts[2]), extra)
                    return self._send(json.dumps({"subtitles": subs}).encode(), "application/json")
                if parts[0] == "sub" and len(parts) == 2:
                    key = parts[1].removesuffix(".srt")
                    body = app.subtitle(key) if key.isalnum() else None
                    if body is not None:
                        return self._send(body, "application/x-subrip; charset=utf-8")
                self._send(b"not found", "text/plain", 404)
            except (ConnectionError, TimeoutError):
                pass  # Stremio closed the connection
            except FetchError as e:
                log.warning("%s", e)
                self._send(b"the subtitle is not available", "text/plain", 502)
            except Exception as e:
                # Only the place in the code: a full traceback has folder names, and the log can be shared.
                at = traceback.extract_tb(e.__traceback__)[-1]
                log.error("request failed: %s at %s:%s", type(e).__name__, Path(at.filename).name, at.lineno)
                self._send(b"error", "text/plain", 500)

        do_HEAD = do_GET

        def log_message(self, *args) -> None:
            pass

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows this option would let two copies share the port


def main() -> None:
    p = argparse.ArgumentParser(prog="subsync")
    p.add_argument("--port", type=int, default=11490)
    p.add_argument("--data", type=Path, default=ROOT / "data")
    p.add_argument("--storage", action="append", default=[], help="extra Chromium 'Local Storage/leveldb' folder")
    a = p.parse_args()
    a.data.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[
        RotatingFileHandler(a.data / "subsync.log", maxBytes=500_000, backupCount=1, encoding="utf-8")])
    try:
        server = Server(("127.0.0.1", a.port), handler(App(a.data, a.port, a.storage)))
    except OSError as e:
        log.error("port %d is not free, probably because SubSync already runs: %s", a.port, e)
        raise SystemExit(1)
    log.info("SubSync listens on http://127.0.0.1:%d", a.port)
    server.serve_forever()


if __name__ == "__main__":
    main()
