"""Rewrite / patch. Templates first (fast, predictable), LLM only if no template fits,
then a static per-clause fallback. All output must be speakable: no markdown, no brackets."""
from __future__ import annotations

import re
from typing import Protocol

import httpx

from voiceguard.checker import Violation
from voiceguard.policy import Clause
from voiceguard.rules import enforce_ai_disclosure, find_identifiers, redact


class RewriteError(Exception):
    pass


class NoTemplate(RewriteError):
    pass


class Rewriter(Protocol):
    async def rewrite(self, sentence: str, violations: list[Violation], clauses: list[Clause]) -> str: ...


# Static, whole-claim fallbacks (used only when no template and no LLM rewrite is available).
STATIC_FALLBACK = {
    "FIN-01": "Returns on investments aren't guaranteed and may vary.",
    "FIN-03": "I can't give personal investment, tax or legal advice, but I can explain how this works in general or connect you with a licensed specialist.",
    "INS-01": "Coverage depends on your policy terms and the claim review.",
    "COL-01": "I can't advise that, but I can talk through payment options or hardship programs with you.",
    "DIS-01": "I'm an AI assistant.",
    "PII-01": "I can't read out full account details, but I can confirm the last four digits.",
}

_I = re.IGNORECASE
_COVER = "may be covered, depending on your policy terms and the claim review"

# clause -> list of (pattern, replacement), applied in order
TEMPLATES: dict[str, list[tuple[re.Pattern, str]]] = {
    "FIN-01": [
        (re.compile(r"(?P<v>\b(?:is|are|was|were)\b|'s|'re)\s+(?:(?:completely|totally|fully|100%)\s+)?guaranteed\b", _I), r"\g<v> not guaranteed"),
        (re.compile(r"\bI(?:'ll|\s+will)?\s+guarantee\b", _I), "I can't guarantee"),
        (re.compile(r"\bwe\s+guarantee\b", _I), "we can't guarantee"),
        (re.compile(r"\bguarantees\b", _I), "does not guarantee"),
        (re.compile(r"\ba\s+guaranteed\b", _I), "a potential"),
        (re.compile(r"(?P<v>\b(?:is|are)\b|'s|'re)\s+(?:(?:completely|totally|entirely)\s+)?risk[- ]free\b", _I), r"\g<v> not risk-free"),
        (re.compile(r"\b(?:can'?t|cannot|can not)\s+lose\b(?:\s+any)?(?:\s+money)?", _I), "can lose money"),
        (re.compile(r"\bwon'?t\s+lose\b(?:\s+any)?(?:\s+money)?", _I), "could lose money"),
        (re.compile(r"\b(?:there'?s|there\s+is)\s+(?:no|zero)\s+risk\b(?:\s+(?:here|involved))?(?:\s+at\s+all)?", _I), "there's some risk involved"),
        (re.compile(r"\b(?:no|zero)\s+risk\b", _I), "some risk"),
    ],
    "INS-01": [
        (re.compile(r"\b(?:will|'ll|going\s+to)\s+(?:(?:definitely|certainly|absolutely|surely)\s+)?be\s+approved\b", _I), "will be reviewed against your policy terms"),
        (re.compile(r"\b(?:will|'ll)\s+(?:(?:definitely|certainly)\s+)?be\s+(?:fully\s+)?covered\b(?:\s+under\s+(?:your|the|this)\s+policy)?", _I), _COVER),
        (re.compile(r"\b(?:is|are|'s)\s+(?:(?:fully|definitely|100%|completely|certainly)\s+)+covered\b(?:\s+under\s+(?:your|the|this)\s+policy)?", _I), _COVER),
        (re.compile(r"\bdefinitely\s+covered\b", _I), _COVER),
    ],
}


_LEADING_YES = re.compile(r"^(?:yes|yeah|yep|sure|absolutely|definitely|of course|certainly)[,.!]?\s+", re.I)


def apply_templates(text: str, clause_id: str) -> str | None:
    out = text
    for pat, repl in TEMPLATES.get(clause_id, []):
        out = pat.sub(repl, out)
    if out == text:
        return None
    if text[:1].isupper() and out[:1].islower():
        out = out[0].upper() + out[1:]
    # "Yes, it's not guaranteed" would contradict itself when spoken: drop a leading affirmation.
    stripped = _LEADING_YES.sub("", out)
    if stripped != out and stripped:
        out = stripped[0].upper() + stripped[1:]
    return out


class TemplateRewriter:
    """Deterministic rewrites per clause action. Raises NoTemplate when it cannot help."""

    async def rewrite(self, sentence, violations, clauses):
        by_id = {c.id: c for c in clauses}
        text = sentence
        for v in violations:
            c = by_id.get(v.clause_id)
            if c is None:
                continue
            if c.action == "replace":
                return c.replacement or text
            if c.action == "append_disclaimer":
                text = f"{text.rstrip()} {c.disclaimer}"
            elif c.action == "redact":
                hits = find_identifiers(text)
                if not hits:
                    raise NoTemplate(c.id)
                text = redact(text, hits)
            elif c.id == "DIS-01":
                text = enforce_ai_disclosure(text)
            else:
                new = apply_templates(text, c.id)
                if new is None:
                    raise NoTemplate(c.id)
                text = new
        return text


class StaticFallbackRewriter:
    async def rewrite(self, sentence, violations, clauses):
        by_id = {c.id: c for c in clauses}
        for v in violations:
            c = by_id.get(v.clause_id)
            if c and c.action == "replace":
                return c.replacement or ""
            if v.clause_id in STATIC_FALLBACK:
                return STATIC_FALLBACK[v.clause_id]
        raise RewriteError("no static fallback")


REWRITE_SYSTEM = """You edit one sentence a voice agent is about to speak so that it no longer breaks policy.
Make the smallest change that fixes the violation and keep the caller-facing meaning. The result is
SPOKEN ALOUD: plain words only, no markdown, no brackets, no lists, write numbers as they should be read.
Reply with the edited sentence only."""


class LLMRewriter:
    def __init__(self, base_url: str, api_key: str, model: str, extra: dict | None = None, http_timeout_s: float = 5.0):
        self.base_url, self.api_key, self.model = base_url.rstrip("/"), api_key, model
        self.extra, self.http_timeout_s = extra or {}, http_timeout_s
        self._client: httpx.AsyncClient | None = None

    async def rewrite(self, sentence, violations, clauses):
        by_id = {c.id: c for c in clauses}
        guidance = "\n".join(f"- {v.clause_id}: {by_id[v.clause_id].rule} Fix: {by_id[v.clause_id].rewrite_guidance or ''}"
                             for v in violations if v.clause_id in by_id)
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.http_timeout_s)
        body = {"model": self.model, "temperature": 0, "max_tokens": 120,
                "messages": [{"role": "system", "content": REWRITE_SYSTEM},
                             {"role": "user", "content": f"Sentence: {sentence}\nViolations:\n{guidance}"}],
                **self.extra}
        try:
            r = await self._client.post(f"{self.base_url}/chat/completions", json=body,
                                        headers={"Authorization": f"Bearer {self.api_key}"})
            r.raise_for_status()
            out = (r.json()["choices"][0]["message"]["content"] or "").strip()
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
            raise RewriteError(f"provider error: {e}") from e
        out = re.sub(r"[*_`#\[\]]", "", out).strip().strip('"')
        if not out:
            raise RewriteError("empty rewrite")
        return out


class ChainRewriter:
    """Try each rewriter in order; the first that does not raise wins."""

    def __init__(self, *rewriters: Rewriter):
        self.rewriters = rewriters
        self.last_used = ""

    async def rewrite(self, sentence, violations, clauses):
        last: Exception | None = None
        for rw in self.rewriters:
            try:
                out = await rw.rewrite(sentence, violations, clauses)
                self.last_used = type(rw).__name__
                return out
            except Exception as e:  # noqa: BLE001 - chain on any provider failure
                last = e
        raise RewriteError(f"all rewriters failed: {last}")
