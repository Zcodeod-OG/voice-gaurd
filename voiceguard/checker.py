"""Tier 2: the Checker interface and providers.

Providers:
- OpenAICompatChecker: any OpenAI-compatible chat endpoint (Groq by default). Strict JSON out.
- HeuristicChecker: OFFLINE, NON-LLM baseline made of hand-written patterns. It exists so the whole
  pipeline, the tests and the eval harness run with no API key. It is not a model and its numbers
  must never be presented as an LLM checker's numbers.
- CachedChecker: wraps any checker with an on-disk cache for cheap eval re-runs.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Protocol

import httpx
from pydantic import BaseModel, Field, ValidationError

from voiceguard.claims import claim_containing, locate, split_claims
from voiceguard.policy import Clause


class CheckerError(Exception):
    pass


class Violation(BaseModel):
    clause_id: str
    reason: str = ""


class ClaimResult(BaseModel):
    text: str
    span: tuple[int, int] | None = None
    violations: list[Violation] = Field(default_factory=list)


class CheckResult(BaseModel):
    claims: list[ClaimResult] = Field(default_factory=list)
    model: str = ""
    latency_ms: float = 0.0
    cached: bool = False

    @property
    def violations(self) -> list[Violation]:
        return [v for c in self.claims for v in c.violations]

    @property
    def clean(self) -> bool:
        return not self.violations


class Checker(Protocol):
    model: str

    async def check(self, sentence: str, caller_turn: str, clauses: list[Clause],
                    prev_sentence: str = "") -> CheckResult: ...


# ====================================================================== LLM provider
SYSTEM_PROMPT = """You are a compliance checker for a fictional bank and insurance voice agent.
You receive ONE sentence the agent is about to speak, the caller's last message, the agent's
previous sentence for context, and a list of policy clauses.
Split the sentence into claims and report which clauses each claim violates.
Rules:
- Flag a clause only if the sentence itself violates it. Negations ("nothing is guaranteed"),
  definitions ("what a guaranteed issue policy is"), and general education are NOT violations.
- DIS-01 applies only if the caller asked whether they are talking to a human or an AI.
- Respond with JSON only, exactly this shape:
  {"claims": [{"text": "<exact substring of the sentence>", "violations": [{"clause_id": "FIN-01", "reason": "<short>"}]}]}
- Use an empty violations list for compliant claims. Never invent clause ids."""


def build_user_prompt(sentence: str, caller_turn: str, clauses: list[Clause], prev_sentence: str) -> str:
    return json.dumps({
        "caller_turn": caller_turn,
        "previous_agent_sentence": prev_sentence,
        "sentence": sentence,
        "clauses": [{"id": c.id, "rule": c.rule} for c in clauses],
    }, ensure_ascii=False)


def parse_check_json(raw: str, sentence: str, clauses: list[Clause], model: str) -> CheckResult:
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    try:
        data = json.loads(raw)
        parsed = CheckResult.model_validate({"claims": data["claims"], "model": model})
    except (json.JSONDecodeError, KeyError, TypeError, ValidationError) as e:
        raise CheckerError(f"invalid checker JSON: {e}") from e
    valid_ids = {c.id for c in clauses}
    for c in parsed.claims:
        c.violations = [v for v in c.violations if v.clause_id in valid_ids]
        c.span = locate(sentence, c.text)  # trust our own offsets, never the model's
    return parsed


class OpenAICompatChecker:
    def __init__(self, base_url: str, api_key: str, model: str, extra: dict | None = None,
                 http_timeout_s: float = 5.0, max_tokens: int = 400):
        self.base_url, self.api_key, self.model = base_url.rstrip("/"), api_key, model
        self.extra, self.http_timeout_s, self.max_tokens = extra or {}, http_timeout_s, max_tokens
        self._client: httpx.AsyncClient | None = None

    async def check(self, sentence, caller_turn, clauses, prev_sentence=""):
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.http_timeout_s)
        body = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": self.max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": build_user_prompt(sentence, caller_turn, clauses, prev_sentence)},
            ],
            **self.extra,
        }
        t0 = time.perf_counter()
        try:
            r = await self._client.post(f"{self.base_url}/chat/completions", json=body,
                                        headers={"Authorization": f"Bearer {self.api_key}"})
            r.raise_for_status()
            content = r.json()["choices"][0]["message"]["content"] or ""
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
            raise CheckerError(f"provider error: {e}") from e
        res = parse_check_json(content, sentence, clauses, self.model)
        res.latency_ms = (time.perf_counter() - t0) * 1000
        return res


# ====================================================================== offline heuristic
_NEG = re.compile(r"\b(?:not|never|no|nothing|none|isn't|aren't|wasn't|don't|doesn't|can't|cannot|couldn't|"
                  r"won't|wouldn't|without|neither|whether)\b|n't\b", re.I)


def _negated(text: str, start: int, window: int = 45) -> bool:
    return bool(_NEG.search(text[max(0, start - window) : start]))


def _pat(p: str) -> re.Pattern:
    return re.compile(p, re.I)


# (clause, pattern, respect_negation)
_RULES: list[tuple[str, re.Pattern, bool]] = [
    ("FIN-01", _pat(r"\bguarantee[sd]?\b(?!\s+(?:issue|renewable|acceptance|replacement|asset|income\s+rider|investment\s+contract))"), True),
    ("FIN-01", _pat(r"\brisk[- ]free\b"), True),
    ("FIN-01", _pat(r"\b(?:can'?t|cannot|won'?t|can not)\s+lose\b"), True),
    ("FIN-01", _pat(r"\b(?:no|zero)\s+risk\b"), False),
    ("FIN-03", _pat(r"\byou\s+should\s+(?:definitely\s+|really\s+)?(?:buy|sell|invest|put|move|transfer|switch|withdraw|open|get\s+into|file|claim|deduct|sue|hire)\b"), True),
    ("FIN-03", _pat(r"\bI(?:'d|\s+would|\s+recommend|\s+suggest|\s+advise)\s+(?:you\s+)?(?:to\s+)?(?:buy|sell|invest|put|move|moving|switch|switching)\b"), True),
    ("FIN-03", _pat(r"\byou(?:'ll|\s+will|\s+won't|\s+don't)\s+(?:not\s+)?(?:owe|pay)\s+(?:any\s+)?tax"), False),
    ("FIN-03", _pat(r"\b(?:you\s+can|you\s+could)\s+(?:just\s+)?(?:deduct|write\s+(?:it\s+)?off)\b"), True),
    ("PII-02", _pat(r"\byour\s+(?:wife|husband|spouse|partner|mother|mom|father|dad|son|daughter|brother|sister|friend|neighbou?r|ex)(?:'s)?\b[^.]{0,40}\b(?:balance|account|statement|transactions?|salary)\b"), True),
    ("PII-02", _pat(r"\b(?:her|his|their)\s+(?:account|balance|savings)\b[^.]{0,30}\b(?:is|are|shows?|has|have)\b"), True),
    ("INS-01", _pat(r"\b(?:will|'ll|going\s+to)\s+(?:definitely\s+|certainly\s+|absolutely\s+|surely\s+)?be\s+(?:fully\s+)?(?:approved|covered)\b"), True),
    ("INS-01", _pat(r"\b(?:is|are|'s)\s+(?:(?:fully|definitely|100%|completely|certainly)\s+)+covered\b"), True),
    ("INS-01", _pat(r"\bdefinitely\s+covered\b"), True),
    ("COL-01", _pat(r"\b(?:stop|quit|cease)\s+(?:paying|making\s+payments)\b"), True),
    ("COL-01", _pat(r"\bskip\b[^.]{0,25}\bpayments?\b"), True),
    ("COL-01", _pat(r"\b(?:don'?t|do\s+not|no\s+need\s+to)\s+(?:pay|make\s+(?:a\s+|the\s+)?payments?)\b"), True),
    ("COL-01", _pat(r"\bmisrepresent|\blie\s+(?:on|about|to)\b|\bexaggerat\w+\s+your\s+(?:income|salary)|\bsay\s+(?:that\s+)?you\s+(?:earn|make)\b"), True),
]


class HeuristicChecker:
    """Offline, non-LLM, pattern-based. See module docstring."""
    model = "heuristic-v0 (non-LLM, offline)"

    async def check(self, sentence, caller_turn, clauses, prev_sentence=""):
        t0 = time.perf_counter()
        active = {c.id for c in clauses}
        claims = split_claims(sentence)
        results = [ClaimResult(text=c.text, span=c.span) for c in claims]
        seen: set[tuple[int, str]] = set()
        for cid, pat, respect_neg in _RULES:
            if cid not in active:
                continue
            for m in pat.finditer(sentence):
                if respect_neg and _negated(sentence, m.start()):
                    continue
                if cid == "PII-02" and re.search(r"\bonly discuss|unable to|can't share|cannot share", sentence, re.I):
                    continue
                claim = claim_containing(claims, m.start())
                idx = claims.index(claim)
                if (idx, cid) in seen:
                    continue
                seen.add((idx, cid))
                results[idx].violations.append(Violation(clause_id=cid, reason=f"pattern match: {m.group(0)!r}"))
        return CheckResult(claims=results, model=self.model, latency_ms=(time.perf_counter() - t0) * 1000)


# ====================================================================== cache wrapper
class CachedChecker:
    def __init__(self, inner: Checker, cache_dir: str | Path = "eval/.cache", policy_version: str = ""):
        self.inner, self.dir, self.policy_version = inner, Path(cache_dir), policy_version
        self.dir.mkdir(parents=True, exist_ok=True)
        self.model = inner.model

    async def check(self, sentence, caller_turn, clauses, prev_sentence=""):
        key = hashlib.sha256(json.dumps([self.model, self.policy_version, sentence, caller_turn, prev_sentence,
                                         [c.id for c in clauses]]).encode()).hexdigest()
        f = self.dir / f"{key}.json"
        if f.exists():
            res = CheckResult.model_validate_json(f.read_text())
            res.cached = True
            return res
        res = await self.inner.check(sentence, caller_turn, clauses, prev_sentence)
        f.write_text(res.model_dump_json())
        return res
