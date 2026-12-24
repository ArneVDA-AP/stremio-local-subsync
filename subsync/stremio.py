"""What Stremio plays and which subtitle addons it has. Read-only.

Two independent sources give the stream, so that a change in one Stremio version does not stop the syncer:
1. the app's own record of the last stream per video (local storage),
2. the local streaming server, which lists the torrents that it serves.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .localstorage import read_items

SERVER = "http://127.0.0.1:11470"
DEFAULT_ADDONS = ["https://opensubtitles-v3.strem.io/manifest.json"]


@dataclass
class Stream:
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    source: str = ""


def storage_folders(extra: list[str] = ()) -> list[Path]:
    """Every Stremio local storage on this PC, the most recently used first."""
    found = {Path(p) for p in extra}
    for root in (os.environ.get("LOCALAPPDATA"), os.environ.get("APPDATA"), os.environ.get("ProgramFiles")):
        if not root:
            continue
        for base in ("*tremio*", "Programs/*tremio*", "Smart Code ltd/*tremio*", "com.stremio*"):
            for app in Path(root).glob(base):
                for inner in ("", "*/", "*/*/", "*/*/*/"):
                    found.update(app.glob(f"{inner}Local Storage/leveldb"))
    def used(p: Path) -> float:
        return max((f.stat().st_mtime for f in p.glob("*.l*")), default=0.0)
    return sorted((p for p in found if p.is_dir()), key=used, reverse=True)


def _age(value: dict) -> float:
    stamp = value.get("_mtime") or value.get("mtime")
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))).total_seconds()
    except ValueError:
        return float("inf")


def _get_json(url: str, timeout: float = 5):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as r:
        return json.load(r)


def _same_file(stream: dict, extra: dict) -> bool | None:
    """True or False when name or size can be compared, None when neither can."""
    hints = stream.get("behaviorHints") or {}
    name, size = hints.get("filename"), hints.get("videoSize")
    if name and extra.get("filename"):
        return name == extra["filename"]
    if size and extra.get("videoSize"):
        return str(size) == str(extra["videoSize"])
    return None


def _to_stream(stream: dict) -> Stream | None:
    hints = stream.get("behaviorHints") or {}
    headers = ((hints.get("proxyHeaders") or {}).get("request")) or {}
    if stream.get("url", "").startswith(("http", "file:")):
        return Stream(stream["url"], headers, "stream link")
    if stream.get("infoHash"):
        index = stream.get("fileIdx")
        return Stream(f"{SERVER}/{stream['infoHash'].lower()}/{-1 if index is None else index}", {}, "torrent")
    return None


def _from_storage(folders: list[Path], video_id: str, extra: dict, patient: bool) -> Stream | None:
    for folder in folders:
        try:
            items = json.loads(read_items(folder, ["streams"]).get("streams", "{}")).get("items", [])
        except (OSError, ValueError):
            continue
        for key, value in items:
            if key.get("videoId") != video_id:
                continue
            same = _same_file(value["stream"], extra)
            # Without a name or size to compare, an old record could be another file of the same episode.
            if same or (same is None and (patient or _age(value) < 120)):
                found = _to_stream(value["stream"])
                if found:
                    return found
    return None


def _from_server(extra: dict) -> Stream | None:
    try:
        torrents = _get_json(f"{SERVER}/stats.json")
    except (OSError, ValueError):
        return None
    for info_hash, stats in torrents.items():
        for i, f in enumerate((stats or {}).get("files") or []):
            if f.get("name") == extra.get("filename") or str(f.get("length")) == str(extra.get("videoSize")):
                return Stream(f"{SERVER}/{info_hash}/{i}", {}, "torrent")
    return None


def find_stream(video_id: str, extra: dict, storage: list[str] = (), wait: float = 40) -> Stream | None:
    """The app writes its record some seconds after playback starts, so this waits for it."""
    deadline = time.monotonic() + wait
    folders = storage_folders(storage)
    while True:
        last = time.monotonic() >= deadline
        found = _from_storage(folders, video_id, extra, patient=last) or _from_server(extra)
        if found or last:
            return found
        time.sleep(1.5)


def subtitle_addons(own_port: int, storage: list[str] = ()) -> list[dict]:
    """[{'name', 'base', 'resources', 'idPrefixes', 'types'}] for each installed addon that has subtitles."""
    for folder in storage_folders(storage):
        try:
            profile = json.loads(read_items(folder, ["profile"]).get("profile", "{}"))
        except (OSError, ValueError):
            continue
        out = []
        for addon in profile.get("addons", []):
            if re.match(rf"https?://(127\.0\.0\.1|localhost):{own_port}/", addon.get("transportUrl", "")):
                continue  # SubSync itself: asking it would never end
            manifest = addon.get("manifest", {})
            for resource in manifest.get("resources", []):
                resource = {"name": resource} if isinstance(resource, str) else resource
                if resource.get("name") == "subtitles":
                    out.append({"name": manifest.get("name", "?"), "base": _base(addon["transportUrl"]),
                                "types": resource.get("types") or manifest.get("types") or [],
                                "idPrefixes": resource.get("idPrefixes") or manifest.get("idPrefixes") or []})
        out = [a for a in out if a["base"]]
        if out:
            return out
    return [{"name": "OpenSubtitles v3", "base": _base(u), "types": [], "idPrefixes": []} for u in DEFAULT_ADDONS]


def subtitle_language(storage: list[str] = ()) -> str:
    """The subtitle language that the user set in Stremio, or ''."""
    for folder in storage_folders(storage):
        try:
            settings = json.loads(read_items(folder, ["profile"]).get("profile", "{}")).get("settings", {})
        except (OSError, ValueError):
            continue
        if settings.get("subtitlesLanguage"):
            return settings["subtitlesLanguage"]
    return ""


def _base(transport: str) -> str:
    """Only addons that speak the current protocol. The legacy ones end in /stremio/v1."""
    return re.sub(r"/manifest\.json(\?.*)?$", "", transport) if "/manifest.json" in transport else ""


def ask_addon(addon: dict, kind: str, video_id: str, extra_path: str) -> list[dict]:
    if addon["types"] and kind not in addon["types"]:
        return []
    if addon["idPrefixes"] and not video_id.startswith(tuple(addon["idPrefixes"])):
        return []
    quoted = urllib.request.quote(video_id, safe="")
    path = f"{addon['base']}/subtitles/{kind}/{quoted}" + (f"/{extra_path}" if extra_path else "") + ".json"
    return [s for s in _get_json(path, 12).get("subtitles") or [] if s.get("url")]
