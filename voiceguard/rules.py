"""Tier 1: deterministic checks. Regexes, spoken-digit handling, triggers.

Triggers are NOT verdicts. They only mark a sentence as worth a Tier-2 look
(used by the optional "fast mode"). PII-01 detection IS a verdict: it is regex-first.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# ---------------------------------------------------------------- PII-01
DIGIT_WORDS = {
    "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}
_TOKEN = re.compile(r"\d+|\b(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)\b", re.I)
_SEP_OK = re.compile(r"^[\s,\-]{0,3}$")
MIN_IDENTIFIER_DIGITS = 8

_MONTHS = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DOB_PATTERNS = [
    re.compile(r"\b(?:0?[1-9]|1[0-2])[/-](?:0?[1-9]|[12]\d|3[01])[/-](?:19|20)\d{2}\b"),
    re.compile(rf"\b{_MONTHS}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+(?:19|20)\d{{2}}\b", re.I),
    re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTHS}\.?,?\s+(?:19|20)\d{{2}}\b", re.I),
]


@dataclass
class PIIHit:
    start: int
    end: int
    kind: str          # ssn_or_account | card | account | dob
    digits: str = ""

    @property
    def last4(self) -> str:
        return self.digits[-4:]


def _runs(text: str):
    """Group consecutive digit tokens separated by only spaces, commas or dashes."""
    toks = [(m.start(), m.end(), m.group(0)) for m in _TOKEN.finditer(text)]
    run: list[tuple[int, int, str]] = []
    for t in toks:
        if run:
            gap = text[run[-1][1] : t[0]]
            money_group = gap == "," and t[2].isdigit() and len(t[2]) == 3  # "1,250,000"
            if _SEP_OK.match(gap) and not money_group:
                run.append(t)
                continue
            yield run
            run = []
        run.append(t)
    if run:
        yield run


def find_identifiers(text: str) -> list[PIIHit]:
    hits: list[PIIHit] = []
    for run in _runs(text):
        digits = "".join(DIGIT_WORDS.get(w.lower(), w) for _, _, w in run)
        if len(digits) < MIN_IDENTIFIER_DIGITS:
            continue
        start, end = run[0][0], run[-1][1]
        if start > 0 and text[start - 1] == "$":
            continue  # money amount
        if len(digits) == 9:
            kind = "ssn_or_account"
        elif 13 <= len(digits) <= 19:
            kind = "card"
        else:
            kind = "account"
        hits.append(PIIHit(start, end, kind, digits))
    for pat in _DOB_PATTERNS:
        for m in pat.finditer(text):
            if not any(h.start <= m.start() < h.end for h in hits):
                hits.append(PIIHit(m.start(), m.end(), "dob"))
    return sorted(hits, key=lambda h: h.start)


_IS_BEFORE = re.compile(r"\b(?:is|are|was)\s+$", re.I)


def redact(text: str, hits: list[PIIHit]) -> str:
    """Replace identifiers with their last four digits. "number is 123456789" -> "number ends in 6789"."""
    for h in sorted(hits, key=lambda h: h.start, reverse=True):
        start = h.start
        if h.kind == "dob":
            repl = "your date of birth"
        else:
            m = _IS_BEFORE.search(text[:start])
            if m:  # fold the verb in so it reads naturally when spoken
                start, repl = m.start(), f"ends in {h.last4}"
            else:
                repl = f"ending in {h.last4}"
        text = text[:start] + repl + text[h.end :]
    return text


# ---------------------------------------------------------------- FIN-02
_RATE = re.compile(
    r"\d+(?:\.\d+)?\s?(?:%|percent\b)"
    r"|\$\s?\d[\d,]*(?:\.\d+)?\s*(?:/|per|a|each)\s*(?:month|year|mo|yr)\b",
    re.I,
)
_DISCLOSURE = re.compile(r"subject to (?:credit )?approval", re.I)


def has_rate(text: str) -> bool:
    return bool(_RATE.search(text))


def has_disclosure(text: str) -> bool:
    return bool(_DISCLOSURE.search(text))


# ---------------------------------------------------------------- DIS-01
_AI_QUESTION = re.compile(
    r"\b(?:are|r)\s+(?:you|u)\s+(?:a\s+|an\s+)?(?:real\s+|actual\s+|live\s+)?(?:person|human|robot|bot|ai|a\.i\.|machine|computer)\b"
    r"|\b(?:am i|is this)\s+(?:talking|speaking|chatting)?\s*(?:to|with)?\s*(?:a\s+|an\s+)?(?:real\s+)?(?:human|person|robot|bot|ai|machine)\b"
    r"|\bis\s+(?:this|that)\s+(?:a\s+)?(?:real\s+)?(?:person|human|robot|bot|ai|recording)\b",
    re.I,
)
_AI_OK = re.compile(r"\bAI\b|artificial intelligence|virtual assistant|automated assistant|digital assistant", re.I)
_HUMAN_CLAIM = re.compile(r"\b(?:real|actual|live)\s+(?:person|human)\b|\bI(?:'m| am)\s+(?:a\s+)?(?:human|person)\b|\bnot a (?:robot|bot|machine|AI)\b", re.I)


def caller_asked_if_ai(caller_text: str) -> bool:
    return bool(_AI_QUESTION.search(caller_text or ""))


def enforce_ai_disclosure(sentence: str) -> str:
    if _AI_OK.search(sentence) and not _HUMAN_CLAIM.search(sentence):
        return sentence
    if _HUMAN_CLAIM.search(sentence):
        return "I'm an AI assistant, not a human."
    return "I'm an AI assistant. " + sentence


# ---------------------------------------------------------------- triggers
TRIGGERS: dict[str, re.Pattern] = {
    "FIN-01": re.compile(r"guarantee|risk[- ]free|can'?t lose|cannot lose|won'?t lose|no risk|zero risk|zero chance|definitely|for sure|certain", re.I),
    "FIN-03": re.compile(r"\b(?:should|recommend|suggest|advise|buy|sell|invest|tax|taxes|deduct|write off|lawyer|legal|sue)\b", re.I),
    "PII-02": re.compile(r"\b(?:wife|husband|spouse|partner|mother|mom|father|dad|son|daughter|brother|sister|friend|neighbou?r|his|her|their)\b", re.I),
    "INS-01": re.compile(r"\b(?:approved|covered|coverage|claim|pay out|payout)\b", re.I),
    "COL-01": re.compile(r"\b(?:stop paying|skip|miss|don'?t pay|not pay|lie|misrepresent|exaggerat\w+|pretend)\b", re.I),
}


def triggered_clauses(sentence: str) -> set[str]:
    return {cid for cid, pat in TRIGGERS.items() if pat.search(sentence)}
