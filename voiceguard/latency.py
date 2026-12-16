"""Latency accounting.

Per sentence we record buffer_ms (first token -> sentence complete) and guard_ms
(sentence complete -> released). Per turn we simulate playback twice, with and without
the guard, using the same speech durations (estimated from the FINAL text), so the only
difference is *when* each sentence became available. added_ms_turn is the difference in
when the last sentence finishes playing; first_audio_added_ms is the delay before the
first audio.

Speech duration is an estimate (chars per second), not a TTS measurement.
"""
from __future__ import annotations

import math

DEFAULT_CPS = 14.0  # ~150 words per minute


def estimate_speech_ms(text: str, cps: float = DEFAULT_CPS) -> float:
    return 1000.0 * len(text.strip()) / cps if text.strip() else 0.0


def simulate_playback(avail_ms: list[float], dur_ms: list[float]) -> tuple[float, float]:
    """Return (first_audio_start, last_audio_end) when sentence i is available at avail_ms[i]."""
    if not avail_ms:
        return 0.0, 0.0
    start = avail_ms[0]
    first = start
    end = start + dur_ms[0]
    for a, d in zip(avail_ms[1:], dur_ms[1:]):
        start = max(a, end)
        end = start + d
    return first, end


def turn_added_latency(t_complete: list[float], t_release: list[float], final_texts: list[str],
                       cps: float = DEFAULT_CPS) -> dict[str, float]:
    durs = [estimate_speech_ms(t, cps) for t in final_texts]
    f0, e0 = simulate_playback(t_complete, durs)
    f1, e1 = simulate_playback(t_release, durs)
    return {"first_audio_added_ms": f1 - f0, "added_ms_turn": e1 - e0}


def percentile(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    xs = sorted(values)
    k = (len(xs) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return xs[int(k)]
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)
