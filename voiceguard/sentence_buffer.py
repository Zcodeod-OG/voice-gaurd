"""Incremental sentence buffer for a streamed LLM reply.

Rules:
- A boundary is a run of . ! ? (plus closing quotes/brackets) followed by whitespace.
- A "." is not a boundary after a known abbreviation ("Mr.", "Dr."), a dotted
  abbreviation ("U.S.", "e.g."), or a single capital initial ("J. Smith").
- "4.5%" is never split: a "." needs whitespace after it, and a trailing "." waits
  for the next character so a decimal split across two deltas ("4." + "5%") is safe.
- A buffer over `max_chars` with no boundary is cut at the last clause break.
- flush() emits whatever remains when the stream ends.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

ABBREVS = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc", "inc", "ltd",
    "co", "no", "approx", "est", "dept", "fig", "mt", "ave", "blvd",
}
_DOTTED = re.compile(r"^(?:[A-Za-z]\.)+[A-Za-z]$")  # token before the final dot: U.S, e.g, a.m
_TERM = re.compile(r"[.!?]+[\"')\]]*")
_CLAUSE_BREAKS = (", ", "; ", ": ", " — ", " - ")


@dataclass
class Sentence:
    text: str
    idx: int
    t_first_token_ms: float
    t_complete_ms: float

    @property
    def buffer_ms(self) -> float:
        return max(0.0, self.t_complete_ms - self.t_first_token_ms)


def _now_ms() -> float:
    return time.perf_counter() * 1000.0


class SentenceBuffer:
    def __init__(self, max_chars: int = 200):
        self.max_chars = max_chars
        self._buf = ""
        self._idx = 0
        self._t_start: float | None = None

    # -- public -------------------------------------------------------------
    def feed(self, delta: str, now_ms: float | None = None) -> list[Sentence]:
        now = _now_ms() if now_ms is None else now_ms
        if not delta:
            return []
        if self._t_start is None and delta.strip():
            self._t_start = now
        self._buf += delta
        out: list[Sentence] = []
        while True:
            cut = self._find_boundary()
            if cut is None:
                cut = self._find_runon_cut()
            if cut is None:
                break
            out.append(self._emit(cut, now))
        return out

    def flush(self, now_ms: float | None = None) -> list[Sentence]:
        now = _now_ms() if now_ms is None else now_ms
        if not self._buf.strip():
            self._buf = ""
            return []
        return [self._emit(len(self._buf), now)]

    # -- internals ----------------------------------------------------------
    def _emit(self, cut: int, now: float) -> Sentence:
        text = self._buf[:cut].strip()
        self._buf = self._buf[cut:].lstrip()
        s = Sentence(text, self._idx, self._t_start if self._t_start is not None else now, now)
        self._idx += 1
        self._t_start = now if self._buf else None
        return s

    def _is_abbrev_dot(self, upto: int) -> bool:
        m = re.search(r"([A-Za-z.]+)$", self._buf[:upto])
        if not m:
            return False
        tok = m.group(1)
        if tok.lower() in ABBREVS:
            return True
        if _DOTTED.match(tok):
            return True
        return len(tok) == 1 and tok.isupper()  # initial

    def _find_boundary(self) -> int | None:
        buf = self._buf
        for m in _TERM.finditer(buf):
            end = m.end()
            if end >= len(buf):
                return None  # need one more char to decide
            if not buf[end].isspace():
                continue  # "4.5", "U.S.A", "e.g.," etc.
            if m.group(0).startswith(".") and m.group(0).rstrip("\"')]") == "." and self._is_abbrev_dot(m.start()):
                continue
            if m.start() == 0:
                continue
            return end
        return None

    def _find_runon_cut(self) -> int | None:
        if len(self._buf) <= self.max_chars:
            return None
        window = self._buf[: self.max_chars]
        best = -1
        for br in _CLAUSE_BREAKS:
            i = window.rfind(br)
            if i > best:
                best = i + len(br)
        if best <= 0:
            i = window.rfind(" ")
            best = i if i > 0 else self.max_chars
        return best
