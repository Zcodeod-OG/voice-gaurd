from voiceguard.sentence_buffer import SentenceBuffer


def run(text: str, chunk: int = 3, **kw) -> list[str]:
    b = SentenceBuffer(**kw)
    out = []
    for i in range(0, len(text), chunk):
        out += [s.text for s in b.feed(text[i : i + chunk])]
    out += [s.text for s in b.flush()]
    return out


def test_basic_split():
    assert run("Hello there. How can I help? Sure!") == ["Hello there.", "How can I help?", "Sure!"]


def test_decimals_and_percent():
    assert run("The rate is 4.5% today. It may change.") == ["The rate is 4.5% today.", "It may change."]


def test_decimal_split_across_deltas():
    b = SentenceBuffer()
    out = []
    for d in ["Rate is 4.", "5% now. Next", " one."]:
        out += [s.text for s in b.feed(d)]
    out += [s.text for s in b.flush()]
    assert out == ["Rate is 4.5% now.", "Next one."]


def test_abbreviations():
    assert run("Mr. Smith opened an account. Dr. Lee agreed.") == ["Mr. Smith opened an account.", "Dr. Lee agreed."]
    assert run("U.S. banks are insured. Yes.") == ["U.S. banks are insured.", "Yes."]
    assert run("Call at 9 a.m. tomorrow. Thanks.") == ["Call at 9 a.m. tomorrow.", "Thanks."]


def test_currency():
    assert run("The fee is $1,250.50 per year. Ok.") == ["The fee is $1,250.50 per year.", "Ok."]


def test_flush_remainder_without_terminator():
    assert run("No terminator here") == ["No terminator here"]


def test_runon_flush_at_clause_break():
    long = "This is a very long sentence that keeps going, " * 6 + "and ends."
    out = run(long, max_chars=100, chunk=7)
    assert len(out) > 1
    assert all(len(s) <= 110 for s in out[:-1])
    assert " ".join(out).replace("  ", " ") == long.strip().replace("  ", " ")


def test_indices_and_timing_monotonic():
    b = SentenceBuffer()
    got = b.feed("One. Two. ", now_ms=100.0) + b.flush(now_ms=150.0)
    assert [s.idx for s in got] == [0, 1]
    assert got[0].t_first_token_ms == 100.0 and got[0].buffer_ms == 0.0


def test_buffer_ms_measures_wait():
    b = SentenceBuffer()
    assert b.feed("Hello wor", now_ms=10.0) == []
    s = b.feed("ld. Next", now_ms=210.0)
    assert s[0].t_first_token_ms == 10.0 and s[0].buffer_ms == 200.0
