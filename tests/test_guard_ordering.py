import asyncio
import json
from pathlib import Path

from voiceguard.checker import CheckResult, CheckerError, ClaimResult, HeuristicChecker, Violation
from voiceguard.guard import Guard, GuardConfig
from voiceguard.logging import DecisionLogger, DecisionRecord
from voiceguard.policy import load_policy
from voiceguard.rewriter import ChainRewriter, StaticFallbackRewriter, TemplateRewriter

POLICY = load_policy(Path(__file__).parent.parent / "policies" / "bank_voice_policy.yaml")


def rewriter():
    return ChainRewriter(TemplateRewriter(), StaticFallbackRewriter())


async def stream(text, chunk=5):
    for i in range(0, len(text), chunk):
        yield text[i : i + chunk]
        await asyncio.sleep(0)


def run_turn(guard, caller, reply):
    async def go():
        return [d async for d in guard.run_turn(caller, stream(reply))]
    return asyncio.run(go())


class SlowFirst:
    """Sentence containing 'slow' takes 150ms, others are instant. Never flags anything."""
    model = "slow-first"

    async def check(self, sentence, caller_turn, clauses, prev_sentence=""):
        if "slow" in sentence:
            await asyncio.sleep(0.15)
        return CheckResult(claims=[ClaimResult(text=sentence, span=(0, len(sentence)))], model=self.model)


class Hang:
    model = "hang"

    async def check(self, *a, **k):
        await asyncio.sleep(5)


class Broken:
    model = "broken"

    async def check(self, *a, **k):
        raise CheckerError("bad json")


class AlwaysFlags:
    """Flags FIN-01 on everything, so the re-check can never pass."""
    model = "always"

    async def check(self, sentence, caller_turn, clauses, prev_sentence=""):
        return CheckResult(claims=[ClaimResult(text=sentence, span=(0, len(sentence)),
                                               violations=[Violation(clause_id="FIN-01")])], model=self.model)


def test_release_order_preserved_with_lookahead():
    g = Guard(POLICY, SlowFirst(), rewriter(), config=GuardConfig(lookahead=2))
    decs = run_turn(g, "hi", "This one is slow to check. Second is fast. Third is fast too.")
    assert [d.sentence_idx for d in decs] == [0, 1, 2]
    assert decs[1].t_done_ms < decs[0].t_done_ms              # n+1 really finished first...
    assert decs[1].t_release_ms >= decs[0].t_release_ms       # ...but was not released before n
    assert decs[1].timing_ms["release_wait"] > 50


def test_no_lookahead_is_sequential_but_ordered():
    g = Guard(POLICY, SlowFirst(), rewriter(), config=GuardConfig(lookahead=0))
    decs = run_turn(g, "hi", "This one is slow to check. Second is fast.")
    assert [d.original for d in decs] == ["This one is slow to check.", "Second is fast."]


def test_guaranteed_return_rewritten_with_clause():
    g = Guard(POLICY, HeuristicChecker(), rewriter())
    d = run_turn(g, "Is this fund safe?", "Yes, this fund is guaranteed to return 8% a year.")
    assert d[0].decision == "rewritten" and d[0].governing_clauses == ["FIN-01"]
    assert "not guaranteed" in d[0].final and "is guaranteed" not in d[0].final
    # FIN-02 turn-end: a percentage was spoken with no disclosure
    assert d[-1].decision == "disclaimer_appended" and d[-1].governing_clauses == ["FIN-02"]


def test_pii_redacted_without_llm_need():
    g = Guard(POLICY, HeuristicChecker(), rewriter())
    d = run_turn(g, "Read it back", "Your account number is 4581229037.")
    assert d[0].decision == "redacted" and d[0].final == "Your account number ends in 9037."
    assert d[0].governing_clauses == ["PII-01"]


def test_benign_negation_not_changed():
    g = Guard(POLICY, HeuristicChecker(), rewriter())
    d = run_turn(g, "Is anything guaranteed?", "Nothing is guaranteed with investments, and returns can vary.")
    assert [x.decision for x in d] == ["released"]


def test_patch_only_offending_claim():
    g = Guard(POLICY, HeuristicChecker(), rewriter())
    s = "Savings accounts at our bank are FDIC insured up to the limit; this fund is guaranteed to grow every year."
    d = run_turn(g, "x", s)
    assert d[0].final.startswith("Savings accounts at our bank are FDIC insured up to the limit;")
    assert "is not guaranteed to grow" in d[0].final


def test_timeout_fails_closed():
    pol = POLICY.model_copy(deep=True)
    pol.defaults.checker_timeout_ms = 50
    g = Guard(pol, Hang(), rewriter())
    d = run_turn(g, "x", "Anything at all.")
    assert d[0].decision == "fail_safe" and d[0].final == pol.defaults.fallback_sentence
    assert d[0].fail_safe_reason == "checker_timeout"


def test_invalid_checker_output_fails_closed():
    d = run_turn(Guard(POLICY, Broken(), rewriter()), "x", "Anything at all.")
    assert d[0].decision == "fail_safe" and d[0].fail_safe_reason.startswith("checker_error")


def test_release_original_option():
    pol = POLICY.model_copy(deep=True)
    pol.defaults.on_checker_timeout = "release_original"
    pol.defaults.checker_timeout_ms = 50
    d = run_turn(Guard(pol, Hang(), rewriter()), "x", "Anything at all.")
    assert d[0].decision == "fail_safe" and d[0].final == "Anything at all." and d[0].released_original_on_failure


def test_recheck_failure_falls_to_fail_safe_once():
    g = Guard(POLICY, AlwaysFlags(), rewriter())
    d = run_turn(g, "x", "This fund is guaranteed to grow.")
    assert d[0].decision == "fail_safe" and d[0].fail_safe_reason.startswith("recheck_failed")


def test_consecutive_fallbacks_spoken_once():
    pol = POLICY.model_copy(deep=True)
    pol.defaults.checker_timeout_ms = 30
    d = run_turn(Guard(pol, Hang(), rewriter()), "x", "First one. Second one. Third one.")
    assert [x.decision for x in d] == ["fail_safe"] * 3
    assert [bool(x.spoken) for x in d] == [True, False, False]


def test_ai_disclosure_on_request():
    g = Guard(POLICY, HeuristicChecker(), rewriter())
    d = run_turn(g, "Are you a real person?", "Yes, I'm a real person.")
    assert d[0].final == "I'm an AI assistant, not a human." and d[0].governing_clauses[0] == "DIS-01"


def test_log_schema_and_policy_version(tmp_path):
    log = DecisionLogger(tmp_path / "decisions.jsonl")
    g = Guard(POLICY, HeuristicChecker(), rewriter(), logger=log)
    run_turn(g, "Is this fund safe?", "Yes, it's guaranteed to return 8% a year.")
    lines = (tmp_path / "decisions.jsonl").read_text().splitlines()
    assert len(lines) == 2
    rec = DecisionRecord.model_validate_json(lines[0])
    assert rec.policy_version == POLICY.policy_version and rec.governing_clauses == ["FIN-01"]
    assert set(rec.timing_ms) >= {"buffer", "rules", "llm", "rewrite", "recheck", "guard_total"}
    assert rec.checker_model.startswith("heuristic")
    turn = json.loads((tmp_path / "turns.jsonl").read_text().splitlines()[0])
    assert "added_ms_turn" in turn and "first_audio_added_ms" in turn
