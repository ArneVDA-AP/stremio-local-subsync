"""Listen to a few short windows of a video and record where people speak."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import onnxruntime

from .align import STEP, Window

RATE = 16000
FRAME = 512  # samples, 32 ms
CONTEXT = 64
# Places to listen, as fractions of the video, in rounds. A later round only runs when the evidence is still weak.
ROUNDS = ((0.09, 0.50, 0.90), (0.25, 0.37, 0.72), (0.16, 0.33, 0.61, 0.82, 0.43, 0.04),
          (0.12, 0.20, 0.29, 0.46, 0.55, 0.66, 0.77, 0.86))
WINDOW_BYTES = 40_000_000
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_tool(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    local, programs = Path(os.environ.get("LOCALAPPDATA", "")), Path(os.environ.get("ProgramFiles", ""))
    for root, pattern in ((local, "Microsoft/WinGet/Packages/*FFmpeg*/*/bin"), (local, "Programs/*tremio*"),
                          (local, "Programs/LNV/*tremio*"), (programs, "*tremio*")):
        for path in sorted(root.glob(f"{pattern}/{name}.exe"), reverse=True):
            return str(path)
    raise FileNotFoundError(f"{name} was not found")


class SpeechDetector:
    def __init__(self) -> None:
        spec = importlib.util.find_spec("silero_vad")
        model = Path(spec.submodule_search_locations[0]) / "data" / "silero_vad.onnx"
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        options.log_severity_level = 3
        self._session = onnxruntime.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])

    def __call__(self, pcm: np.ndarray) -> np.ndarray:
        frames = len(pcm) // FRAME
        padded = np.concatenate((np.zeros(CONTEXT, np.float32), pcm[:frames * FRAME]))
        state = np.zeros((2, 1, 128), np.float32)
        rate = np.array(RATE, np.int64)
        out = np.empty(frames, np.float32)
        for i in range(frames):
            chunk = padded[None, i * FRAME:i * FRAME + FRAME + CONTEXT]
            p, state = self._session.run(None, {"input": chunk, "state": state, "sr": rate})
            out[i] = p[0, 0]
        return out


_detector: SpeechDetector | None = None
_detector_lock = threading.Lock()


def detector() -> SpeechDetector:
    global _detector
    with _detector_lock:
        if _detector is None:
            _detector = SpeechDetector()
        return _detector


class SpeechMap:
    """The speech windows of one video. They are shared by all subtitles of that video."""

    def __init__(self, url: str, headers: dict[str, str] | None = None) -> None:
        self.url, self.headers = url, dict(headers or {})
        self.duration = 0.0
        self.fps: float | None = None
        self.windows: dict[float, Window] = {}
        self.errors: list[str] = []
        self._tried: set[float] = set()
        self._filter = "aresample=async=1:first_pts=0"
        self._stream = "0:a:0"
        self._length = 60.0
        self._lock = threading.Lock()

    def resolve(self) -> None:
        if self.url.startswith("http") and "127.0.0.1" not in self.url:
            # Resolve redirects once, so that the addon behind the link gets one request and not one per window.
            request = urllib.request.Request(self.url, headers={"User-Agent": "Mozilla/5.0", **self.headers, "Range": "bytes=0-0"})
            with urllib.request.urlopen(request, timeout=30) as r:
                self.url = r.geturl()

    def open(self) -> None:
        run = subprocess.run([find_tool("ffprobe"), "-v", "error", *self._input_options(), "-show_format", "-show_streams",
                              "-of", "json", self.url], capture_output=True, timeout=60, creationflags=NO_WINDOW)
        info = json.loads(run.stdout or b"{}")
        self.duration = float(info.get("format", {}).get("duration") or 0)
        audio = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
        if self.duration < 60 or not audio:
            raise RuntimeError("the video could not be read, or it has no sound")
        track = next((s for s in audio if s.get("disposition", {}).get("default")), audio[0])
        self._stream = f"0:{track['index']}"
        if str(track.get("channel_layout", "")).startswith(("5.", "7.")):
            self._filter = "pan=mono|c0=FC," + self._filter  # films keep dialogue in the centre channel
        for s in info["streams"]:
            if s.get("codec_type") == "video" and "/" in s.get("avg_frame_rate", ""):
                a, b = map(int, s["avg_frame_rate"].split("/"))
                if a and b and a / b < 121:
                    self.fps = a / b
                    break
        rate = float(info["format"].get("bit_rate") or 5_000_000) / 8
        self._length = min(60.0, max(25.0, WINDOW_BYTES / rate), self.duration / 8)

    def _input_options(self) -> list[str]:
        if not self.url.startswith("http"):
            return []
        options = ["-rw_timeout", "30000000", "-user_agent", self.headers.get("User-Agent", "Mozilla/5.0")]
        extra = "".join(f"{k}: {v}\r\n" for k, v in self.headers.items() if k.lower() != "user-agent")
        return options + (["-headers", extra] if extra else [])

    def _listen(self, start: float) -> None:
        command = [find_tool("ffmpeg"), "-v", "error", "-nostdin", *self._input_options(), "-ss", f"{start:.3f}", "-i", self.url,
                   "-t", f"{self._length:.3f}", "-map", self._stream, "-vn", "-sn", "-af", self._filter, "-ac", "1",
                   "-ar", str(RATE), "-f", "s16le", "-"]
        try:
            run = subprocess.run(command, capture_output=True, timeout=75, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            self.errors.append(f"window at {start:.0f} s took too long")
            return
        pcm = np.frombuffer(run.stdout[:len(run.stdout) // 2 * 2], np.int16).astype(np.float32) / 32768
        if len(pcm) < 10 * RATE:
            self.errors.append(f"window at {start:.0f} s gave no sound")
            with self._lock:
                self._tried.discard(start)  # perhaps the network was away for a moment
            return
        window = Window(start, detector()(pcm))
        with self._lock:
            self.windows[start] = window

    def listen_at(self, times: list[float]) -> None:
        todo = []
        with self._lock:
            for t in times:
                start = round(min(max(t - self._length / 2, 0.0), self.duration - self._length), 3)
                if start not in self._tried:
                    self._tried.add(start)
                    todo.append(start)
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(self._listen, todo))

    def listen(self, fractions: tuple[float, ...]) -> None:
        self.listen_at([f * self.duration for f in fractions])

    @property
    def length(self) -> float:
        return self._length

    def snapshot(self) -> list[Window]:
        with self._lock:
            return sorted(self.windows.values(), key=lambda w: w.start)


assert abs(FRAME / RATE - STEP) < 1e-9
