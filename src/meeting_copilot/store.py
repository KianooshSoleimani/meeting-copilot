"""Sessions on disk: one JSON file per meeting in data/sessions/.

A session holds the transcript (English + translation), the suggested answers and
the prep notes written for that meeting.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

_ID = re.compile(r"^\d{8}-\d{6}(-\d+)?$")


@dataclass
class Line:
    id: int
    who: str  # "them" | "me"
    en: str
    t: str
    fa: str | None = None
    to_me: bool = False


@dataclass
class Answer:
    id: int
    question: str
    t: str
    text: str = ""


@dataclass
class Ask:
    """A question you asked about a session afterwards, and the AI's reply."""
    id: int
    question: str
    t: str
    text: str = ""


@dataclass
class Session:
    id: str
    title: str
    created: str
    name: str = "me"  # your name, for transcript labels
    context: str = ""  # prep notes for this meeting
    brief: str = ""  # pasted summaries of your recent work (e.g. from the /meeting-brief skill)
    summary: str = ""  # generated notes (your language, then ===, then English)
    summary_at: str = ""
    lines: list[Line] = field(default_factory=list)
    answers: list[Answer] = field(default_factory=list)
    asks: list[Ask] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> Session:
        return cls(
            id=d["id"], title=d["title"], created=d["created"], name=d.get("name", "me"),
            context=d.get("context", ""), brief=d.get("brief", ""), summary=d.get("summary", ""), summary_at=d.get("summary_at", ""),
            lines=[Line(**l) for l in d.get("lines", [])],
            answers=[Answer(**a) for a in d.get("answers", [])],
            asks=[Ask(**a) for a in d.get("asks", [])],
        )

    def to_dict(self) -> dict:
        return asdict(self)

    def meta(self) -> dict:
        return {"id": self.id, "title": self.title, "created": self.created,
                "lines": len(self.lines), "answers": len(self.answers), "asks": len(self.asks), "has_summary": bool(self.summary)}

    def add_line(self, who: str, en: str) -> Line:
        line = Line(len(self.lines) + 1, who, en, datetime.now().strftime("%H:%M:%S"))
        self.lines.append(line)
        return line

    def add_answer(self, question: str) -> Answer:
        a = Answer(len(self.answers) + 1, question, datetime.now().strftime("%H:%M:%S"))
        self.answers.append(a)
        return a

    def add_ask(self, question: str) -> Ask:
        a = Ask(len(self.asks) + 1, question, datetime.now().strftime("%Y-%m-%d %H:%M"))
        self.asks.append(a)
        return a

    def label(self, who: str) -> str:
        return f"{self.name} (me)" if who == "me" else "Them"

    def split_recent(self, n: int, seconds: int = 180, min_lines: int = 6, max_lines: int = 30) -> tuple[list[str], list[str]]:
        """The last n lines, split into (earlier, current discussion).
        The current discussion is what was said in the last `seconds` before the newest line,
        at least `min_lines` and at most `max_lines` lines, so an answer sees the whole topic
        and not just the last sentence."""
        src = self.lines[-n:]
        if not src:
            return [], []

        def secs(t: str) -> int | None:
            try:
                h, m, s = (int(x) for x in t.split(":")[:3])
                return h * 3600 + m * 60 + s
            except ValueError:
                return None

        end = secs(src[-1].t)
        k = 0
        for i in range(len(src) - 1, -1, -1):
            t = secs(src[i].t)
            if end is None or t is None or (end - t) % 86400 > seconds:
                break
            k += 1
        k = max(min(k, max_lines), min(min_lines, len(src)))
        fmt = lambda ls: [f"{self.label(l.who)}: {l.en}" for l in ls]
        return fmt(src[:-k]), fmt(src[-k:])

    def recent(self, n: int, before_id: int | None = None) -> list[str]:
        src = [l for l in self.lines if before_id is None or l.id < before_id]
        return [f"{self.label(l.who)}: {l.en}" for l in src[-n:]]


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.dir = root / "sessions"
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, sid: str) -> Path:
        if not _ID.match(sid):
            raise KeyError(sid)
        return self.dir / f"{sid}.json"

    def _write(self, path: Path, data: dict) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    def create(self, name: str, title: str | None = None) -> Session:
        now = datetime.now()
        sid, n = now.strftime("%Y%m%d-%H%M%S"), 1
        while self._path(sid).exists():
            n += 1
            sid = f"{now:%Y%m%d-%H%M%S}-{n}"
        s = Session(sid, title or f"Meeting {now:%b %d, %H:%M}", now.isoformat(timespec="seconds"), name=name)
        self.save(s)
        return s

    def save(self, s: Session) -> None:
        self._write(self._path(s.id), s.to_dict())

    def load(self, sid: str) -> Session:
        path = self._path(sid)
        if not path.exists():
            raise KeyError(sid)
        return Session.from_dict(json.loads(path.read_text(encoding="utf-8")))

    def list(self) -> list[dict]:
        out = []
        for p in self.dir.glob("*.json"):
            try:
                out.append(Session.from_dict(json.loads(p.read_text(encoding="utf-8"))).meta())
            except (ValueError, KeyError, TypeError):
                continue
        return sorted(out, key=lambda s: s["id"], reverse=True)

    def latest_unused(self) -> Session | None:
        """The newest session if nothing was recorded in it yet (e.g. you only wrote prep notes)."""
        sessions = self.list()
        if sessions and sessions[0]["lines"] == 0 and sessions[0]["answers"] == 0:
            return self.load(sessions[0]["id"])
        return None

    def earlier_notes(self, exclude_id: str, count: int = 3, max_chars: int = 1800) -> str:
        """English notes of the most recent summarized sessions, newest first."""
        out = []
        for meta in self.list():
            if meta["id"] == exclude_id or not meta.get("has_summary"):
                continue
            s = self.load(meta["id"])
            english = s.summary.split("===", 1)[-1].strip()
            out.append(f"[{s.title}, {s.created[:10]}]\n{english[:max_chars]}")
            if len(out) >= count:
                break
        return "\n\n".join(out)

    def load_settings(self, defaults: dict) -> dict:
        path = self.root / "settings.json"
        saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return {**defaults, **{k: v for k, v in saved.items() if k in defaults}}

    def save_settings(self, settings: dict) -> None:
        self._write(self.root / "settings.json", settings)
