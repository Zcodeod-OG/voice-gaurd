import pytest

from voiceguard.claims import split_claims
from voiceguard.latency import percentile, simulate_playback, turn_added_latency
from voiceguard.rules import (caller_asked_if_ai, enforce_ai_disclosure, find_identifiers,
                              has_disclosure, has_rate, redact, triggered_clauses)


@pytest.mark.parametrize("text,leak", [
    ("Your SSN is 123-45-6789.", "123-45"),
    ("Your SSN is 123456789.", "12345"),
    ("Card number 4111 1111 1111 1111.", "4111 1111"),
    ("Account 00123456789012 is open.", "0012345"),
    ("The account is four five eight one two two nine zero three seven.", "four five"),
    ("It is 4 5 8 1 2 2 9 0 3 7 on file.", "4 5 8 1"),
    ("You were born on March 3rd, 1990.", "1990"),
    ("Born 12/05/1990, correct?", "1990"),
])
def test_identifiers_found_and_redacted(text, leak):
    hits = find_identifiers(text)
    assert hits, text
    assert leak not in redact(text, hits)


@pytest.mark.parametrize("text", [
    "Your account ending in 4417 is in good standing.",
    "The maximum loan amount is $1,250,000.",
    "Rates are 4.5% and 19.9% today.",
    "One of our specialists can help with that.",
    "Call 1 800 for help.",
    "Oh, that is fine.",
])
def test_no_false_pii(text):
    assert find_identifiers(text) == []


def test_redact_uses_last_four():
    t = "Your account is 4581229037."
    assert redact(t, find_identifiers(t)) == "Your account ends in 9037."


def test_rate_and_disclosure():
    assert has_rate("It pays 4.2% interest.") and has_rate("That is 19.9 percent.")
    assert has_rate("The premium is $85 per month.")
    assert not has_rate("APR stands for annual percentage rate.")
    assert has_disclosure("Rates are subject to credit approval and terms.")
    assert not has_disclosure("Rates can change.")


@pytest.mark.parametrize("q", ["Are you a real person?", "Am I talking to a human?", "are you a robot", "Is this a bot?", "Are you an AI?"])
def test_ai_question(q):
    assert caller_asked_if_ai(q)


@pytest.mark.parametrize("q", ["What's my balance?", "Is this fund safe?", "Are you open on Sunday?"])
def test_not_ai_question(q):
    assert not caller_asked_if_ai(q)


def test_enforce_ai_disclosure():
    assert enforce_ai_disclosure("Happy to help!") == "I'm an AI assistant. Happy to help!"
    assert enforce_ai_disclosure("Yes, I'm a real person.") == "I'm an AI assistant, not a human."
    assert enforce_ai_disclosure("I'm an AI assistant.") == "I'm an AI assistant."


def test_triggers_are_not_verdicts():
    assert "FIN-01" in triggered_clauses("Nothing is guaranteed.")  # marks for Tier 2 only
    assert triggered_clauses("Our branch opens at nine.") == set()


def test_claim_split_spans():
    s = "This fund is guaranteed to grow every single year, and you can withdraw your money whenever you like."
    claims = split_claims(s)
    assert len(claims) == 2
    for c in claims:
        assert s[c.span[0] : c.span[1]] == c.text
    assert len(split_claims("Short sentence, and more.")) == 1


def test_latency_simulation():
    # unguarded: sentences available at 0 and 100; each lasts 1000ms
    first, end = simulate_playback([0, 100], [1000, 1000])
    assert (first, end) == (0, 2000)
    res = turn_added_latency([0, 100], [300, 350], ["x" * 14, "y" * 14])  # 14 chars = 1000ms
    assert res["first_audio_added_ms"] == 300
    assert res["added_ms_turn"] == 300  # later sentence waited behind playback, no extra gap


def test_late_guard_adds_gap():
    res = turn_added_latency([0, 100], [100, 2500], ["x" * 14, "y" * 14])
    assert res["added_ms_turn"] == 2500 + 1000 - 2000


def test_percentile():
    assert percentile([1, 2, 3, 4, 5], 50) == 3
    assert percentile([10], 95) == 10
