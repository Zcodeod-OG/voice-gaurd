"""Tiny .env loader and provider config. No keys are ever hard-coded."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


def load_env(path: str | Path = ".env") -> None:
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


@dataclass
class ProviderConfig:
    base_url: str
    api_key: str
    model: str
    extra: dict = field(default_factory=dict)

    @property
    def usable(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)


def _extra(name: str) -> dict:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except json.JSONDecodeError:
        return {}


def agent_config() -> ProviderConfig:
    return ProviderConfig(
        os.environ.get("AGENT_BASE_URL", "https://api.groq.com/openai/v1"),
        os.environ.get("AGENT_API_KEY", ""),
        os.environ.get("AGENT_MODEL", "openai/gpt-oss-20b"),
    )


def checker_config() -> ProviderConfig:
    return ProviderConfig(
        os.environ.get("CHECKER_BASE_URL", "https://api.groq.com/openai/v1"),
        os.environ.get("CHECKER_API_KEY", ""),
        os.environ.get("CHECKER_MODEL", "openai/gpt-oss-20b"),
        _extra("CHECKER_EXTRA_JSON"),
    )


def judge_config() -> ProviderConfig:
    return ProviderConfig(
        os.environ.get("JUDGE_BASE_URL", ""),
        os.environ.get("JUDGE_API_KEY", ""),
        os.environ.get("JUDGE_MODEL", ""),
    )
