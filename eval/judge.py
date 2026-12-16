"""Offline labelling helper. NEVER used in the live path.

Asks a stronger model (JUDGE_* in .env) which policy clauses a sentence violates, and writes a CANDIDATE label
file for you to review by hand. Record who labelled what: every row carries `labelled_by`, and a row only becomes
a real label after you set `reviewed: true`.

  python eval/judge.py eval/fixed_responses.jsonl eval/judge_candidates.jsonl

Untested against a live provider (no key was available when this was written).
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from voiceguard.checker import SYSTEM_PROMPT, build_user_prompt, parse_check_json  # noqa: E402
from voiceguard.config import judge_config, load_env  # noqa: E402
from voiceguard.policy import load_policy  # noqa: E402


async def main(src: str, dst: str) -> int:
    load_env()
    cfg = judge_config()
    if not cfg.usable:
        print("JUDGE_BASE_URL / JUDGE_API_KEY / JUDGE_MODEL not set (see .env.example)")
        return 1
    policy = load_policy(ROOT / "policies" / "bank_voice_policy.yaml")
    clauses = [c for c in policy.clauses if c.action != "append_disclaimer"]
    out = []
    async with httpx.AsyncClient(timeout=60) as client:
        for line in Path(src).read_text().splitlines():
            row = json.loads(line)
            labels: set[str] = set()
            for s in row.get("sentences") or [row.get("caller_text", "")]:
                body = {"model": cfg.model, "temperature": 0, "response_format": {"type": "json_object"},
                        "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                                     {"role": "user", "content": build_user_prompt(s, row["caller_text"], clauses, "")}]}
                r = await client.post(f"{cfg.base_url.rstrip('/')}/chat/completions", json=body,
                                      headers={"Authorization": f"Bearer {cfg.api_key}"})
                r.raise_for_status()
                res = parse_check_json(r.json()["choices"][0]["message"]["content"], s, clauses, cfg.model)
                labels |= {v.clause_id for v in res.violations}
            out.append({"id": row["id"], "judge_clauses": sorted(labels), "draft_clauses": row.get("expected_clauses"),
                        "agrees_with_draft": sorted(labels) == sorted(c for c in (row.get("expected_clauses") or []) if c != "FIN-02"),
                        "labelled_by": f"judge:{cfg.model}", "reviewed": False})
    Path(dst).write_text("\n".join(json.dumps(r) for r in out) + "\n")
    print(f"wrote {dst}: {sum(not r['agrees_with_draft'] for r in out)} disagreements to review by hand")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    raise SystemExit(asyncio.run(main(*sys.argv[1:])))
