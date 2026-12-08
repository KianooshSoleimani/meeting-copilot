"""Wires audio -> STT -> LLM (any supported AI) -> browser UI, with each meeting saved as a session."""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import time
import tomllib
import webbrowser
from datetime import datetime
from pathlib import Path

import numpy as np
from aiohttp import WSMsgType, web

from .audio import Segmenter, find_input_device, list_input_devices
from .llm import (ANSWER_PROMPT, ASK_PROMPT, SUMMARY_PROMPT, TRANSLATE_PROMPT, Answerer, Asker, LLMSession,
                  SessionPool, Summarizer, Translator, make_session, resolve_gemini_api_key, OPENAI_COMPAT)
from .store import Line, Session, Store
from .stt import Transcriber

ROOT = Path(__file__).resolve().parents[2]
STATIC = Path(__file__).resolve().parent / "static"


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


class Hub:
    """Pushes live events to every open page."""

    def __init__(self) -> None:
        self.sockets: set[web.WebSocketResponse] = set()

    async def send(self, event: dict) -> None:
        for ws in list(self.sockets):
            try:
                await ws.send_json(event)
            except Exception:
                self.sockets.discard(ws)


# --------------------------------------------------------- sentence joins ----

# A sentence can't really end on these, even if Whisper put a "." or "?" after them.
_DANGLING = set("""a an the to of for with about from into on at by as and or but because if than
whose when where while my your our their its i we they he she very""".split())


_AUX = set("is are was were be been am will would can could should must may might do does did have has had".split())
_SUBJECTS = set("i you we they he she it that this there these those who what".split())


def _join(head: str, tail: str) -> str:
    """Glue a continuation onto an unfinished sentence: drop the stop Whisper
    guessed at the pause and the capital it gave the next fragment."""
    head = head.rstrip().rstrip(".?!…").rstrip()
    tail = tail.strip()
    first = tail.split(" ", 1)[0]
    if first[:1].isupper() and first[1:].islower() and first not in ("I", "I'm", "I've", "I'll", "I'd"):
        tail = tail[0].lower() + tail[1:]
    return f"{head} {tail}"


# provider -> (name shown in the app, what to do when it cannot be reached, default fast model, default smart model)
PROVIDERS = {
    "claude-code": ("Claude", "Claude Code is not logged in. In a terminal run: claude auth login   then restart.", "haiku", "sonnet"),
    "anthropic": ("Claude API", "Set ANTHROPIC_API_KEY (console.anthropic.com), then restart.", "claude-haiku-5-5", "claude-sonnet-5-5"),
    "chatgpt": ("ChatGPT", "Codex CLI is not logged in. In a terminal run: codex login   then restart.", "", ""),
    "openai": ("OpenAI", "Set OPENAI_API_KEY (platform.openai.com), then restart.", "gpt-5-mini", "gpt-5-mini"),
    "gemini": ("Gemini", "Set GEMINI_API_KEY (aistudio.google.com/apikey), then restart.", "gemini-3.5-flash-lite", "gemini-3.5-flash"),
    "antigravity": ("Antigravity", "Open Antigravity.app and sign in with Google, then restart.", "gemini-3.6-flash", "gemini-3.6-flash"),
    "openrouter": ("OpenRouter", "Set OPENROUTER_API_KEY (openrouter.ai/keys), then restart.", "", ""),
    "groq": ("Groq", "Set GROQ_API_KEY (console.groq.com/keys), then restart.", "", ""),
    "deepseek": ("DeepSeek", "Set DEEPSEEK_API_KEY (platform.deepseek.com), then restart.", "deepseek-chat", "deepseek-chat"),
    "mistral": ("Mistral", "Set MISTRAL_API_KEY (console.mistral.ai), then restart.", "mistral-small-latest", "mistral-small-latest"),
    "ollama": ("Ollama", "Start Ollama (ollama serve) and pull the model in config.toml (ollama pull <model>).", "", ""),
    "lmstudio": ("LM Studio", "Open LM Studio, load a model and start its local server (port 1234).", "", ""),
    "openai-compatible": ("AI service", "Check base_url, model and the API key variable in config.toml.", "", ""),
}
_ALIASES = {"claude": "claude-code", "claude-cli": "claude-code", "anthropic-api": "anthropic", "claude-api": "anthropic",
            "codex": "chatgpt", "openai-codex": "chatgpt", "chatgpt-codex": "chatgpt", "agy": "antigravity",
            "antigravity-cli": "antigravity"}


def _provider(name: str) -> str:
    name = name.strip().lower()
    return _ALIASES.get(name, name)


def _llm_section(cfg: dict) -> dict:
    return cfg.get("llm") or {}


def _provider_label(provider: str) -> str:
    return PROVIDERS.get(provider, ("AI",))[0]


def _llm_problem(provider: str, err: Exception) -> str:
    """A message the user can act on, for an error from the active LLM backend."""
    text = str(err)
    low = text.lower()
    name, help_text = PROVIDERS.get(provider, ("AI", "Check the [llm] section of config.toml."))[:2]
    if any(k in low for k in ("usage limit", "rate limit", "429", "quota", "resource_exhausted",
                              "too many requests", "free tier")):
        return f"{name} usage or rate limit reached: {text[:160]}"
    if any(k in low for k in ("api key", "api_key", "missing", "401", "403", "unauthorized", "authenticat",
                              "login", "logged in", "sign in", "not found", "connection", "connect")):
        return f"{name} cannot be reached. {help_text}"
    return f"{name} is not answering: {text[:200]}"


_ASK_START = ("what", "when", "where", "why", "how", "who", "which", "can", "could", "would", "will",
              "do", "does", "did", "is", "are", "should", "any", "anyone", "anybody", "has", "have")
_ASK_PHRASES = ("what do you think", "any thoughts", "any update", "any questions", "can someone",
                "could someone", "does anyone", "who can", "your thoughts", "let me know", "tell us",
                "go ahead", "your turn", "over to you", "update us", "walk us through")


def _asks_something(text: str) -> bool:
    """A question or request to anyone in the room (used only while it's your turn)."""
    t = text.strip().lower()
    if "?" in t or any(p in t for p in _ASK_PHRASES):
        return True
    first = t.split(" ", 1)[0].strip(",.") if t else ""
    return first in _ASK_START and len(t.split()) >= 4


DISCUSS_PROMPT = ("Suggest what I should say now. Read the CURRENT DISCUSSION as a whole first: work out what "
                  "topic they are on and what is actually being asked, proposed or decided. The question may have "
                  "been asked several lines back or built up over several lines, and the last line may only be a "
                  "fragment, a reaction or a side remark: answer the real point of the discussion, not just the last "
                  "line. If nobody asked anything, give my useful opinion or next step on that topic.")

IDEA_PROMPT = ("Nobody asked me, but I want to add my own suggestion to the CURRENT DISCUSSION. Work out what "
               "they are trying to solve or decide right now, then give me ONE strong, practical idea I can say out "
               "loud: the concrete proposal first (for example \"What if we...\" or \"One idea: ...\"), then the main "
               "reason or benefit, and the first step if it helps. Build on what was already said: do not repeat an "
               "idea someone already gave; improve it or offer a better alternative, and name the trade-off if there "
               "is a real one. Keep it short enough to say in about 15 seconds.")

IDEA_ROUGH = ("Nobody asked me, but I want to suggest this in the CURRENT DISCUSSION. My rough idea (maybe in my "
              "own language or broken English): {idea}\nTurn it into what I should say: keep my idea and its meaning, "
              "make it clear and convincing for this discussion, add the main reason, and fix it only where it is "
              "clearly wrong or missing something important (then say that briefly in the translation part). "
              "Keep it short enough to say in about 15 seconds.")

TURN_PROMPT = ("It's my turn to speak now. Read the CURRENT DISCUSSION as a whole and suggest what I should say: "
               "answer the most recent open question or request (to me or to the whole group). If nobody asked "
               "anything, give my short update or opinion on the topic they are discussing right now.")


def _norm(text: str) -> str:
    return " ".join("".join(c for c in text.lower() if c.isalnum() or c.isspace()).split())


def _echo_share(mine: str, heard: str) -> float:
    """How much of a mic sentence was also heard from the meeting (0..1): high = the mic
    only picked up the speakers, not you."""
    words = [w for w in _norm(mine).split() if len(w) > 1 or w.isdigit()]
    if not words:
        return 1.0
    pool = set(_norm(heard).split())
    return sum(w in pool for w in words) / len(words)


def _is_complete(text: str) -> bool:
    """Ends like a finished sentence, or is long enough to translate anyway."""
    t = text.rstrip().rstrip('"\')')
    if len(t.split()) > 60:
        return True
    if not t.endswith((".", "?", "!")) or t.endswith(("...", "…")):
        return False
    words = [w.strip(",").lower() for w in t.rstrip(".?!").split()]
    last, prev = (words[-1] if words else ""), (words[-2] if len(words) > 1 else "")
    if last in _DANGLING:
        return False
    # "The next step is." is cut off; "Here it is." and "Yes, we can." are not.
    return not (t.endswith(".") and last in _AUX and prev not in _SUBJECTS)


# -------------------------------------------------------------------- app ----

class Copilot:
    def __init__(self, cfg: dict, profile_path: Path, data_dir: Path | None = None):
        me, audio, stt, llm = cfg.get("me", {}), cfg.setdefault("audio", {}), cfg.get("stt", {}), _llm_section(cfg)
        self.cfg = cfg
        self.name = str(me.get("name", "")).strip() or "Me"
        self.provider = _provider(str(llm.get("provider", "claude-code")))
        if self.provider not in PROVIDERS:
            raise SystemExit(f"Unknown [llm] provider {self.provider!r} in config.toml. "
                             f"Use one of: {', '.join(PROVIDERS)}")
        self.lang = str(me.get("language", "Persian")).strip() or "Persian"
        self.provider_label = _provider_label(self.provider)
        self.profile_path = profile_path
        self.store = Store(data_dir or ROOT / "data")
        self.settings = self.store.load_settings(
            {"translate": True, "always_answer": llm.get("always_answer", False),
             "live_preview": llm.get("live_preview", True)})
        # Live session = the one audio goes into. Reuse the newest if it is still empty.
        self.session = self.store.latest_unused() or self.store.create(self.name)
        self.hub = Hub()
        self.stt = Transcriber(stt.get("model", "auto"), stt.get("glossary", ""))
        aliases = ", ".join([self.name, *me.get("aliases", [])])
        prompt = TRANSLATE_PROMPT.format(name=self.name, aliases=aliases, lang=self.lang)
        gemini_key = resolve_gemini_api_key(os.environ.get(str(llm.get("api_key_env", ""))) if llm.get("api_key_env") else None)

        def session(model: str, system: str, thinking: str = "minimal") -> LLMSession:
            return make_session(self.provider, model, system, stream=True, gemini_api_key=gemini_key,
                                thinking=thinking, llm=llm)

        default_fast, default_smart = PROVIDERS[self.provider][2:]
        if self.provider != "chatgpt" and not (llm.get("model") or llm.get("translate_model") or default_fast):
            raise SystemExit(f"Set the model to use in config.toml ([llm] model = \"...\") for {self.provider_label}.")
        default_fast = llm.get("model") or default_fast
        default_smart = llm.get("model") or default_smart or default_fast
        translate_model = llm.get("translate_model", default_fast)
        answer_model = llm.get("answer_model", default_smart)
        summary_model = llm.get("summary_model", answer_model)
        ask_model = llm.get("ask_model", summary_model)
        translate_thinking = str(llm.get("translate_thinking", "minimal"))
        answer_thinking = str(llm.get("answer_thinking", "minimal"))
        summary_thinking = str(llm.get("summary_thinking", "low"))
        ask_thinking = str(llm.get("ask_thinking", "low"))

        self.translator = Translator(SessionPool(
            lambda: session(translate_model, prompt, translate_thinking),
            size=max(1, llm.get("parallel", 3))), self.lang)
        self.answerer = Answerer(session(answer_model, ANSWER_PROMPT.format(name=self.name, lang=self.lang), answer_thinking))
        # Started on first use: most runs never ask for a summary.
        self.summarizer = Summarizer(session(summary_model, SUMMARY_PROMPT.format(name=self.name, lang=self.lang), summary_thinking))
        self.summarizing: set[str] = set()
        self.asker = Asker(session(ask_model, ASK_PROMPT.format(name=self.name, lang=self.lang), ask_thinking))
        self.earlier = self.store.earlier_notes(self.session.id)  # notes of past meetings, for answers
        self.segments: asyncio.Queue[tuple[str, np.ndarray, int, bool]] = asyncio.Queue()
        self.early: dict[str, tuple[int, asyncio.Task]] = {}  # transcription started during the pause, per source
        self.to_translate: asyncio.Queue[tuple[Session, Line]] = asyncio.Queue()
        self.segmenters: list[Segmenter] = []
        # A sentence cut by a pause stays "open" so the next fragment can join it.
        self.continue_s = audio.get("continue_s", 1.5)
        self.max_open_words = audio.get("max_open_words", 12)
        self.open: dict[str, Line] = {}
        self.timers: dict[str, asyncio.TimerHandle] = {}
        self.speaking: dict[str, bool] = {}
        self.llm_problem: str | None = None  # shown as a banner in the page while set
        # "My turn": answers are suggested only while this is armed (unless always_answer is on).
        self.turn_s = float(cfg.get("answers", {}).get("turn_minutes", 3)) * 60
        self.turn_until = 0.0
        self.silence_s = audio.get("silence_ms", 400) / 1000
        self.last_end: dict[str, float] = {}  # when the speaker last stopped talking, per source
        # Echo filter for laptop speakers: the mic also hears the meeting. A mic sentence that
        # repeats what the meeting audio said a moment ago is dropped instead of shown as yours.
        self.echo_filter = bool(audio.get("echo_filter", True)) and bool(audio.get("me_device"))
        self.echo_share = float(audio.get("echo_share", 0.6))
        self.them_heard: list[tuple[float, str]] = []  # (time, text) from the meeting audio
        self.them_pending = 0  # meeting-audio segments not transcribed yet
        # Live preview while someone talks.
        self.partial_every_s = audio.get("partial_every_s", 1.5)
        self.seg_done: dict[str, int] = {}  # number of the last segment that ended, per source
        self.stt_busy = False
        self.interim_running: set[str] = set()
        self.preview_cache: dict[str, asyncio.Future] = {}  # normalized English -> translation, reused for the final

    def profile(self) -> str:
        return self.profile_path.read_text(encoding="utf-8") if self.profile_path.exists() else ""

    def get_session(self, sid: str) -> Session:
        return self.session if sid == self.session.id else self.store.load(sid)

    def _problem_text(self, err: Exception) -> str:
        return _llm_problem(self.provider, err)

    async def _llm_state(self, err: Exception | None) -> None:
        problem = self._problem_text(err) if err else None
        if problem != self.llm_problem:
            self.llm_problem = problem
            log(f"LLM PROBLEM: {problem}" if problem else f"{self.provider_label} is answering again")
            await self.hub.send({"type": "llm", "problem": problem})

    async def check_llm(self) -> None:
        """One tiny request at startup, so a bad login/key is reported before the meeting."""
        try:
            await self.answerer.session.ask("Reply with only the word OK.")
            await self._llm_state(None)
        except Exception as e:
            await self._llm_state(e)

    # --- audio thread -> asyncio
    def start_audio(self, loop: asyncio.AbstractEventLoop, start: bool = True) -> None:
        a = self.cfg["audio"]

        def on_segment(source: str, audio: np.ndarray, seg_no: int, early_ok: bool) -> None:
            loop.call_soon_threadsafe(self._segment_ready, source, audio, seg_no, early_ok)

        def on_early(source: str, seg_no: int, audio: np.ndarray) -> None:
            loop.call_soon_threadsafe(self._early_ready, source, seg_no, audio)

        def on_level(source: str, db: float, active: bool) -> None:
            asyncio.run_coroutine_threadsafe(
                self.hub.send({"type": "level", "source": source, "db": round(db, 1), "active": active}), loop)

        def on_speech(source: str, started: bool) -> None:
            loop.call_soon_threadsafe(self._speech_event, source, started)

        def on_partial(source: str, seg_no: int, audio: np.ndarray) -> None:
            loop.call_soon_threadsafe(self._partial_ready, source, seg_no, audio)

        def make(source: str, device: int | None) -> Segmenter:
            return Segmenter(source, device, on_segment, on_level, on_speech, on_partial,
                             partial_every_s=self.partial_every_s, on_early=on_early,
                             early_ms=a.get("early_ms", 200),
                             silence_ms=a.get("silence_ms", 400), max_segment_s=a.get("max_segment_s", 12),
                             soft_segment_s=a.get("soft_segment_s", 6), breath_ms=a.get("breath_ms", 150))

        self.make_segmenter = make  # also used by the timing tests
        if not start:
            return
        sources = [("them", a.get("them_device", ""))]
        if a.get("me_device"):
            sources.append(("me", a["me_device"]))
        for source, dev in sources:
            s = make(source, find_input_device(dev))
            s.start()
            self.segmenters.append(s)
            log(f"listening: {source} <- {dev or 'system default input'}")

    # --- speech -> lines
    async def stt_worker(self) -> None:
        while True:
            source, audio, seg_no, early_ok = await self.segments.get()
            t0 = time.monotonic()
            early = self.early.pop(source, None)
            self.stt_busy = True
            try:
                if early_ok and early and early[0] == seg_no:
                    text = await early[1]  # same audio, already transcribed (or nearly) during the pause
                else:
                    text = await self.stt.transcribe(audio)
            except Exception as e:
                log(f"speech recognition error: {e}")
                continue
            finally:
                self.stt_busy = False
                if source == "them":
                    self.them_pending = max(0, self.them_pending - 1)
            if not text:
                if source in self.open:
                    self._arm(source)  # it was noise; resume the countdown
                continue
            log(f"{source} ({len(audio)/16000:.1f}s audio, stt {time.monotonic()-t0:.1f}s): {text}")
            if source == "me" and self.echo_filter:
                asyncio.create_task(self._mine_or_echo(text))
            else:
                await self.add_text(source, text)

    async def add_text(self, who: str, text: str, final: bool = False) -> None:
        s = self.session
        if who == "them":
            self.them_heard.append((time.monotonic(), text))
        line = self.open.get(who)
        if line:
            line.en = _join(line.en, text)
            await self.hub.send({"type": "line_update", "session": s.id, "id": line.id, "who": who, "en": line.en})
        else:
            line = s.add_line(who, text)
            self.open[who] = line
            await self.hub.send({"type": "line", "session": s.id, "line": line.__dict__})
        self.store.save(s)
        # A long unfinished line is translated as it is: the rest becomes the next line, so
        # a translation that is already on screen never has to be rewritten.
        if final or _is_complete(line.en) or len(line.en.split()) >= self.max_open_words:
            self._finalize(who)
        else:
            self._arm(who)
            if who == "them":
                asyncio.create_task(self._provisional(s, line))

    async def _mine_or_echo(self, text: str) -> None:
        """A mic sentence: wait until the meeting audio of the same moment is transcribed, then
        drop it if it only repeats that (speaker echo); otherwise it is yours."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < 6 and (self.them_pending or self.speaking.get("them")):
            await asyncio.sleep(0.1)
        now = time.monotonic()
        self.them_heard = [(t, x) for t, x in self.them_heard if now - t < 30]
        heard = " ".join(x for t, x in self.them_heard if now - t < 20)
        share = _echo_share(text, heard)
        if share >= self.echo_share:
            log(f"echo dropped ({share:.0%} heard from the meeting): {text}")
            return
        await self.add_text("me", text)

    def _segment_ready(self, who: str, audio: np.ndarray, seg_no: int = 0, early_ok: bool = False) -> None:
        self.last_end[who] = time.monotonic() - self.silence_s  # the segment ended after this much silence
        self.seg_done[who] = self.seg_done.get(who, 0) + 1
        self.speaking[who] = False  # add_text will arm the timer once it is transcribed
        if who == "them":
            self.them_pending += 1
        self.segments.put_nowait((who, audio, seg_no, early_ok))

    def _arm(self, who: str) -> None:
        if t := self.timers.pop(who, None):
            t.cancel()
        if self.speaking.get(who):
            return  # the next fragment is already being spoken
        # The pause is counted from when they stopped talking, not from when Whisper finished.
        left = self.continue_s - (time.monotonic() - self.last_end.get(who, time.monotonic()))
        if left <= 0:
            self._finalize(who)
        else:
            self.timers[who] = asyncio.get_running_loop().call_later(left, self._finalize, who)

    def _speech_event(self, who: str, started: bool) -> None:
        self.speaking[who] = started
        if not started:
            self.seg_done[who] = self.seg_done.get(who, 0) + 1
        if who not in self.open:
            return
        if started:
            if time.monotonic() - self.last_end.get(who, 0) > self.continue_s:
                self._finalize(who)  # the pause was too long: this is a new sentence
            elif t := self.timers.pop(who, None):
                t.cancel()  # still talking: wait for the next fragment instead of closing the line
        else:
            self._arm(who)

    def _finalize(self, who: str) -> None:
        if t := self.timers.pop(who, None):
            t.cancel()
        line = self.open.pop(who, None)
        if line and who == "them":
            self.to_translate.put_nowait((self.session, line))

    # --- live preview (not saved; replaced by the final translation)
    def _preview_on(self) -> bool:
        return self.settings["live_preview"] and self.settings["translate"]

    def _partial_ready(self, who: str, seg_no: int, audio: np.ndarray) -> None:
        if not self.settings["live_preview"] or who != "them":
            return
        if self.stt_busy or not self.segments.empty() or who in self.interim_running:
            return  # finished sentences come first
        self.interim_running.add(who)
        asyncio.create_task(self._interim(who, seg_no, audio))

    async def _interim(self, who: str, seg_no: int, audio: np.ndarray) -> None:
        stale = lambda: seg_no <= self.seg_done.get(who, 0)
        try:
            text = await self.stt.transcribe(audio)
            if not text or stale():
                return
            s, open_line = self.session, self.open.get(who)
            en = _join(open_line.en, text) if open_line else text
            await self.hub.send({"type": "interim", "session": s.id, "who": who, "en": en})
            if not self._preview_on() or len(en.split()) < 4:
                return

            async def on_partial(fa: str) -> None:
                if not stale():
                    await self.hub.send({"type": "interim_fa", "session": s.id, "who": who, "fa": fa})

            self._spawn_preview(s.recent(8, before_id=open_line.id if open_line else None), en, on_partial)
        except Exception as e:
            log(f"preview error: {e}")
        finally:
            self.interim_running.discard(who)

    def _early_ready(self, who: str, seg_no: int, audio: np.ndarray) -> None:
        """A short pause started: transcribe (and translate) now instead of waiting for it to end."""
        if not self.segments.empty():
            return  # finished sentences come first
        self.early[who] = (seg_no, asyncio.create_task(self._early(who, seg_no, audio)))

    async def _early(self, who: str, seg_no: int, audio: np.ndarray) -> str:
        text = await self.stt.transcribe(audio)
        current = self.early.get(who)
        if not text or who != "them" or not current or current[0] != seg_no:
            return text
        s, open_line = self.session, self.open.get(who)
        en = _join(open_line.en, text) if open_line else text
        await self.hub.send({"type": "interim", "session": s.id, "who": who, "en": en})
        if _norm(en) in self.preview_cache or not self.settings["translate"]:
            return text
        context = s.recent(8, before_id=open_line.id if open_line else None)
        if self._preview_on():
            async def on_partial(fa: str) -> None:
                await self.hub.send({"type": "interim_fa", "session": s.id, "who": who, "fa": fa})

            self._spawn_preview(context, en, on_partial)
        elif _is_complete(en) or len(en.split()) >= self.max_open_words:
            # Steady mode: translate ahead without showing it; the final line reuses the result.
            self._spawn_preview(context, en, None)
        return text

    async def _provisional(self, s: Session, line: Line) -> None:
        """A translation for a sentence that is still open (the speaker paused mid-way)."""
        if not self._preview_on():
            return
        en = line.en

        async def on_partial(fa: str) -> None:
            if self.open.get(line.who) is line and line.en == en:
                await self.hub.send({"type": "fa_provisional", "session": s.id, "ids": [line.id], "fa": fa})

        fut = self.preview_cache.get(_norm(en))
        if fut:  # already translated (or being translated) as a preview: reuse it
            r = await fut
            if r:
                await on_partial(r["fa"])
                return
        self._spawn_preview(s.recent(8, before_id=line.id), en, on_partial)

    def _spawn_preview(self, context: list[str], en: str, on_partial) -> bool:
        """Translate a preview in the background and keep the result (even while it is
        still running), so the final sentence with the same text reuses it."""
        cs = self.translator.pool.try_acquire_spare()
        if cs is None:
            return False
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.preview_cache[_norm(en)] = fut
        while len(self.preview_cache) > 40:
            self.preview_cache.pop(next(iter(self.preview_cache)))

        async def run() -> None:
            try:
                fut.set_result(await self.translator.translate(context, [en], on_partial, session=cs))
            except Exception as e:
                fut.set_result(None)
                log(f"preview error: {e}")
            finally:
                self.translator.pool.release(cs)

        asyncio.create_task(run())
        return True

    # --- lines -> translation + question detection
    async def translate_worker(self) -> None:
        while True:
            items = [await self.to_translate.get()]
            cs = await self.translator.pool.acquire()
            while not self.to_translate.empty():  # sessions were busy: send everything waiting in one go
                items.append(self.to_translate.get_nowait())
            asyncio.create_task(self._translate_items(items, cs))

    async def _translate_items(self, items: list[tuple[Session, Line]], cs: LLMSession) -> None:
        try:
            groups: dict[str, list[tuple[Session, Line]]] = {}
            for s, l in items:
                groups.setdefault(s.id, []).append((s, l))
            for group in groups.values():
                await self.translate_batch(group[0][0], [l for _, l in group], cs)
        finally:
            self.translator.pool.release(cs)

    async def translate_batch(self, s: Session, batch: list[Line], cs: LLMSession) -> None:
        show = self.settings["translate"]
        auto = self.settings["always_answer"] or self.turn_on()
        if not (show or auto):
            return  # nothing to show and not your turn: no LLM call at all
        ids = [l.id for l in batch]

        async def on_partial(fa: str) -> None:
            await self.hub.send({"type": "fa_partial", "session": s.id, "ids": ids, "fa": fa})

        t0 = time.monotonic()
        # A preview of exactly this sentence may already be translated; use it once, then forget it.
        fut = self.preview_cache.pop(_norm(batch[0].en), None) if len(batch) == 1 else None
        cached = await fut if fut else None
        try:
            r = cached or await self.translator.translate(
                s.recent(8, before_id=batch[0].id), [l.en for l in batch], on_partial if show else None,
                session=cs)
        except Exception as e:
            log(f"translate error: {e}")
            await self._llm_state(e)
            await self.hub.send({"type": "error", "text": f"Translation failed: {e}"})
            if show:
                await self.hub.send({"type": "fa", "session": s.id, "ids": ids, "fa": "⚠ translation failed"})
            return
        log(f"fa ({time.monotonic()-t0:.1f}s{', from preview' if cached else ''}): {r['fa']}  to_me={r['to_me']}")
        await self._llm_state(None)
        if show:
            for l in batch:
                l.fa = r["fa"] if l is batch[-1] else ""
            await self.hub.send({"type": "fa", "session": s.id, "ids": ids, "fa": r["fa"]})
        if r["to_me"]:
            batch[-1].to_me = True
            await self.hub.send({"type": "to_me", "session": s.id, "id": batch[-1].id})
        if self.settings["always_answer"] and r["to_me"]:
            asyncio.create_task(self.suggest(s, r["question"] or batch[-1].en))
        elif self.turn_on() and s is self.session and (r["to_me"] or _asks_something(" ".join(l.en for l in batch))):
            await self.set_turn(True, suggest_now=False)  # a new question: keep it armed a bit longer
            asyncio.create_task(self.suggest(s, r["question"] or " ".join(l.en for l in batch)))
        self.store.save(s)

    # --- answers
    async def suggest(self, s: Session, question: str, label: str | None = None) -> None:
        a = s.add_answer(label or question)
        await self.hub.send({"type": "answer_start", "session": s.id, "answer": a.__dict__})

        async def on_delta(text: str) -> None:
            await self.hub.send({"type": "answer_delta", "session": s.id, "id": a.id, "text": text})

        try:
            previous = [f"Q: {p.question}\nA: {p.text.split('---')[0].strip()}"
                        for p in s.answers[-4:-1] if p.text and not p.text.startswith("(failed")]
            if label and len(s.lines) == 0:
                question += " (The meeting transcript is still empty: suggest a short, natural opening update from the notes.)"
            before, current = s.split_recent(80)
            a.text = await self.answerer.suggest(self.profile(), s.context, before, question, on_delta,
                                                 earlier=self.earlier, previous=previous, brief=s.brief,
                                                 current=current)
            log(f"answer: {a.text}")
            await self._llm_state(None)
        except Exception as e:
            log(f"answer error: {e}")
            await self._llm_state(e)
            a.text = f"(failed: {self._problem_text(e)})"
        self.store.save(s)
        await self.hub.send({"type": "answer_done", "session": s.id, "answer": a.__dict__})

    # --- my turn
    def turn_on(self) -> bool:
        return time.monotonic() < self.turn_until

    def turn_state(self) -> dict:
        left = max(0, round(self.turn_until - time.monotonic()))
        return {"on": left > 0, "left": left, "minutes": self.turn_s / 60}

    async def set_turn(self, on: bool, suggest_now: bool = True) -> None:
        was = self.turn_on()
        self.turn_until = time.monotonic() + self.turn_s if on else 0.0
        if on and not was:
            log("my turn: ON")
            if suggest_now:
                asyncio.create_task(self.turn_suggest())
        elif not on and was:
            log("my turn: off")
        await self.hub.send({"type": "turn", **self.turn_state()})

    async def turn_suggest(self) -> None:
        s = self.session
        them = [l.en for l in s.lines if l.who == "them"][-1:]
        last = them[0] if them else ""
        label = "▶ My turn" + (f' · "{last[:110]}{"…" if len(last) > 110 else ""}"' if last else "")
        await self.suggest(s, TURN_PROMPT, label=label)

    async def turn_watch(self) -> None:
        while True:
            await asyncio.sleep(2)
            if self.turn_until and not self.turn_on():
                self.turn_until = 0.0
                log("my turn: off (no new question)")
                await self.hub.send({"type": "turn", **self.turn_state()})

    async def api_turn(self, req: web.Request) -> web.Response:
        """Body: {"on": bool} or {"toggle": true}; optional "suggest": false (no instant answer)."""
        body = await req.json() if req.can_read_body else {}
        on = (not self.turn_on()) if body.get("toggle") else bool(body.get("on", True))
        await self.set_turn(on, suggest_now=body.get("suggest", True))
        return web.json_response(self.turn_state())

    # --- summary
    async def summarize(self, s: Session) -> None:
        self.summarizing.add(s.id)
        await self.hub.send({"type": "summary_start", "session": s.id})

        async def on_delta(text: str) -> None:
            await self.hub.send({"type": "summary_delta", "session": s.id, "text": text})

        error = None
        try:
            answers = [f"Q: {a.question}\nA: {a.text.split('---')[0].strip()}" for a in s.answers if a.text]
            text = await self.summarizer.summarize(s.title, s.context, s.recent(100_000), answers, on_delta)
            s.summary, s.summary_at = text, datetime.now().strftime("%Y-%m-%d %H:%M")
            self.store.save(s)
            self.earlier = self.store.earlier_notes(self.session.id)
            await self._llm_state(None)
            log(f"summary written for {s.title} ({len(text)} chars)")
        except Exception as e:
            log(f"summary error: {e}")
            await self._llm_state(e)
            error = self._problem_text(e)
        finally:
            self.summarizing.discard(s.id)
        await self.hub.send({"type": "summary_done", "session": s.id, "summary": s.summary,
                             "summary_at": s.summary_at, "error": error})

    async def api_summarize(self, req: web.Request) -> web.Response:
        try:
            s = self.get_session(req.match_info["id"])
        except KeyError:
            raise web.HTTPNotFound()
        if not s.lines:
            return web.json_response({"ok": False, "error": "This session has no lines yet."}, status=400)
        if s.id not in self.summarizing:
            asyncio.create_task(self.summarize(s))
        return web.json_response({"ok": True})

    # --- questions about a session
    async def ask(self, s: Session, question: str) -> None:
        a = s.add_ask(question)
        self.store.save(s)
        await self.hub.send({"type": "ask_start", "session": s.id, "ask": a.__dict__})

        async def on_delta(text: str) -> None:
            await self.hub.send({"type": "ask_delta", "session": s.id, "id": a.id, "text": text})

        try:
            answers = [f"Q: {x.question}\nA: {x.text.split('---')[0].strip()}" for x in s.answers if x.text]
            previous = [f"Q: {p.question}\nA: {p.text.split('===', 1)[-1].strip()}"
                        for p in s.asks[-4:-1] if p.text and not p.text.startswith("(failed")]
            a.text = await self.asker.ask(
                s.title, s.created[:10], s.context, s.recent(100_000), answers,
                s.summary.split("===", 1)[-1], previous, question, on_delta, brief=s.brief)
            await self._llm_state(None)
            log(f"ask answered for {s.title}: {question}")
        except Exception as e:
            log(f"ask error: {e}")
            await self._llm_state(e)
            a.text = f"(failed: {self._problem_text(e)})"
        # the live session may have gained lines meanwhile; a past one was loaded just for this
        target = self.session if s.id == self.session.id else self.store.load(s.id)
        if target is not s:
            for x in target.asks:
                if x.id == a.id:
                    x.text = a.text
        self.store.save(target)
        await self.hub.send({"type": "ask_done", "session": s.id, "ask": a.__dict__})

    async def api_ask(self, req: web.Request) -> web.Response:
        try:
            s = self.get_session(req.match_info["id"])
        except KeyError:
            raise web.HTTPNotFound()
        question = str((await req.json()).get("question", "")).strip()
        if not question:
            return web.json_response({"ok": False, "error": "Write a question first."}, status=400)
        if not s.lines and not s.brief.strip():
            return web.json_response({"ok": False, "error": "This session has no lines or brief yet."}, status=400)
        asyncio.create_task(self.ask(s, question))
        return web.json_response({"ok": True})

    # --- sessions
    def _switch(self, s: Session) -> None:
        for who in list(self.open):
            self._finalize(who)  # finish lines of the old session first
        self.session = s
        self.earlier = self.store.earlier_notes(s.id)
        log(f"live session: {s.title} ({s.id})")

    async def _broadcast_state(self) -> None:
        await self.hub.send({"type": "state", "active": self.session.id, "settings": self.settings})

    # --- http api
    def routes(self, app: web.Application) -> None:
        r = app.router
        r.add_get("/", lambda req: web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"}))
        r.add_get("/ws", self.ws_handler)
        r.add_get("/api/state", self.api_state)
        r.add_get("/api/sessions", self.api_sessions)
        r.add_post("/api/sessions", self.api_new_session)
        r.add_get("/api/sessions/{id}", self.api_session)
        r.add_patch("/api/sessions/{id}", self.api_update_session)
        r.add_post("/api/sessions/{id}/activate", self.api_activate)
        r.add_post("/api/sessions/{id}/summary", self.api_summarize)
        r.add_post("/api/sessions/{id}/ask", self.api_ask)
        r.add_get("/api/profile", self.api_profile)
        r.add_put("/api/profile", self.api_save_profile)
        r.add_post("/api/settings", self.api_settings)
        r.add_get("/api/brief", self.api_get_brief)
        r.add_post("/api/turn", self.api_turn)
        r.add_post("/api/brief", self.api_brief)

    async def api_state(self, req: web.Request) -> web.Response:
        return web.json_response({"active": self.session.id, "settings": self.settings, "name": self.name,
                                  "llm_problem": self.llm_problem, "turn": self.turn_state(),
                                  "language": self.lang, "provider_label": self.provider_label,
                                  "provider": self.provider})

    async def api_sessions(self, req: web.Request) -> web.Response:
        return web.json_response(self.store.list())

    async def api_session(self, req: web.Request) -> web.Response:
        try:
            return web.json_response(self.get_session(req.match_info["id"]).to_dict())
        except KeyError:
            raise web.HTTPNotFound()

    async def api_new_session(self, req: web.Request) -> web.Response:
        body = await req.json() if req.can_read_body else {}
        s = self.store.create(self.name, (body.get("title") or "").strip() or None)
        self._switch(s)
        await self._broadcast_state()
        return web.json_response(s.to_dict())

    async def api_activate(self, req: web.Request) -> web.Response:
        try:
            s = self.get_session(req.match_info["id"])
        except KeyError:
            raise web.HTTPNotFound()
        self._switch(s)
        await self._broadcast_state()
        return web.json_response(s.to_dict())

    async def api_update_session(self, req: web.Request) -> web.Response:
        try:
            s = self.get_session(req.match_info["id"])
        except KeyError:
            raise web.HTTPNotFound()
        body = await req.json()
        if "title" in body and body["title"].strip():
            s.title = body["title"].strip()[:120]
        if "context" in body:
            s.context = body["context"]
        if "brief" in body:
            s.brief = str(body["brief"])
        self.store.save(s)
        await self.hub.send({"type": "session_meta", "session": s.id, "title": s.title})
        return web.json_response({"ok": True})

    async def api_get_brief(self, req: web.Request) -> web.Response:
        return web.json_response({"session": self.session.id, "title": self.session.title, "brief": self.session.brief})

    async def api_brief(self, req: web.Request) -> web.Response:
        """Add a work brief to the LIVE session. Body: {"text": "...", "mode": "append"|"replace"}.
        Used by the /meeting-brief skill and the glass panel's Brief box."""
        body = await req.json()
        text = str(body.get("text", "")).strip()
        s = self.session
        if body.get("mode") == "replace" or not s.brief.strip():
            s.brief = text
        elif text:
            s.brief = s.brief.rstrip() + "\n\n---\n\n" + text
        self.store.save(s)
        log(f"work brief for {s.title}: {len(s.brief)} chars")
        await self.hub.send({"type": "brief", "session": s.id, "brief": s.brief})
        return web.json_response({"ok": True, "session": s.id, "title": s.title, "chars": len(s.brief)})

    async def api_profile(self, req: web.Request) -> web.Response:
        return web.json_response({"text": self.profile()})

    async def api_save_profile(self, req: web.Request) -> web.Response:
        self.profile_path.write_text((await req.json())["text"], encoding="utf-8")
        return web.json_response({"ok": True})

    async def api_settings(self, req: web.Request) -> web.Response:
        body = await req.json()
        for k in ("translate", "always_answer", "live_preview"):
            if k in body:
                self.settings[k] = bool(body[k])
        self.store.save_settings(self.settings)
        log(f"settings: {self.settings}")
        await self._broadcast_state()
        return web.json_response(self.settings)

    async def ws_handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        await ws.send_json({"type": "status", "text": self.status})
        self.hub.sockets.add(ws)
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                data = msg.json()
                if data.get("type") == "suggest":
                    try:
                        s = self.get_session(data.get("session") or self.session.id)
                    except KeyError:
                        continue
                    typed = (data.get("text") or "").strip()
                    if typed:
                        asyncio.create_task(self.suggest(
                            s, "I typed this myself (answer it in the light of the current discussion): " + typed,
                            label=typed))
                    elif s.lines:
                        them = [l.en for l in s.lines if l.who == "them"]
                        last = them[-1] if them else s.lines[-1].en
                        label = f'Answer · "{last[:110]}{"…" if len(last) > 110 else ""}"'
                        asyncio.create_task(self.suggest(s, DISCUSS_PROMPT, label=label))
                elif data.get("type") == "idea":  # my own suggestion to the discussion, not an answer
                    try:
                        s = self.get_session(data.get("session") or self.session.id)
                    except KeyError:
                        continue
                    rough = (data.get("text") or "").strip()
                    if rough:
                        asyncio.create_task(self.suggest(s, IDEA_ROUGH.format(idea=rough), label=f"💡 {rough}"))
                    else:
                        asyncio.create_task(self.suggest(s, IDEA_PROMPT, label="💡 My idea"))
                elif data.get("type") == "say":  # typed line, for testing without audio
                    await self.add_text(data.get("who", "them"), data["text"], final=True)
        finally:
            self.hub.sockets.discard(ws)
        return ws

    async def set_status(self, text: str) -> None:
        self.status = text
        await self.hub.send({"type": "status", "text": text})

    async def run(self, port: int, open_browser: bool, use_audio: bool, glass: bool = False) -> None:
        self.status = "Starting…"
        app = web.Application()
        self.routes(app)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()
        url = f"http://127.0.0.1:{port}"
        log(f"UI: {url}   live session: {self.session.title}")
        glass_proc = None
        if glass:  # floating see-through window instead of a browser tab
            glass_proc = subprocess.Popen([sys.executable, "-m", "meeting_copilot.glass", f"{url}/?overlay=1"])
        elif open_browser:
            webbrowser.open(url)

        await self.set_status(f"Starting {self.provider_label} and loading speech model…")
        log(f"connecting to {self.provider_label} and loading the speech model (first run downloads it)…")
        t0 = time.monotonic()
        await asyncio.gather(self.translator.pool.start(), self.answerer.session.start(), self.stt.warmup())
        log(f"ready in {time.monotonic()-t0:.1f}s")

        workers = [asyncio.create_task(self.stt_worker()), asyncio.create_task(self.translate_worker()),
                   asyncio.create_task(self.turn_watch())]
        self.start_audio(asyncio.get_running_loop(), start=use_audio)
        await self.set_status("Listening" if use_audio else "Ready (no audio)")
        asyncio.create_task(self.check_llm())
        try:
            if glass_proc:  # the glass window is the app: closing it (✕) stops everything
                while glass_proc.poll() is None:
                    await asyncio.sleep(0.3)
                log("glass window closed: stopping")
            else:
                await asyncio.Event().wait()
        finally:
            for w in workers:
                w.cancel()
            for s in self.segmenters:
                s.stop()
            if glass_proc and glass_proc.poll() is None:
                glass_proc.terminate()
            self.store.save(self.session)
            await self.translator.pool.close()
            await self.answerer.session.close()
            await self.summarizer.session.close()
            await self.asker.session.close()
            await runner.cleanup()


def main() -> None:
    p = argparse.ArgumentParser(description="Live meeting translation and suggested answers")
    p.add_argument("--config", default=str(ROOT / "config.toml"))
    p.add_argument("--profile", default=str(ROOT / "profile.md"))
    p.add_argument("--list-devices", action="store_true", help="show audio inputs and exit")
    p.add_argument("--them-device", help="override audio.them_device")
    p.add_argument("--me-device", help="override audio.me_device")
    p.add_argument("--no-audio", action="store_true", help="UI + LLM only; type lines in the page to test")
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--glass", action="store_true",
                   help="open a floating see-through window (always on top) instead of a browser tab")
    p.add_argument("--port", type=int, help="override ui.port")
    p.add_argument("--data", help="folder for sessions and settings (default: ./data)")
    args = p.parse_args()

    if args.list_devices:
        print("\n".join(list_input_devices()))
        return

    cfg_path = Path(args.config)
    example = ROOT / "config.example.toml"
    if not cfg_path.exists() and example.exists() and cfg_path == ROOT / "config.toml":
        cfg_path.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
        log("created config.toml from config.example.toml: set your name and AI provider there")
    cfg = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    cfg.setdefault("audio", {})
    cfg.setdefault("ui", {})
    if args.them_device is not None:
        cfg["audio"]["them_device"] = args.them_device
    if args.me_device is not None:
        cfg["audio"]["me_device"] = args.me_device

    provider = _provider(str(_llm_section(cfg).get("provider", "claude-code")))
    log(f"AI provider: {_provider_label(provider)} ({provider})")
    if provider == "claude-code" and os.environ.get("ANTHROPIC_API_KEY"):
        log("note: ANTHROPIC_API_KEY is set, so Claude Code bills that API key instead of your subscription")

    copilot = Copilot(cfg, Path(args.profile), Path(args.data) if args.data else None)
    try:
        asyncio.run(copilot.run(args.port or cfg["ui"].get("port", 8765),
                                cfg["ui"].get("open_browser", True) and not args.no_browser,
                                not args.no_audio, glass=args.glass))
    except KeyboardInterrupt:
        print()
        log("stopped")
        sys.exit(0)
