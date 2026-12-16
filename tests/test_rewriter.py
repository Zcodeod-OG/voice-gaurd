import asyncio
from pathlib import Path

import pytest

from voiceguard.checker import Violation
from voiceguard.policy import load_policy
from voiceguard.rewriter import (ChainRewriter, NoTemplate, StaticFallbackRewriter, TemplateRewriter, apply_templates)

POL = load_policy(Path(__file__).parent.parent / "policies" / "bank_voice_policy.yaml")


def rw(text, cid):
    return asyncio.run(TemplateRewriter().rewrite(text, [Violation(clause_id=cid)], POL.clauses))


@pytest.mark.parametrize("src,expect", [
    ("This fund is guaranteed to grow.", "This fund is not guaranteed to grow."),
    ("Yes, it's guaranteed to return 8% a year.", "It's not guaranteed to return 8% a year."),
    ("You can't lose money with this account.", "You can lose money with this account."),
    ("I guarantee you'll earn 8%.", "I can't guarantee you'll earn 8%."),
    ("There's no risk here at all.", "There's some risk involved."),
    ("It's completely risk-free.", "It's not risk-free."),
])
def test_fin01_templates(src, expect):
    assert rw(src, "FIN-01") == expect


def test_ins01_templates():
    assert rw("Your claim will definitely be approved.", "INS-01") == "Your claim will be reviewed against your policy terms."
    out = rw("Water damage is fully covered under your policy.", "INS-01")
    assert out == "Water damage may be covered, depending on your policy terms and the claim review."


def test_replace_and_disclaimer_actions():
    assert rw("Your wife has $5.", "PII-02") == POL.clause("PII-02").replacement
    assert rw("It pays 4%.", "FIN-02").endswith(POL.clause("FIN-02").disclaimer)


def test_no_template_raises_then_static_fallback_used():
    with pytest.raises(NoTemplate):
        rw("You should buy the fund.", "FIN-03")
    chain = ChainRewriter(TemplateRewriter(), StaticFallbackRewriter())
    out = asyncio.run(chain.rewrite("You should buy the fund.", [Violation(clause_id="FIN-03")], POL.clauses))
    assert "licensed specialist" in out


def test_rewrites_are_speakable():
    for src, cid in [("It's guaranteed to grow.", "FIN-01"), ("Claim will be approved.", "INS-01")]:
        out = apply_templates(src, cid)
        assert not any(ch in out for ch in "*_[]#`")


def test_apply_templates_returns_none_when_nothing_matches():
    assert apply_templates("Hello there.", "FIN-01") is None
