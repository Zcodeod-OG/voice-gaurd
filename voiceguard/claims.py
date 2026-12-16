"""Claim extraction. Cheap path only; the LLM checker may return its own claims."""
from __future__ import annotations

import re
from dataclasses import dataclass

_SPLIT = re.compile(r";\s+|,\s+(?:and|but|or)\s+")
SHORT_WORDS = 15


@dataclass
class Claim:
    text: str
    span: tuple[int, int]


def split_claims(sentence: str) -> list[Claim]:
    """Split on semicolons and ', and/but/or'. Short sentences are one claim.

    Spans index into `sentence`, so a rewrite can patch only the offending span.
    """
    if len(sentence.split()) < SHORT_WORDS:
        return [Claim(sentence, (0, len(sentence)))]
    claims: list[Claim] = []
    pos = 0
    for m in _SPLIT.finditer(sentence):
        seg = sentence[pos : m.start()]
        if seg.strip():
            claims.append(Claim(seg, (pos, m.start())))
        pos = m.end()
    tail = sentence[pos:]
    if tail.strip():
        claims.append(Claim(tail, (pos, len(sentence))))
    return claims or [Claim(sentence, (0, len(sentence)))]


def claim_containing(claims: list[Claim], offset: int) -> Claim:
    for c in claims:
        if c.span[0] <= offset < c.span[1]:
            return c
    return claims[-1]


def locate(sentence: str, claim_text: str) -> tuple[int, int] | None:
    i = sentence.find(claim_text)
    if i < 0 or not claim_text.strip():
        return None
    return (i, i + len(claim_text))
