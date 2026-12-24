"""Offline tests. Each names the fault that it catches."""
import io
import json
import struct
import zipfile
from datetime import datetime, timezone

import numpy as np
import pytest

from subsync import stremio
from subsync.align import STEP, Window, apply, fit
from subsync.localstorage import read_items, snappy_decompress
from subsync.subtitles import Cue, parse, to_srt


def film(seed=1, duration=5400):
    """Cues with the true times, and noisy speech windows that follow them."""
    rng = np.random.default_rng(seed)
    cues, t = [], 20.0
    while t < duration - 10:
        d = rng.uniform(0.8, 4)
        cues.append(Cue(t, t + d, f"line {len(cues)}"))
        t += d + rng.exponential(2.5) + 0.1
    windows = []
    for f in (0.08, 0.16, 0.25, 0.33, 0.42, 0.50, 0.58, 0.66, 0.75, 0.83, 0.91):
        start = f * duration
        grid = start + np.arange(int(60 / STEP)) * STEP
        on = np.zeros(len(grid))
        for c in cues:
            if rng.random() < 0.85:  # some lines are not heard
                on[(grid >= c.start) & (grid < c.end)] = 1
        windows.append(Window(start, np.clip(on * 0.8 + rng.normal(0.1, 0.15, len(grid)), 0, 1).astype(np.float32)))
    return cues, windows


def off(cues, f):
    return [Cue(f(c.start), f(c.end), c.text) for c in cues]


@pytest.mark.parametrize("fault", [lambda t: t, lambda t: t + 95, lambda t: t - 12.3, lambda t: t * 24000 / 1001 / 25 + 4,
                                   lambda t: t if t < 2600 else t + 61])
def test_known_fault_is_undone(fault):
    """Catches a wrong sign, a wrong ratio direction and a jump that is not followed."""
    cues, windows = film()
    broken = off(cues, fault)
    result = fit(windows, broken)
    assert result.ok
    fixed = apply(broken, result)
    error = np.array([a.start - b.start for a, b in zip(fixed, cues)])
    assert np.mean(np.abs(error) < 0.25) > 0.97


def test_other_film_is_refused_and_unchanged():
    """Catches a threshold that lets a wrong subtitle be moved."""
    _, windows = film(1)
    other, _ = film(2)
    result = fit(windows, other)
    assert not result.ok
    assert apply(other, result) is other


def test_one_deviating_window_makes_no_jump():
    """Catches the fault seen in His Girl Friday: one chance match moved the last 29% of a good subtitle."""
    cues, windows = film()
    shifted = off(cues, lambda t: t + 5)
    lone = next(w for w in film(1)[1] if w.start > 4900)
    grid = lone.start + np.arange(len(lone.speech)) * STEP
    windows[-1].speech[:] = np.any([(grid >= c.start) & (grid < c.end) for c in shifted], axis=0)
    result = fit(windows, cues)
    assert result.ok and result.lone and len(result.pieces) == 1 and abs(result.pieces[0][1]) < 0.25


def test_silent_video_is_refused():
    cues, _ = film()
    assert not fit([Window(100.0 * i, np.zeros(1800, np.float32)) for i in range(6)], cues).ok


SRT = "1\n00:00:01,000 --> 00:00:02,500\n<i>Één</i>\ntwee\n"


def _zip(data):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("a.srt", data)
    return b.getvalue()


@pytest.mark.parametrize("data", [
    SRT.encode(), b"\xef\xbb\xbf" + SRT.encode(), SRT.encode("utf-16"), SRT.replace("\n", "\r\n").encode(), _zip(SRT.encode()),
    b"WEBVTT\n\n00:01.000 --> 00:02.500 align:start\n<i>\xc3\x89\xc3\xa9n</i>\ntwee\n",
    "[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\nFormat: Name, Fontname\nStyle: Default,Arial\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    "Dialogue: 0,0:00:01.00,0:00:02.50,Default,,0,0,0,,{\\pos(1,2)}Één\\Ntwee\n".encode()])
def test_formats_reach_srt(data):
    """Catches a lost format or encoding: srt, bom, utf-16, crlf, zip, vtt, ass."""
    (cue,) = parse(to_srt(parse(data)))
    assert (cue.start, cue.end) == (1.0, 2.5)
    assert cue.text.replace("<i>", "").replace("</i>", "") == "Één\ntwee"


def test_microdvd_uses_the_video_frame_rate():
    assert parse(b"{250}{300}hello|there\n{400}{450}x\n", fps=25)[0].start == 10.0


def _log_file(items):
    def var(n):
        out = b""
        while n > 127:
            out, n = out + bytes([n & 127 | 128]), n >> 7
        return out + bytes([n])
    body = struct.pack("<QI", 7, len(items))
    for k, v in items.items():
        key = b"_https://web.stremio.com\x00\x01" + k.encode()
        value = b"\x01" + v.encode("latin-1")
        body += b"\x01" + var(len(key)) + key + var(len(value)) + value
    out, first = b"", True
    while body or first:
        room = 32768 - len(out) % 32768 - 7
        part, body = body[:room], body[room:]
        kind = (1 if not body else 2) if first else (4 if not body else 3)
        out += b"\0\0\0\0" + struct.pack("<HB", len(part), kind) + part
        first = False
    return out


def _streams(tmp_path, stream):
    when = datetime.now(timezone.utc).isoformat()
    record = {"uid": None, "items": [[{"metaId": "tt1", "videoId": "tt1:1:2"}, {"stream": stream, "_mtime": when}]]}
    # The padding spreads the record over several log blocks.
    (tmp_path / "000003.log").write_bytes(_log_file({"profile": "x" * 70000, "streams": json.dumps(record)}))


def test_playing_stream_is_found_and_stale_one_is_not(tmp_path, monkeypatch):
    """Catches a sync against another file of the same episode."""
    monkeypatch.setattr(stremio, "storage_folders", lambda extra: [tmp_path])
    monkeypatch.setattr(stremio, "_from_server", lambda extra: None)
    _streams(tmp_path, {"url": "https://x/v.mkv",
                        "behaviorHints": {"filename": "A.mkv", "proxyHeaders": {"request": {"Referer": "r"}}}})
    assert len(read_items(tmp_path, ["profile"])["profile"]) == 70000
    found = stremio.find_stream("tt1:1:2", {"filename": "A.mkv"}, wait=0)
    assert (found.url, found.headers) == ("https://x/v.mkv", {"Referer": "r"})
    assert stremio.find_stream("tt1:1:2", {"filename": "B.mkv"}, wait=0) is None
    assert stremio.find_stream("tt1:1:3", {"filename": "A.mkv"}, wait=0) is None


def test_torrent_goes_through_the_local_server(tmp_path, monkeypatch):
    monkeypatch.setattr(stremio, "storage_folders", lambda extra: [tmp_path])
    monkeypatch.setattr(stremio, "_from_server", lambda extra: None)
    _streams(tmp_path, {"infoHash": "ABC", "fileIdx": 3, "behaviorHints": {}})
    assert stremio.find_stream("tt1:1:2", {}, wait=0).url == "http://127.0.0.1:11470/abc/3"


def test_snappy_overlapping_copy():
    assert snappy_decompress(bytes([9, 0]) + b"a" + bytes([((8 - 4) << 2) | 1, 1])) == b"a" * 9
