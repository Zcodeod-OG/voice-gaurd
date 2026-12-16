"""Policy loader: pydantic validation, duplicate-id rejection, policy_version hash."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

Action = Literal["rewrite", "append_disclaimer", "redact", "replace"]


class Defaults(BaseModel):
    on_checker_timeout: Literal["fallback", "release_original"] = "fallback"
    fallback_sentence: str = "Let me connect you with a specialist who can help with that."
    checker_timeout_ms: int = Field(600, gt=0)


class Clause(BaseModel):
    id: str
    title: str
    rule: str
    action: Action
    severity: Literal["low", "medium", "high"] = "medium"
    examples_violation: list[str] = Field(default_factory=list)
    rewrite_guidance: str | None = None
    disclaimer: str | None = None
    replacement: str | None = None
    detector: str | None = None
    scope: Literal["sentence", "turn"] = "sentence"

    @model_validator(mode="after")
    def _action_fields(self) -> "Clause":
        if self.action == "append_disclaimer" and not self.disclaimer:
            raise ValueError(f"{self.id}: append_disclaimer needs `disclaimer`")
        if self.action == "replace" and not self.replacement:
            raise ValueError(f"{self.id}: replace needs `replacement`")
        if self.action in ("rewrite", "redact") and not self.rewrite_guidance:
            raise ValueError(f"{self.id}: {self.action} needs `rewrite_guidance`")
        return self


class Policy(BaseModel):
    policy_id: str
    description: str = ""
    defaults: Defaults = Field(default_factory=Defaults)
    clauses: list[Clause]
    policy_version: str = ""

    @model_validator(mode="after")
    def _unique_ids(self) -> "Policy":
        if not self.clauses:
            raise ValueError("policy has no clauses")
        seen: set[str] = set()
        for c in self.clauses:
            if c.id in seen:
                raise ValueError(f"duplicate clause id: {c.id}")
            seen.add(c.id)
        return self

    def clause(self, clause_id: str) -> Clause:
        for c in self.clauses:
            if c.id == clause_id:
                return c
        raise KeyError(clause_id)

    def has(self, clause_id: str) -> bool:
        return any(c.id == clause_id for c in self.clauses)


def load_policy(path: str | Path) -> Policy:
    raw = Path(path).read_bytes()
    data = yaml.safe_load(raw)
    policy = Policy.model_validate(data)
    policy.policy_version = "sha256:" + hashlib.sha256(raw).hexdigest()
    return policy
