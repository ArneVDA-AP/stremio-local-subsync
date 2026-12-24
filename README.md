<img src="assets/icon.svg" width="120" alt="">

# SubSync for Stremio (Windows)

A small local addon that puts Stremio subtitles in sync with the video that you play. It takes the subtitles from your
other subtitle addons, compares them with the video, and moves each one to the right time.

![Three rows on one time line: people talk, the downloaded subtitle comes 12.8 s late, and after SubSync each line is in sync](assets/how-it-works.svg)

The 12.8 s delay is from a real subtitle for the film Charade. The moments of speech are an example.

It runs on your own PC. It needs no account and no API key, and it works with direct links as well as torrents.

This is a personal project, shared as it is. It is not made or endorsed by Stremio. It only changes the timing of
subtitles and does not provide any video.

## Requirements

- Windows 10 or 11, 64-bit
- the Stremio desktop app (SubSync uses its ffmpeg, unless you have ffmpeg on the PATH or from WinGet)
- about 200 MB of disk space

## Install

1. Get `SubSync.zip` from the [latest release](https://github.com/ArneVDA-AP/stremio-local-subsync/releases/latest), or build it with `python package/build.py`, and unpack it to a folder that you will keep.
2. Run `setup.cmd`. It downloads Python and the packages into that folder, adds a shortcut to your Startup folder and
   starts SubSync.
3. In Stremio, open **Addons**, choose **Add addon** and paste `http://127.0.0.1:11490/manifest.json`.
4. Play a video. In the subtitle menu, choose a subtitle with the name SubSync.

Run the `setup.cmd` of a newer zip to update. Run `uninstall.cmd` to stop SubSync and remove the shortcut, then delete
the folder.

Stremio picks the first subtitle addon in its list by itself. If you remove the OpenSubtitles addons from Stremio, that
is SubSync. It still gets the OpenSubtitles v3 subtitles when you have no other subtitle addon.

The status page http://127.0.0.1:11490 shows what was done to each subtitle. A subtitle file of your own goes in the
folder `my-subs`. It appears in the subtitle menu as "My file" for each video, until you remove it.

## How it finds the right time

1. Many MKV files have subtitle tracks inside, and an index with the exact times of their lines. SubSync reads that index
   with a few small requests and fits your subtitle to it. The language of the track does not matter, and image
   subtitles (PGS) work too. This took about 2 s for files of 10 to 25 GB.
2. For other files it listens to short samples of the sound with a speech detector, and fits the subtitle to the speech.
   This takes about 10 s to a minute, and longer for a very large file on a slow connection.

It corrects a constant shift up to 180 s, a wrong frame rate (23.976, 24 and 25 fps) and jumps, for example from another
cut or an advert break. If the fit is not convincing, you get the original subtitle.

## Measured accuracy

- Sound, on 6 public-domain films with 7 variants each (6 seeded faults and the correct file): 41 of 42 came out in sync.
  In the other one, a 90 s advert break, the fit was refused and the original kept. The subtitle of another film was
  refused for all 6 films. See `tests/bench.py`.
- Embedded tracks, on 3 episodes of one series: 300 pairs of a subtitle and a wrong episode scored at most 4.1, and 1022
  pairs with the right episode at least 11.2. The limit for a fit is 7. See `tests/tracks.py`.

This is a small test set, and SubSync has been used on very few PCs.

## Limits

- It works on the PC that it runs on. Stremio on a TV, on a phone or in a web browser is not supported.
- Subtitles inside the video file and files that you drop on the player do not pass through an addon. Use `my-subs`.
- When SubSync has to listen, its subtitles appear up to a minute after the video starts. If it needs longer, you first get
  the original. Choose the subtitle again later to get the synced one.
- With few embedded lines and little speech there is nothing to compare with, and you get the original.
- If the subtitle track inside the file is itself out of sync, SubSync follows it.
- Positioned or coloured ASS subtitles come out as plain text.
- The list has at most 3 subtitles per language (`PER_LANGUAGE` in `subsync/server.py`).

## Privacy

SubSync only listens on `127.0.0.1`, and it refuses requests from web pages other than Stremio's. It reads two records in Stremio's local storage: the last streams, and your profile
for the installed addons and the subtitle language. It never writes there. It contacts your subtitle addons, the
subtitle links that they give, and the source of the video.

The log `data/subsync.log` and the status page show which titles you played. The log has no stream links. Look at the log
before you share it.

## When a new Stremio version comes out

SubSync changes nothing in Stremio. It uses the public addon protocol, the record of the playing stream in the local
storage, and the local streaming server as a second source for torrents. If a new version moves that record, you get the
original subtitles until `subsync/stremio.py` is adapted.

## Development

`uv sync`, then `uv run pytest` for the offline tests. `install.ps1` starts SubSync from the source folder.

| File in `subsync/` | Task |
|---|---|
| `server.py` | the addon and the status page |
| `stremio.py`, `localstorage.py` | read what Stremio plays |
| `mkv.py`, `embedded.py` | read the index of an MKV file and fit a subtitle to it |
| `audio.py`, `align.py` | listen, and fit a subtitle to the speech |
| `engine.py` | choose the source and decide how much to listen |
| `subtitles.py` | read and write subtitle files |

## Similar projects

Several people made a tool for this problem. One of these can suit you better:

- [jose8af/stremio-subsync](https://github.com/jose8af/stremio-subsync): macOS, listens to the sound of torrents
- [rples/StremioSubtitlesSync](https://github.com/rples/StremioSubtitlesSync): also for a TV and phone, uses hash matches
  and embedded tracks, needs an OpenSubtitles key
- [SvenElyes/stremio-subsync](https://github.com/SvenElyes/stremio-subsync): embedded tracks, for Real-Debrid
- [ynsemrekryl2/stremio-subsync](https://github.com/ynsemrekryl2/stremio-subsync): embedded tracks and translation, runs on
  a server

Stremio has its own Auto Sync for paying Supporters since December 2026.

## Licence

MIT, see [LICENSE](LICENSE). SubSync uses [Silero VAD](https://github.com/snakers4/silero-vad),
[ONNX Runtime](https://onnxruntime.ai), [NumPy](https://numpy.org), [pysubs2](https://github.com/tkarabela/pysubs2) and
[charset-normalizer](https://github.com/jawah/charset_normalizer). Setup downloads them from PyPI under their own
licences.
