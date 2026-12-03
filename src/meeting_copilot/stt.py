"""Local speech-to-text. Audio never leaves the computer.

Engines, chosen by the model name in config.toml ([stt] model):
- "auto": Parakeet on Apple Silicon Macs, faster-whisper "small.en" everywhere else.
- a name containing "parakeet" (Apple Silicon): fastest, ~0.1 s per sentence.
- an "mlx-community/whisper-..." name (Apple Silicon): Whisper on the Mac GPU, accepts a glossary.
- anything else is a faster-whisper model (Windows, Linux, Intel Macs): "tiny.en", "base.en",
  "small.en", "medium.en", "distil-large-v3", "large-v3". Uses an NVIDIA GPU when there is one.
"""

from __future__ import annotations

import asyncio
import platform
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np

# Recognizers invent these on near-silence; drop them when they are the whole utterance.
_HALLUCINATIONS = {
    "", "you", "thank you.", "thank you", "thanks.", "thanks for watching!",
    "thanks for watching.", "bye.", "bye", "okay.", "so", "uh", "um", ".",
}


APPLE_SILICON = sys.platform == "darwin" and platform.machine() == "arm64"


def default_model() -> str:
    return "mlx-community/parakeet-tdt-0.6b-v2" if APPLE_SILICON else "small.en"


class Transcriber:
    def __init__(self, model: str, glossary: str = ""):
        model = (model or "auto").strip()
        self.model = default_model() if model.lower() == "auto" else model
        low = self.model.lower()
        if "parakeet" in low:
            self.engine = "parakeet"
        elif low.startswith("mlx-community/"):
            self.engine = "whisper"
        else:
            self.engine = "faster-whisper"
        if self.engine != "faster-whisper" and not APPLE_SILICON:
            raise SystemExit(f"Speech model {self.model!r} needs an Apple Silicon Mac. "
                             "Use [stt] model = \"auto\" or a faster-whisper model such as \"small.en\".")
        self.glossary = glossary.strip() or None
        self._parakeet = None
        self._fw = None
        # One thread: MLX work is serialized, and every audio source shares it.
        self._ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="stt")

    def _run(self, audio: np.ndarray) -> str:
        run = {"parakeet": self._run_parakeet, "whisper": self._run_whisper,
               "faster-whisper": self._run_faster_whisper}[self.engine]
        text = run(audio)
        text = _collapse_repeats(text)
        if text.lower() in _HALLUCINATIONS or self._echoes_glossary(text):
            return ""
        return text

    def _run_parakeet(self, audio: np.ndarray) -> str:
        import mlx.core as mx
        from parakeet_mlx import from_pretrained
        from parakeet_mlx.audio import get_logmel

        if self._parakeet is None:
            self._parakeet = from_pretrained(self.model)
        if float(np.max(np.abs(audio))) < 1e-4:
            return ""  # pure silence
        mel = get_logmel(mx.array(audio), self._parakeet.preprocessor_config)
        return self._parakeet.generate(mel)[0].text.strip()

    def _run_whisper(self, audio: np.ndarray) -> str:
        import mlx_whisper

        r = mlx_whisper.transcribe(
            audio,
            path_or_hf_repo=self.model,
            language="en",
            condition_on_previous_text=False,
            initial_prompt=self.glossary,
            temperature=(0.0, 0.4),
        )
        parts = []
        for s in r.get("segments", []):
            if s.get("no_speech_prob", 0) > 0.6 and s.get("avg_logprob", 0) < -0.8:
                continue
            parts.append(s["text"].strip())
        return " ".join(p for p in parts if p).strip()

    def _run_faster_whisper(self, audio: np.ndarray) -> str:
        if self._fw is None:
            from faster_whisper import WhisperModel
            try:
                self._fw = WhisperModel(self.model, device="cuda", compute_type="float16")
            except Exception:
                self._fw = WhisperModel(self.model, device="cpu", compute_type="int8")
        segments, _ = self._fw.transcribe(
            audio, language="en", beam_size=1, condition_on_previous_text=False,
            initial_prompt=self.glossary, vad_filter=False,
        )
        parts = [s.text.strip() for s in segments if not (s.no_speech_prob > 0.6 and s.avg_logprob < -0.8)]
        return " ".join(p for p in parts if p).strip()

    def _echoes_glossary(self, text: str) -> bool:
        """On noise, Whisper sometimes just repeats its initial_prompt."""
        if not self.glossary or self.engine == "parakeet":
            return False
        terms = {w.strip(".,!?").lower() for w in self.glossary.replace(",", " ").split()}
        words = [w.strip(".,!?").lower() for w in text.split()]
        return len(words) >= 3 and sum(w in terms for w in words) / len(words) >= 0.6

    async def transcribe(self, audio: np.ndarray) -> str:
        return await asyncio.get_running_loop().run_in_executor(self._ex, self._run, audio)

    async def warmup(self) -> None:
        """Downloads the model on first run and loads it into memory."""
        rng = np.random.default_rng(0)
        await self.transcribe((rng.standard_normal(16_000) * 0.01).astype(np.float32))


def _collapse_repeats(text: str, keep: int = 3) -> str:
    """"good, good, good, good, good, ..." -> at most `keep` in a row (a recognizer loop)."""
    out: list[str] = []
    run = 0
    for w in text.split():
        key = w.strip(".,!?").lower()
        if out and key == out[-1].strip(".,!?").lower():
            run += 1
            if run >= keep:
                continue
        else:
            run = 0
        out.append(w)
    return " ".join(out)
