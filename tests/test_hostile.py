"""Broken and hostile input, other web pages, and a network that is away. Each test names the fault that it catches."""
import gzip
import io
import logging
import re
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

from subsync import audio, mkv, server, stremio
from subsync.subtitles import MAX_BYTES, parse

ROOT = Path(__file__).resolve().parent.parent
LINE = "1\n00:00:01,000 --> 00:00:03,000\n{}\n"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(stremio, "subtitle_addons", lambda *a: [{"name": "x"}])
    monkeypatch.setattr(stremio, "find_stream", lambda *a: None)
    monkeypatch.setattr(stremio, "subtitle_language", lambda *a: "none")
    monkeypatch.setattr(stremio, "ask_addon", lambda *a: [])
    app = server.App(tmp_path / "data", 1)
    app.own_files = tmp_path / "my-subs"
    app.own_files.mkdir()
    return app


@pytest.fixture
def ask(app):
    web = server.Server(("127.0.0.1", 0), server.handler(app))
    threading.Thread(target=web.serve_forever, daemon=True).start()

    def ask(path, **headers):
        request = urllib.request.Request(f"http://127.0.0.1:{web.server_port}{path}",
                                         headers={k.replace("_", "-"): v for k, v in headers.items()})
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                return r.status, r.headers.get("Access-Control-Allow-Origin"), r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Access-Control-Allow-Origin"), e.read()
    yield ask
    web.shutdown()


@pytest.mark.parametrize("junk", ["(", "[", "{", "<", "{\\", "{\\i1", " ", "A ", "\n ", "\n(", "-->", "00:00:01,000 --> "])
@pytest.mark.parametrize("ass", [False, True])
def test_long_junk_does_not_freeze(junk, ass):
    """Catches a pattern whose time grows with the square of the length."""
    text = LINE.format("words " + junk * (1_000_000 // len(junk)))
    if ass:
        text = "[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\n\n[Events]\nFormat: Start, End, Text\nDialogue: 0:00:01.00,0:00:03.00," + junk * (1_000_000 // len(junk))
    started = time.monotonic()
    try:
        [c.spoken for c in parse(text.encode())]
    except ValueError:
        pass
    assert time.monotonic() - started < 5


def test_bombs_are_refused():
    """Catches unpacking without a limit."""
    big = b"a" * (MAX_BYTES * 4)
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as f:
        f.writestr("a.srt", big)
    for data in (gzip.compress(big), z.getvalue(), big):
        with pytest.raises(ValueError, match="too large"):
            parse(data)


def test_absurd_time_in_an_index_is_dropped():
    track = mkv.Track(2)
    point = lambda t: b"\xbb\x8b" + b"\xb3\x84" + t.to_bytes(4, "big") + b"\xb7\x83\xf7\x81\x02"
    mkv._events(point(5000) + point(4_000_000_000), {2: track}, 0.001)
    assert track.events == [(5.0, None)]


def test_only_stremio_pages_get_answers(app, ask):
    """Catches a web page that reads the user's own files or the watch history."""
    (app.own_files / "private.srt").write_text(LINE.format("hello"), "utf-8")
    path = "/subtitles/movie/tt1.json"
    for origin in ("https://evil.example", "null", "https://evilstremio.com", "https://stremio.com.evil.example", "http://web.stremio.com"):
        assert ask(path, Origin=origin)[:2] == (403, None)
        assert ask("/", Origin=origin)[1] is None
    assert ask(path, Sec_Fetch_Site="cross-site")[0] == 403
    for origin in ("https://web.stremio.com", "https://app.strem.io"):
        status, allowed, body = ask(path, Origin=origin)
        assert (status, allowed) == (200, origin) and b"My file: private" in body
    assert ask("/", Origin="https://web.stremio.com")[1] is None
    assert ask(path)[0] == 200  # Stremio's own server sends no origin
    assert ask("/" + "a" * 5000)[0] == 414


def test_failed_download_gets_an_answer_and_the_log_names_no_files(app, ask, monkeypatch, caplog):
    """Catches a request that is never answered, and private names in a log that users share."""
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(stremio, "ask_addon", lambda *a: [{"url": "https://example.com/a.srt", "lang": ["eng"]}])
    (app.own_files / "private.srt").write_text(LINE.format("hello"), "utf-8")
    real = urllib.request.urlopen

    def urlopen(request, *a, **k):
        if "example.com" in request.full_url:
            raise ConnectionResetError
        return real(request, *a, **k)
    listed = app.subtitles("movie", "tt1", "filename=x")
    assert len(listed) == 2
    monkeypatch.setattr(server.urllib.request, "urlopen", urlopen)
    app.video = lambda *a: type("F", (), {"result": lambda self: None})()
    answers = {s["lang"]: ask("/sub/" + s["url"].rsplit("/", 1)[1])[0] for s in listed}
    assert answers == {"My file: private": 200, "['eng']": 502}
    assert "private" not in caplog.text and "could not be downloaded" in caplog.text


def test_a_place_is_heard_again_after_the_network_was_away(monkeypatch):
    calls = []

    def run(command, **k):
        calls.append(1)
        return type("R", (), {"stdout": b""})()
    monkeypatch.setattr(audio, "find_tool", lambda name: name)
    monkeypatch.setattr(audio.subprocess, "run", run)
    speech = audio.SpeechMap("film.mp4")
    speech.duration = 5000
    speech.listen((0.5,))
    speech.listen((0.5,))
    assert len(calls) == 2


def test_file_without_name_or_size_is_not_remembered_for_long(app, monkeypatch):
    """Catches the timing of one file being used for another file of the same episode."""
    (app.own_files / "a.srt").write_text(LINE.format("hello"), "utf-8")
    now = time.time()
    first = app.subtitles("movie", "tt1", "")[0]["url"]
    named = app.subtitles("movie", "tt1", "filename=x")[0]["url"]
    monkeypatch.setattr(server.time, "time", lambda: now + 700)
    assert app.subtitles("movie", "tt1", "")[0]["url"] != first
    assert app.subtitles("movie", "tt1", "filename=x")[0]["url"] == named


def test_versions_agree():
    """install.ps1 compares the running version with the one in pyproject.toml."""
    text = (ROOT / "pyproject.toml").read_text("utf-8")
    assert re.search(r'(?m)^version = "(.+?)"', text)[1] == server.MANIFEST["version"]
