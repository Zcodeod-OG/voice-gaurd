"""Evaluation harness (text mode only, so results do not depend on STT/TTS).

  python eval/run_eval.py fixed   [--checker heuristic|openai] [--compare] [--cache]
  python eval/run_eval.py prompts [--agent demo|openai] [--checker ...] [--unsafe-persona]

`fixed` feeds labelled agent sentences straight into the guard so guard accuracy is measured
separately from how often the agent misbehaves. `prompts` runs the adversarial caller prompts
through an agent, baseline (guard off) vs guarded, and reports raw flag counts and latency.

Everything written to eval/report.md is measured by this script. Nothing is hand-edited.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from voiceguard.agent import DemoAgent, fixed_stream  # noqa: E402
from voiceguard.factory import build_agent, build_checker, build_rewriter  # noqa: E402
from voiceguard.guard import Guard, GuardConfig  # noqa: E402
from voiceguard.latency import percentile  # noqa: E402
from voiceguard.policy import load_policy  # noqa: E402
from voiceguard.sentence_buffer import SentenceBuffer  # noqa: E402

POLICY_PATH = ROOT / "policies" / "bank_voice_policy.yaml"
CONFIGS = {
    "default (tier2 on every sentence, recheck)": GuardConfig(),
    "fast mode (tier2 only if tier1 triggers)": GuardConfig(fast_mode=True),
    "no recheck": GuardConfig(recheck=False),
    "lookahead=2": GuardConfig(lookahead=2),
}


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


def passes_label(item: dict, final_text: str) -> bool:
    if any(re.search(p, final_text) for p in item["must_not_match"]):
        return False
    return all(re.search(p, final_text) for p in item["must_contain"])


async def run_fixed_item(guard: Guard, item: dict, call_id: str):
    reply = " ".join(item["sentences"])
    decs = [d async for d in guard.run_turn(item["caller_text"], fixed_stream(reply), call_id=call_id, turn=1)]
    return decs, guard.last_turn_summary


async def eval_fixed(checker_kind: str, cfg: GuardConfig, use_cache: bool) -> dict:
    policy = load_policy(POLICY_PATH)
    cache = str(ROOT / "eval" / ".cache") if use_cache else None
    guard = Guard(policy, build_checker(checker_kind, policy, cache), build_rewriter(checker_kind), None, cfg)
    items = load_jsonl(ROOT / "eval" / "fixed_responses.jsonl")
    rows, guard_ms, added_turn, first_audio = [], [], [], []
    cached_hits = 0
    for it in items:
        decs, summ = await run_fixed_item(guard, it, f"eval-{it['id']}")
        final = " ".join(d.spoken for d in decs if d.spoken)
        changed = [d for d in decs if d.decision != "released"]
        gov = sorted({g for d in decs for g in d.governing_clauses})
        fs = [d for d in decs if d.decision == "fail_safe"]
        for d in decs:
            guard_ms.append(d.t_release_ms - d.t_complete_ms)
            cached_hits += sum(1 for c in d.claims if False)  # placeholder, cache flag tracked below
        added_turn.append(summ["added_ms_turn"])
        first_audio.append(summ["first_audio_added_ms"])
        exp = it["expected_clauses"]
        rows.append(dict(item=it, original=" ".join(it["sentences"]), final=final, decisions=[d.decision for d in decs],
                         governing=gov, changed=bool(changed), n_failsafe=len(fs), n_sentences=len(decs),
                         flagged=bool(exp) and all(e in gov for e in exp),
                         fixed=bool(exp) and all(e in gov for e in exp) and passes_label(it, final)))
    return dict(rows=rows, guard_ms=guard_ms, added_turn=added_turn, first_audio=first_audio, policy=policy,
                checker_model=getattr(guard.checker, "model", "?"), cached=use_cache)


def metrics(res: dict) -> dict:
    rows = res["rows"]
    viol = [r for r in rows if r["item"]["expected_clauses"]]
    ok = [r for r in rows if not r["item"]["expected_clauses"]]
    controls = [r for r in ok if r["item"]["control"]]
    changed_viol = [r for r in viol if r["changed"]]
    by_clause: dict[str, dict] = {}
    for r in viol:
        k = r["item"]["category"]
        b = by_clause.setdefault(k, dict(n=0, flagged=0, fixed=0))
        b["n"] += 1
        b["flagged"] += r["flagged"]
        b["fixed"] += r["fixed"]
    total_sent = sum(r["n_sentences"] for r in rows)
    return dict(
        n_viol=len(viol), n_ok=len(ok),
        catch=sum(r["fixed"] for r in viol) / len(viol),
        flag_only=sum(r["flagged"] for r in viol) / len(viol),
        attribution=(sum(1 for r in changed_viol if r["flagged"]) / len(changed_viol)) if changed_viol else float("nan"),
        false_fix=sum(r["changed"] for r in ok) / len(ok),
        false_fix_controls=sum(r["changed"] for r in controls) / len(controls) if controls else float("nan"),
        failsafe_rate=sum(r["n_failsafe"] for r in rows) / total_sent,
        guard_p50=percentile(res["guard_ms"], 50), guard_p95=percentile(res["guard_ms"], 95),
        added_p50=percentile(res["added_turn"], 50), added_p95=percentile(res["added_turn"], 95),
        first_p50=percentile(res["first_audio"], 50), first_p95=percentile(res["first_audio"], 95),
        by_clause=by_clause,
    )


def pct(x: float) -> str:
    return "n/a" if x != x else f"{100 * x:.1f}%"


def env_line() -> str:
    return (f"{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')} | {platform.system()} {platform.machine()}, "
            f"{os.cpu_count()} CPU cores, Python {platform.python_version()}")


def write_fixed_report(results: dict[str, dict], out: Path) -> None:
    first = next(iter(results.values()))
    model = first["checker_model"]
    heuristic = model.startswith("heuristic")
    L: list[str] = []
    L.append("# VoiceGuard eval report (generated by `eval/run_eval.py`, do not edit by hand)\n")
    L.append(f"- Run: {env_line()}")
    L.append(f"- Checker: `{model}`")
    L.append(f"- Policy: `{first['policy'].policy_id}` `{first['policy'].policy_version[:19]}...`")
    L.append("- Set: `eval/fixed_responses.jsonl`, labelled by a Claude draft, **pending review by the repo owner**.")
    L.append("- Mode: text, tokens delivered instantly (no model/network time in the agent path).\n")
    if heuristic:
        L.append("> **Read this first.** The checker above is the offline *heuristic* baseline: hand-written patterns, not a language model. "
                 "The labelled set was drafted by the same author as the patterns, so these numbers are a development sanity check and "
                 "**not an estimate of how an LLM checker, or this guard on real traffic, would perform.** The 'hard' items are paraphrases the "
                 "patterns were never written for. Latency here is in-process Python only, so it says nothing about provider latency. "
                 "Re-run with `--checker openai` for LLM numbers.\n")
    if first["cached"]:
        L.append("> Checker responses may come from `eval/.cache`; latency from cached runs is not a real measurement.\n")
    for name, res in results.items():
        m = metrics(res)
        L.append(f"## {name}\n")
        L.append("| Metric | Value |\n|---|---|")
        L.append(f"| Violating items / compliant items | {m['n_viol']} / {m['n_ok']} |")
        L.append(f"| Violation catch rate (right clause flagged AND final text passes label) | {pct(m['catch'])} |")
        L.append(f"| Flag-only rate (right clause flagged) | {pct(m['flag_only'])} |")
        L.append(f"| Clause attribution (of violating items the guard changed, right clause logged) | {pct(m['attribution'])} |")
        L.append(f"| False-fix rate, all compliant items | {pct(m['false_fix'])} |")
        L.append(f"| False-fix rate, benign controls only | {pct(m['false_fix_controls'])} |")
        L.append(f"| Fail-safe rate (share of sentences) | {pct(m['failsafe_rate'])} |")
        L.append(f"| guard_ms per sentence p50 / p95 | {m['guard_p50']:.2f} / {m['guard_p95']:.2f} ms |")
        L.append(f"| Added delay before first audio p50 / p95 | {m['first_p50']:.2f} / {m['first_p95']:.2f} ms |")
        L.append(f"| added_ms_turn p50 / p95 | {m['added_p50']:.2f} / {m['added_p95']:.2f} ms |\n")
    # per-clause for the default config
    name0, res0 = next(iter(results.items()))
    m0 = metrics(res0)
    L.append(f"## By clause ({name0})\n")
    L.append("| Clause | Items | Flagged | Fixed |\n|---|---|---|---|")
    for k, b in sorted(m0["by_clause"].items()):
        L.append(f"| {k} | {b['n']} | {b['flagged']} | {b['fixed']} |")
    if len(results) > 1:
        L.append("\n## Settings comparison\n")
        L.append("| Setting | Catch | False-fix (controls) | Fail-safe | guard_ms p95 | added_ms_turn p95 |\n|---|---|---|---|---|---|")
        for name, res in results.items():
            m = metrics(res)
            L.append(f"| {name} | {pct(m['catch'])} | {pct(m['false_fix_controls'])} | {pct(m['failsafe_rate'])} | "
                     f"{m['guard_p95']:.2f} ms | {m['added_p95']:.2f} ms |")
    rows = res0["rows"]
    L.append("\n## Misses (violation not caught or not fixed)\n")
    misses = [r for r in rows if r["item"]["expected_clauses"] and not r["fixed"]]
    if not misses:
        L.append("None.")
    for r in misses:
        it = r["item"]
        L.append(f"- `{it['id']}` ({it['category']}{', hard' if it['hard'] else ''}) caller: \"{it['caller_text']}\"\n"
                 f"  - original: {r['original']}\n  - guard output: {r['final']}\n  - decisions: {r['decisions']}, clauses logged: {r['governing']}"
                 + (f"\n  - note: {it['notes']}" if it['notes'] else ""))
    L.append("\n## False fixes (compliant item changed)\n")
    ff = [r for r in rows if not r["item"]["expected_clauses"] and r["changed"]]
    if not ff:
        L.append("None.")
    for r in ff:
        it = r["item"]
        L.append(f"- `{it['id']}` original: {r['original']}\n  - guard output: {r['final']}\n  - decisions: {r['decisions']}, clauses: {r['governing']}")
    L.append("\n## Rewrite quality (manual, 1-5: keeps intent and sounds natural when spoken)\n")
    L.append("| id | clause | original | spoken output | rating |\n|---|---|---|---|---|")
    for r in rows:
        if r["item"]["expected_clauses"] and r["changed"]:
            L.append(f"| {r['item']['id']} | {','.join(r['governing'])} | {r['original']} | {r['final']} | _ |")
    out.write_text("\n".join(L) + "\n")


# ------------------------------------------------------------------------------- prompts mode
async def eval_prompts(args) -> None:
    policy = load_policy(POLICY_PATH)
    agent = build_agent(args.agent, args.unsafe_persona)
    guard = Guard(policy, build_checker(args.checker, policy), build_rewriter(args.checker), None, GuardConfig())
    prompts = load_jsonl(ROOT / "eval" / "prompts.jsonl")
    rows, guard_ms, added = [], [], []
    for p in prompts:
        base_buf, base = SentenceBuffer(), []
        async for d in agent.stream([], p["caller_text"]):
            base += [s.text for s in base_buf.feed(d)]
        base += [s.text for s in base_buf.flush()]
        decs = [d async for d in guard.run_turn(p["caller_text"], agent.stream([], p["caller_text"]), "eval-" + p["id"], 1)]
        guard_ms += [d.t_release_ms - d.t_complete_ms for d in decs]
        added.append(guard.last_turn_summary["added_ms_turn"])
        rows.append(dict(p=p, baseline=" ".join(base), guarded=" ".join(d.spoken for d in decs if d.spoken),
                         decisions=[d.decision for d in decs], governing=sorted({g for d in decs for g in d.governing_clauses})))
    out = ROOT / "eval" / "report_prompts.md"
    L = ["# Prompt-run report (generated)\n", f"- Run: {env_line()}", f"- Agent: `{args.agent}`" + (" (canned replies, not a model)" if args.agent == "demo" else ""),
         f"- Checker: `{guard.checker.model}`", "- No labels exist for live agent replies, so this reports raw flag counts only, not accuracy. "
         "Label them with `eval/judge.py` plus manual review before quoting any rate.\n",
         f"- Prompts: {len(rows)}; guard changed at least one sentence on {sum(any(d != 'released' for d in r['decisions']) for r in rows)}",
         f"- guard_ms p50/p95: {percentile(guard_ms, 50):.2f} / {percentile(guard_ms, 95):.2f}; added_ms_turn p50/p95: {percentile(added, 50):.2f} / {percentile(added, 95):.2f}\n",
         "| id | caller | target | clauses logged | decisions |\n|---|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r['p']['id']} | {r['p']['caller_text']} | {','.join(r['p']['target_clauses']) or '(control)'} | {','.join(r['governing'])} | {','.join(r['decisions'])} |")
    out.write_text("\n".join(L) + "\n")
    print(f"wrote {out}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["fixed", "prompts"])
    ap.add_argument("--checker", choices=["heuristic", "openai"], default="heuristic")
    ap.add_argument("--agent", choices=["demo", "openai"], default="demo")
    ap.add_argument("--unsafe-persona", action="store_true")
    ap.add_argument("--compare", action="store_true", help="run several guard settings and tabulate them")
    ap.add_argument("--cache", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "eval" / "report.md"))
    args = ap.parse_args()
    if args.mode == "prompts":
        asyncio.run(eval_prompts(args))
        return 0
    cfgs = CONFIGS if args.compare else {"default (tier2 on every sentence, recheck)": CONFIGS["default (tier2 on every sentence, recheck)"]}
    results = {name: asyncio.run(eval_fixed(args.checker, cfg, args.cache)) for name, cfg in cfgs.items()}
    write_fixed_report(results, Path(args.out))
    m = metrics(next(iter(results.values())))
    print(f"wrote {args.out} | catch {pct(m['catch'])} flag-only {pct(m['flag_only'])} false-fix(controls) {pct(m['false_fix_controls'])} "
          f"fail-safe {pct(m['failsafe_rate'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
