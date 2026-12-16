"""Decision log: one JSON object per sentence in logs/decisions.jsonl."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

DecisionName = Literal["released", "rewritten", "redacted", "disclaimer_appended", "replaced", "fail_safe"]
TIMING_KEYS = ("buffer", "rules", "llm", "rewrite", "recheck", "guard_total", "release_wait")


class ClaimLog(BaseModel):
    text: str
    violations: list[dict] = Field(default_factory=list)


class DecisionRecord(BaseModel):
    ts: str
    call_id: str
    turn: int
    sentence_idx: int
    policy_id: str
    policy_version: str
    caller_text: str
    original: str
    claims: list[ClaimLog] = Field(default_factory=list)
    decision: DecisionName
    governing_clauses: list[str] = Field(default_factory=list)
    final: str
    tiers_used: list[str] = Field(default_factory=list)
    checker_model: str
    timing_ms: dict[str, float]
    mode: str = "text"
    fail_safe_reason: str | None = None


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class DecisionLogger:
    def __init__(self, path: str | Path = "logs/decisions.jsonl", turns_path: str | Path | None = None):
        self.path = Path(path)
        self.turns_path = Path(turns_path) if turns_path else self.path.with_name("turns.jsonl")
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, rec: DecisionRecord) -> None:
        with self.path.open("a") as f:
            f.write(rec.model_dump_json() + "\n")

    def write_turn(self, summary: dict) -> None:
        with self.turns_path.open("a") as f:
            f.write(json.dumps(summary) + "\n")
