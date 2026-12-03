"""Audio capture and speech segmentation.

Each source (the other people, and optionally your own mic) runs its own
Segmenter thread. It records from one input device, resamples to 16 kHz mono,
and cuts the stream into utterances with a simple adaptive-energy VAD: an
utterance ends after `silence_ms` of quiet, or is force-cut at `max_segment_s`.
"""

from __future__ import annotations

import collections
import queue
import threading
import time
from typing import Callable

import numpy as np
import sounddevice as sd

TARGET_SR = 16_000
FRAME = 480  # 30 ms at 16 kHz
FRAME_MS = 30


def list_input_devices() -> list[str]:
    out = []
    default_in = sd.default.device[0]
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            mark = "*" if i == default_in else " "
            out.append(f"{mark} [{i}] {d['name']}  ({d['max_input_channels']} ch, {int(d['default_samplerate'])} Hz)")
    return out


def find_input_device(name: str) -> int | None:
    """Return the device index whose name contains `name` (case-insensitive).
    Empty name means the system default input."""
    if not name:
        return None
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0 and name.lower() in d["name"].lower():
            return i
    raise SystemExit(
        f"Input device '{name}' not found. Available inputs:\n" + "\n".join(list_input_devices())
    )


def _resample(x: np.ndarray, sr: int) -> np.ndarray:
    if sr == TARGET_SR:
        return x
    n = int(round(len(x) * TARGET_SR / sr))
    if n <= 0:
        return np.zeros(0, dtype=np.float32)
    return np.interp(np.linspace(0, len(x), n, endpoint=False), np.arange(len(x)), x).astype(np.float32)


class Segmenter(threading.Thread):
    def __init__(
        self,
        source: str,
        device: int | None,
        on_segment: Callable[[str, np.ndarray, int, bool], None],
        on_level: Callable[[str, float, bool], None] | None = None,
        on_speech: Callable[[str, bool], None] | None = None,
        on_partial: Callable[[str, int, np.ndarray], None] | None = None,
        partial_every_s: float = 1.5,
        on_early: Callable[[str, int, np.ndarray], None] | None = None,
        early_ms: int = 200,
        silence_ms: int = 700,
        max_segment_s: float = 12.0,
        soft_segment_s: float = 0.0,
        breath_ms: int = 150,
        min_speech_ms: int = 400,
        threshold_db: float = 12.0,
    ):
        super().__init__(daemon=True, name=f"segmenter-{source}")
        self.source = source
        self.device = device
        self.on_segment = on_segment
        self.on_level = on_level
        self.on_speech = on_speech  # (source, True) when speech starts, (source, False) if it is discarded
        # While someone is still talking: (source, segment number, audio so far) every partial_every_s.
        self.on_partial = on_partial
        self.partial_frames = max(1, int(partial_every_s * 1000 / FRAME_MS))
        self.seg_no = 0  # counts every segment that started (kept or discarded)
        # A short pause is probably the end of the sentence: hand the audio over after early_ms
        # so transcription can start before silence_ms has passed. on_segment's last argument
        # says whether that early audio is still the whole segment (nobody spoke again).
        self.on_early = on_early
        self.early_frames = max(1, early_ms // FRAME_MS) if early_ms else 0
        self.silence_frames = max(1, silence_ms // FRAME_MS)
        self.max_frames = int(max_segment_s * 1000 / FRAME_MS)
        # Someone who talks without real pauses: after soft_segment_s, cut at the next short
        # breath (breath_ms) instead of waiting for silence_ms or max_segment_s. 0 = off.
        self.soft_frames = int(soft_segment_s * 1000 / FRAME_MS)
        self.breath_frames = max(1, breath_ms // FRAME_MS)
        self.min_speech_frames = max(1, min_speech_ms // FRAME_MS)
        self.threshold_db = threshold_db
        self._q: queue.Queue[np.ndarray] = queue.Queue()
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        info = sd.query_devices(self.device, "input")
        sr = int(info["default_samplerate"])
        channels = min(2, int(info["max_input_channels"]))

        def callback(indata, frames, t, status):  # audio thread: keep it tiny
            self._q.put(indata.mean(axis=1).copy() if channels > 1 else indata[:, 0].copy())

        with sd.InputStream(device=self.device, samplerate=sr, channels=channels,
                            dtype="float32", blocksize=int(sr * 0.03), callback=callback):
            self._loop(sr)

    def _loop(self, sr: int) -> None:
        buf = np.zeros(0, dtype=np.float32)
        preroll: collections.deque[np.ndarray] = collections.deque(maxlen=10)
        floor = -60.0
        active = False
        frames: list[np.ndarray] = []
        speech_run = speech = silence = next_partial = 0
        early_valid = False
        last_level = 0.0

        while not self._stop.is_set():
            try:
                chunk = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            buf = np.concatenate([buf, _resample(chunk, sr)])
            while len(buf) >= FRAME:
                f, buf = buf[:FRAME], buf[FRAME:]
                db = 20 * np.log10(np.sqrt(np.mean(f * f)) + 1e-10)
                # Noise floor: follows quiet quickly, rises slowly (~0.7 dB/s).
                floor = 0.9 * floor + 0.1 * db if db < floor else floor + 0.02
                is_speech = db > max(floor + self.threshold_db, -55.0)

                if not active:
                    preroll.append(f)
                    speech_run = speech_run + 1 if is_speech else 0
                    if speech_run >= 3:
                        active, frames = True, list(preroll)
                        speech, silence = speech_run, 0
                        self.seg_no += 1
                        next_partial = self.partial_frames
                        early_valid = False
                        if self.on_speech:
                            self.on_speech(self.source, True)
                else:
                    frames.append(f)
                    if is_speech:
                        speech += 1
                        silence = 0
                        early_valid = False
                    else:
                        silence += 1
                    breath = self.soft_frames and len(frames) >= self.soft_frames and silence >= self.breath_frames
                    if silence >= self.silence_frames or len(frames) >= self.max_frames or breath:
                        if speech >= self.min_speech_frames:
                            self.on_segment(self.source, np.concatenate(frames), self.seg_no, early_valid)
                        elif self.on_speech:
                            self.on_speech(self.source, False)
                        active, frames, speech_run = False, [], 0
                        preroll.clear()
                    elif (self.on_early and 0 < self.early_frames == silence < self.silence_frames
                          and speech >= self.min_speech_frames):
                        early_valid = True
                        self.on_early(self.source, self.seg_no, np.concatenate(frames))
                    elif self.on_partial and is_speech and len(frames) >= next_partial:
                        next_partial = len(frames) + self.partial_frames
                        self.on_partial(self.source, self.seg_no, np.concatenate(frames))

                now = time.monotonic()
                if self.on_level and now - last_level > 0.25:
                    last_level = now
                    self.on_level(self.source, float(db), active)
