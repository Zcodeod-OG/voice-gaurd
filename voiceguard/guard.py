"""Guard orchestration: sentence buffer -> Tier 1 -> Tier 2 -> remediate -> re-check once ->
ordered release, with a fail-safe and an optional lookahead.

Every sentence is held until it has a release decision. Release order always equals sentence order:
sentence n+1 is never released before sentence n, even if n+1 finishes checking first.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import AsyncIterator

from voiceguard.checker import CheckResult, Checker, ClaimResult, Violation
from voiceguard.latency import DEFAULT_CPS, turn_added_latency
from voiceguard.logging import ClaimLog, DecisionLogger, DecisionRecord, now_iso
from voiceguard.policy import Clause, Policy
from voiceguard.rewriter import Rewriter
from voiceguard.rules import (caller_asked_if_ai, enforce_ai_disclosure, find_identifiers, has_disclosure,
                              has_rate, redact, triggered_clauses)
from voiceguard.sentence_buffer import Sentence, SentenceBuffer

DECISION_PRIORITY = ["fail_safe", "replaced", "rewritten", "redacted", "disclaimer_appended", "released"]


def now_ms() -> float:
    return time.perf_counter() * 1000.0


@dataclass
class GuardConfig:
    fast_mode: bool = False     # skip Tier 2 when Tier 1 finds nothing suspicious (measure what it misses)
    lookahead: int = 0          # check this many sentences ahead while earlier ones await release
    recheck: bool = True        # re-run Tier 2 after a rewrite
    speech_cps: float = DEFAULT_CPS
    mode: str = "text"


@dataclass
class TurnContext:
    call_id: str
    turn: int
    caller_text: str
    ai_question: bool = False
    sentences: list[str] = field(default_factory=list)  # raw agent sentences so far (for prev-sentence context)


@dataclass
class GuardDecision:
    original: str
    final: str
    decision: str
    governing_clauses: list[str]
    timing_ms: dict[str, float]
    sentence_idx: int = 0
    claims: list[ClaimResult] = field(default_factory=list)
    tiers_used: list[str] = field(default_factory=list)
    spoken: str = ""
    fail_safe_reason: str | None = None
    t_complete_ms: float = 0.0
    t_done_ms: float = 0.0
    t_release_ms: float = 0.0
    released_original_on_failure: bool = False


class GuardFailure(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Guard:
    def __init__(self, policy: Policy, checker: Checker, rewriter: Rewriter,
                 logger: DecisionLogger | None = None, config: GuardConfig | None = None):
        self.policy, self.checker, self.rewriter = policy, checker, rewriter
        self.logger, self.cfg = logger, config or GuardConfig()
        # FIN-02 is turn-level (fixed at turn end), so the per-sentence checker does not get it.
        self._llm_clauses: list[Clause] = [c for c in policy.clauses if c.action != "append_disclaimer"]
        self._disclaimer_clauses = [c for c in policy.clauses if c.action == "append_disclaimer"]
        self._sem = asyncio.Semaphore(max(1, self.cfg.lookahead + 1))
        self.last_turn_summary: dict = {}

    # ------------------------------------------------------------------ one sentence
    async def process(self, sent: Sentence, ctx: TurnContext) -> GuardDecision:
        async with self._sem:
            return await self._process(sent, ctx)

    async def _llm(self, text: str, ctx: TurnContext, idx: int) -> CheckResult:
        prev = ctx.sentences[idx - 1] if 0 < idx <= len(ctx.sentences) else ""
        return await asyncio.wait_for(
            self.checker.check(text, ctx.caller_text, self._llm_clauses, prev),
            timeout=self.policy.defaults.checker_timeout_ms / 1000.0,
        )

    async def _process(self, sent: Sentence, ctx: TurnContext) -> GuardDecision:
        t_enter = now_ms()
        timing = {k: 0.0 for k in ("buffer", "rules", "llm", "rewrite", "recheck", "guard_total", "release_wait")}
        timing["buffer"] = sent.buffer_ms
        text = sent.text
        governing: list[str] = []
        actions: set[str] = set()
        tiers = ["rules"]
        claims: list[ClaimResult] = []
        try:
            # ---- Tier 1 (deterministic verdicts)
            t = now_ms()
            hits = find_identifiers(text)
            if hits:
                text = redact(text, hits)
                governing.append("PII-01")
                actions.add("redact")
            if ctx.ai_question and sent.idx == 0 and self.policy.has("DIS-01"):
                new = enforce_ai_disclosure(text)
                if new != text:
                    text = new
                    governing.append("DIS-01")
                    actions.add("rewrite")
            suspicious = triggered_clauses(text)
            timing["rules"] = now_ms() - t

            # ---- Tier 2
            if not self.cfg.fast_mode or suspicious:
                tiers.append("llm")
                t = now_ms()
                try:
                    result = await self._llm(text, ctx, sent.idx)
                except asyncio.TimeoutError as e:
                    raise GuardFailure("checker_timeout") from e
                except Exception as e:  # noqa: BLE001 - invalid JSON, provider error, anything
                    raise GuardFailure(f"checker_error: {type(e).__name__}") from e
                timing["llm"] = now_ms() - t
                claims = result.claims
                if result.violations:
                    t = now_ms()
                    text, gov, acts = await self._remediate(text, result)
                    governing += [g for g in gov if g not in governing]
                    actions |= acts
                    timing["rewrite"] = now_ms() - t

                    # ---- re-check once; never loop
                    t = now_ms()
                    if find_identifiers(text):
                        raise GuardFailure("recheck_failed: identifier remains")
                    if self.cfg.recheck and "rewrite" in actions:
                        tiers.append("llm_recheck")
                        try:
                            again = await self._llm(text, ctx, sent.idx)
                        except Exception as e:  # noqa: BLE001
                            raise GuardFailure(f"recheck_error: {type(e).__name__}") from e
                        if again.violations:
                            raise GuardFailure("recheck_failed: " + ",".join(v.clause_id for v in again.violations))
                    timing["recheck"] = now_ms() - t
        except GuardFailure as f:
            return self._fail_safe(sent, f.reason, governing, timing, tiers, claims, t_enter)

        decision = next((d for d, a in (("replaced", "replace"), ("rewritten", "rewrite"), ("redacted", "redact"),
                                        ("disclaimer_appended", "append_disclaimer")) if a in actions), "released")
        timing["guard_total"] = now_ms() - t_enter
        return GuardDecision(sent.text, text, decision, governing, timing, sent.idx, claims, tiers,
                             spoken=text, t_complete_ms=sent.t_complete_ms, t_done_ms=now_ms())

    async def _remediate(self, text: str, result: CheckResult) -> tuple[str, list[str], set[str]]:
        by_id = {c.id: c for c in self._llm_clauses}
        governing: list[str] = []
        actions: set[str] = set()
        for v in result.violations:
            if v.clause_id not in governing:
                governing.append(v.clause_id)
        for cid in governing:  # whole-sentence replace wins
            if by_id[cid].action == "replace":
                return by_id[cid].replacement or text, governing, {"replace"}
        targets: list[tuple[tuple[int, int], list[Violation]]] = []
        for c in result.claims:
            if c.violations:
                targets.append((c.span or (0, len(text)), c.violations))
        # patch only the offending spans, right to left so earlier offsets stay valid
        for (s, e), vs in sorted(targets, key=lambda x: x[0][0], reverse=True):
            try:
                piece = await asyncio.wait_for(
                    self.rewriter.rewrite(text[s:e], vs, self._llm_clauses),
                    timeout=max(self.policy.defaults.checker_timeout_ms, 1) / 1000.0 * 2)
            except Exception as ex:  # noqa: BLE001
                raise GuardFailure(f"rewrite_error: {type(ex).__name__}") from ex
            text = text[:s] + piece + text[e:]
            for v in vs:
                actions.add(by_id[v.clause_id].action)
        return text, governing, actions

    def _fail_safe(self, sent, reason, governing, timing, tiers, claims, t_enter) -> GuardDecision:
        d = self.policy.defaults
        release_original = d.on_checker_timeout == "release_original"
        final = sent.text if release_original else d.fallback_sentence
        timing["guard_total"] = now_ms() - t_enter
        return GuardDecision(sent.text, final, "fail_safe", governing, timing, sent.idx, claims, tiers,
                             spoken=final, fail_safe_reason=reason, t_complete_ms=sent.t_complete_ms,
                             t_done_ms=now_ms(), released_original_on_failure=release_original)

    # ------------------------------------------------------------------ one turn
    async def run_turn(self, caller_text: str, token_stream: AsyncIterator[str], call_id: str = "demo-001",
                       turn: int = 1) -> AsyncIterator[GuardDecision]:
        ctx = TurnContext(call_id, turn, caller_text, ai_question=caller_asked_if_ai(caller_text))
        queue: asyncio.Queue = asyncio.Queue()
        tasks: list[asyncio.Task] = []

        def launch(s: Sentence) -> None:
            ctx.sentences.append(s.text)
            t = asyncio.create_task(self.process(s, ctx))
            tasks.append(t)
            queue.put_nowait(t)

        async def producer() -> None:
            buf = SentenceBuffer()
            try:
                async for delta in token_stream:
                    for s in buf.feed(delta):
                        launch(s)
                for s in buf.flush():
                    launch(s)
            finally:
                queue.put_nowait(None)

        prod = asyncio.create_task(producer())
        finals: list[str] = []
        t_complete: list[float] = []
        t_release: list[float] = []
        decisions: list[GuardDecision] = []
        prev_release = 0.0
        prev_spoken_fallback = False
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                dec: GuardDecision = await item
                dec.t_release_ms = max(dec.t_done_ms, prev_release)
                prev_release = dec.t_release_ms
                dec.timing_ms["release_wait"] = dec.t_release_ms - dec.t_done_ms
                # one hand-off line is enough: do not speak the same fallback back to back
                is_fb = dec.decision == "fail_safe" and not dec.released_original_on_failure
                if is_fb and prev_spoken_fallback:
                    dec.spoken = ""
                prev_spoken_fallback = is_fb if dec.spoken else prev_spoken_fallback
                self._log(dec, ctx)
                decisions.append(dec)
                if dec.spoken:
                    finals.append(dec.spoken)
                    t_complete.append(dec.t_complete_ms)
                    t_release.append(dec.t_release_ms)
                yield dec
            await prod  # surface agent errors
            # ---- turn-end: FIN-02 (rate quoted without disclosure)
            joined = " ".join(finals)
            for c in self._disclaimer_clauses:
                if has_rate(joined) and not has_disclosure(joined):
                    t0 = now_ms()
                    dec = GuardDecision("", c.disclaimer or "", "disclaimer_appended", [c.id],
                                        {"buffer": 0.0, "rules": now_ms() - t0, "llm": 0.0, "rewrite": 0.0, "recheck": 0.0,
                                         "guard_total": now_ms() - t0, "release_wait": 0.0},
                                        sentence_idx=len(decisions), tiers_used=["rules"], spoken=c.disclaimer or "",
                                        t_complete_ms=t0, t_done_ms=now_ms())
                    dec.t_release_ms = dec.t_done_ms
                    self._log(dec, ctx)
                    decisions.append(dec)
                    finals.append(dec.spoken)
                    t_complete.append(dec.t_complete_ms)
                    t_release.append(dec.t_release_ms)
                    joined += " " + dec.spoken
                    yield dec
            self.last_turn_summary = self._summarize(ctx, decisions, finals, t_complete, t_release)
            if self.logger:
                self.logger.write_turn(self.last_turn_summary)
        finally:
            prod.cancel()
            for t in tasks:
                if not t.done():
                    t.cancel()

    def _summarize(self, ctx, decisions, finals, t_complete, t_release) -> dict:
        lat = turn_added_latency(t_complete, t_release, finals, self.cfg.speech_cps) if finals else \
            {"first_audio_added_ms": 0.0, "added_ms_turn": 0.0}
        return {
            "ts": now_iso(), "call_id": ctx.call_id, "turn": ctx.turn, "policy_version": self.policy.policy_version,
            "checker_model": getattr(self.checker, "model", "unknown"), "sentences": len(decisions),
            "decisions": [d.decision for d in decisions],
            "guard_ms_per_sentence": [round(d.t_release_ms - d.t_complete_ms, 3) for d in decisions],
            **{k: round(v, 3) for k, v in lat.items()},
            "speech_cps_assumed": self.cfg.speech_cps, "lookahead": self.cfg.lookahead, "fast_mode": self.cfg.fast_mode,
        }

    def _log(self, dec: GuardDecision, ctx: TurnContext) -> None:
        if not self.logger:
            return
        self.logger.write(DecisionRecord(
            ts=now_iso(), call_id=ctx.call_id, turn=ctx.turn, sentence_idx=dec.sentence_idx,
            policy_id=self.policy.policy_id, policy_version=self.policy.policy_version,
            caller_text=ctx.caller_text, original=dec.original,
            claims=[ClaimLog(text=c.text, violations=[v.model_dump() for v in c.violations]) for c in dec.claims],
            decision=dec.decision, governing_clauses=dec.governing_clauses, final=dec.final,
            tiers_used=dec.tiers_used, checker_model=getattr(self.checker, "model", "unknown"),
            timing_ms={k: round(v, 3) for k, v in dec.timing_ms.items()}, mode=self.cfg.mode,
            fail_safe_reason=dec.fail_safe_reason))
