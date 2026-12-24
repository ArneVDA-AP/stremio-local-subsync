"""The index of a Matroska file as the timing source. Runs offline on a small file that is built here."""
import json
import random
import threading
import urllib.request

import pytest

from subsync import embedded, mkv, server, stremio
from subsync.align import apply
from subsync.engine import Video
from subsync.subtitles import Cue


def el(kind, body):
    if isinstance(body, int):
        body = body.to_bytes(max((body.bit_length() + 7) // 8, 1), "big")
    return kind.to_bytes((kind.bit_length() + 7) // 8, "big") + (len(body) | 1 << 56).to_bytes(8, "big") + body


def film_lines(seed, n=500):
    r, t, out = random.Random(seed), 30.0, []
    for _ in range(n):
        t += r.choice((2.2, 3.1, 4.7, 9.0)) + r.random() * 2
        out.append(round(t, 3))
    return out


def matroska(tracks, filler=3_000_000):
    """tracks: (number, codec, times). The index comes after a video part that must not be read."""
    entries = b"".join(el(0xAE, el(0xD7, n) + el(0x83, 0x11) + el(0x86, codec)) for n, codec, _ in tracks)
    entries += el(0xAE, el(0xD7, 1) + el(0x83, 1) + el(0x23E383, 41708333))
    info, listed = el(mkv.INFO, el(0x2AD7B1, 1_000_000)), el(mkv.TRACKS, entries)
    points = sorted((round(t * 1000), n) for n, _, times in tracks for t in times)
    cues = el(mkv.CUES, b"".join(el(0xBB, el(0xB3, t) + el(0xB7, el(0xF7, n) + el(0xF1, 0))) for t, n in points))
    video = el(mkv.CLUSTER, b"\x55" * filler)

    def seek(at):
        return el(mkv.SEEK_HEAD, el(0x4DBB, el(0x53AB, mkv.CUES) + el(0x53AC, at.to_bytes(8, "big"))))
    at = len(seek(0)) + len(info) + len(listed) + len(video)
    return el(0x1A45DFA3, b"") + el(mkv.SEGMENT, seek(at) + info + listed + video + cues)


def subtitle(times, shift=0.0):
    return [Cue(t + shift, t + shift + 1.5, "some words") for t in times]


def test_index_is_read_without_the_video_part():
    times = film_lines(1)
    data, asked = matroska([(2, b"S_TEXT/UTF8", times)]), []

    def read(at, n):
        asked.append((at, n))
        return data[at:at + n]
    index = mkv.read_index(read)
    assert [round(t, 3) for t, _ in index.tracks[0].events] == times
    assert index.fps == pytest.approx(23.976, abs=0.001)
    assert len(asked) <= 3 and max(n for _, n in asked) <= mkv.HEAD


def test_other_or_cut_off_files_give_no_tracks():
    good = matroska([(2, b"S_TEXT/UTF8", film_lines(1))])
    assert mkv.read_index(lambda at, n: b"\0\0\0\x20ftypisom"[at:at + n]).tracks == []
    cut = good[:2_000_000]
    try:
        assert mkv.read_index(lambda at, n: cut[at:at + n]).tracks == []
    except (IndexError, ValueError):
        pass  # the engine then listens to the sound


def test_clears_of_a_bitmap_track_are_no_starts():
    track = mkv.Track(2, "S_HDMV/PGS", events=[(10.0, None), (12.0, None), (12.1, None), (15.0, None)])
    assert list(embedded.starts_of(track)) == [10.0, 12.1, 15.0]


def test_sync_uses_the_index_and_refuses_another_film(tmp_path):
    times = film_lines(1)
    path = tmp_path / "film.mkv"
    path.write_bytes(matroska([(2, b"S_TEXT/UTF8", times), (3, b"S_TEXT/UTF8", [t + 0.05 for t in times])]))
    video = Video(str(path))
    video.speech.open = lambda: pytest.fail("the sound is not needed")
    broken = subtitle(times, 23.0)
    fixed = apply(broken, video.sync(broken))
    assert max(abs(c.start - t) for c, t in zip(fixed, times)) < 0.1
    assert video.trusted and not video.sync(subtitle(film_lines(2))).ok


@pytest.mark.parametrize("jump", [90.0, -25.0])
def test_jump_is_put_at_the_right_line(jump):
    times = film_lines(1)
    first = next(i for i, t in enumerate(times) if t > times[239] + max(-jump, 0))  # the cut takes these lines away
    times = times[:240] + times[first:]
    broken = subtitle(times[:240]) + subtitle(times[240:], jump)
    fixed = apply(broken, embedded.fit(embedded.np.array(film_lines(1)), broken))
    assert sum(abs(c.start - t) > 0.2 for c, t in zip(fixed, times)) == 0


def test_addon_cannot_make_us_read_a_local_file(tmp_path, monkeypatch):
    monkeypatch.setattr(stremio, "subtitle_addons", lambda *a: [{"name": "x"}])
    monkeypatch.setattr(stremio, "find_stream", lambda *a: None)
    monkeypatch.setattr(stremio, "subtitle_language", lambda *a: "none")
    monkeypatch.setattr(stremio, "ask_addon", lambda *a: [{"url": "file:///C:/secret.srt", "lang": "eng"},
                                                         {"url": "https://example.com/a.srt", "lang": "eng"}])
    app = server.App(tmp_path, 1)
    app.own_files = tmp_path / "none"
    assert len(app.subtitles("movie", "tt1", "")) == 1


def test_list_has_three_per_language_and_no_doubles(tmp_path, monkeypatch):
    monkeypatch.setattr(stremio, "subtitle_addons", lambda *a: [{"name": "x"}, {"name": "y"}])
    monkeypatch.setattr(stremio, "find_stream", lambda *a: None)
    monkeypatch.setattr(stremio, "subtitle_language", lambda *a: "none")
    subs = [{"url": f"https://example.com/{lang}{i // 2}", "lang": lang} for i in range(10) for lang in ("eng", "dut")]
    monkeypatch.setattr(stremio, "ask_addon", lambda *a: subs)
    app = server.App(tmp_path, 1)
    app.own_files = tmp_path / "none"
    listed = app.subtitles("movie", "tt1", "")
    assert sorted(s["lang"] for s in listed) == ["dut"] * 3 + ["eng"] * 3
    assert len({s["url"] for s in listed}) == 6


def test_other_web_pages_can_use_the_addon_but_not_the_status_page(tmp_path):
    web = server.Server(("127.0.0.1", 0), server.handler(server.App(tmp_path, 1)))
    threading.Thread(target=web.serve_forever, daemon=True).start()
    try:
        allowed = {}
        for path in ("/", "/?/sub/", "/manifest.json"):
            with urllib.request.urlopen(f"http://127.0.0.1:{web.server_port}{path}", timeout=5) as r:
                allowed[path] = r.headers.get("Access-Control-Allow-Origin")
        assert allowed == {"/": None, "/?/sub/": None, "/manifest.json": "*"}
    finally:
        web.shutdown()


def test_subsync_does_not_ask_itself(monkeypatch, tmp_path):
    def addon(name, url):
        return {"transportUrl": url, "manifest": {"id": name, "name": name, "resources": ["subtitles"]}}
    profile = {"addons": [addon("old id", "http://127.0.0.1:11490/manifest.json"), addon("x", "https://example.com/manifest.json")]}
    monkeypatch.setattr(stremio, "storage_folders", lambda *a: [tmp_path])
    monkeypatch.setattr(stremio, "read_items", lambda *a: {"profile": json.dumps(profile)})
    assert [a["name"] for a in stremio.subtitle_addons(11490)] == ["x"]
