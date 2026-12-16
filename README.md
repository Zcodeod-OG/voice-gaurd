# VoiceGuard: policy checks for voice agents, before the sentence is spoken.

A prototype of the claim, check, remediate, audit loop for **streaming speech**. A fake bank/insurance voice agent
streams its reply; the guard holds each sentence, splits it into claims, checks them against a short YAML policy,
patches only the violating claim, and releases the result to TTS. Every decision is logged with the clause behind it.

- Claim-level checks against a written policy (`policies/bank_voice_policy.yaml`), deterministic rules first, small LLM second.
- Rewrite instead of block: patch the offending span, append a required disclaimer, redact an identifier, or swap in a fixed line.
- Clause-level audit log (`logs/decisions.jsonl`) with the policy hash, original, final text, checker model and timings.

> **Status.** The guard, tests and eval harness run end to end offline. **No LLM checker, STT or TTS provider has been run
> against live APIs yet** (no keys were available when this was built). Voice modules are untested drafts. There is no
> LLM-checker result below because none has been measured.

## Try it (no API keys)

```bash
pip install -e ".[dev]"
python -m pytest                       # unit tests for buffering, rules, rewriter, ordering, fail-safe, log schema
python -m voiceguard demo              # guard OFF vs ON with canned replies
python -m voiceguard chat --text --agent demo --unsafe-persona          # interactive
python -m voiceguard chat --guard off --agent demo --once "Is this fund guaranteed to make money?"
python eval/run_eval.py fixed --compare   # writes eval/report.md
```

`--agent demo` returns **canned replies, not a model**, and `--checker heuristic` is a **hand-written pattern baseline, not an LLM**.
Both exist so everything is runnable offline. With keys in `.env` (see `.env.example`): `--agent openai --checker openai`.

## Results

Measured by `eval/run_eval.py`, 2026-12-16, Linux x86_64 / 2 CPU cores, checker `heuristic-v0 (non-LLM, offline)`,
text mode, 48 labelled sentences (32 violating, 16 compliant). Full table, misses and false fixes: [`eval/report.md`](eval/report.md).

| Setting | Catch | False-fix (benign controls) | Fail-safe |
|---|---|---|---|
| heuristic baseline, default | 81.2% (26/32; all 6 misses are the "hard" items) | 0.0% (0/16) | 0.0% |

**Limits of these numbers.** The labels were drafted by the same author as the patterns and are pending review by the repo owner,
so this is a development sanity check, not an estimate of real performance. The set includes six "hard" paraphrases
that the patterns miss on purpose. Latency is in-process Python only (sub-millisecond) and says nothing about provider latency.
LLM-checker rows (catch, false-fix, p50/p95 latency) are **not measured yet**: run `python eval/run_eval.py fixed --checker openai --compare`.

## Architecture

```
caller text/STT -> agent LLM (token stream) -> sentence buffer -> Tier 1 rules (regex, spoken digits, triggers)
  -> Tier 2 checker (JSON, temp 0, timeout) -> rewrite/patch -> re-check once -> ordered release -> TTS / stdout
                                   any timeout or error -> fail-safe sentence      every step -> decisions.jsonl
```

| Module | Role |
|---|---|
| `sentence_buffer.py` | Incremental splitter: abbreviations, decimals, currency, run-on flush, end-of-stream flush |
| `rules.py` | PII-01 regex incl. spoken digits; FIN-02 rate/disclosure; DIS-01 caller question; trigger words |
| `checker.py` | `Checker` interface; OpenAI-compatible provider; offline heuristic baseline; disk cache |
| `rewriter.py` | Template patches first, LLM rewrite if no template, static per-clause fallback |
| `guard.py` | Orchestration, ordered release queue, fail-safe, lookahead, turn-end FIN-02, latency accounting |
| `policy.py` | pydantic loader, duplicate-id rejection, `policy_version` = sha256 of the file |

## Decisions

Where the spec left a choice, this is what was picked:

- **Own sentence splitter, no `pysbd`/Pipecat.** Fewer dependencies; covered by tests. `APR.` at a sentence end is treated as a boundary, not an abbreviation.
- **Plain `asyncio` + `httpx`**, no Pipecat/LiveKit. No `pandas`: the report is plain markdown.
- **FIN-02 is turn-level and not sent to the per-sentence checker.** A quoted percentage with no "subject to credit approval" anywhere in the turn gets the clause's disclaimer appended as the final sentence. The rate is spoken first; this is the documented exception to "before it is spoken". Any percentage triggers it, including a fund's past return, which can read oddly ("Rates are subject to..." after a return figure).
- **PII-01 and DIS-01 are deterministic first.** DIS-01 only touches the first sentence of the turn. Redaction reads "number ends in 9037". Ten-digit phone numbers look like account numbers and are redacted.
- **Claim spans come from our own substring search**, never from model-supplied offsets. If a claim cannot be located the whole sentence is patched.
- **Fail closed by default.** Consecutive fail-safe sentences are logged each time but the hand-off line is spoken once. `release_original` is a config option; the log records `released_original_on_failure`.
- **Re-check** runs Tier 1 always and Tier 2 only after an LLM-judged `rewrite`. If it still fails: fail-safe, no loop.
- **Latency accounting**: speech duration is estimated at 14 characters per second, not measured from TTS. `added_ms_turn` compares two simulated playbacks (sentences available at completion vs at release).
- **Dependencies are lower-bounded, not pinned.** Run `uv lock` to pin before relying on versions. Model names, SDK versions and provider docs in the spec were not re-checked here.
- **No git commits were made by the build.**

## Honest limits

- Sentence buffering delays the first audio by itself; TTS on partial text without a guard would start earlier.
- A small checker will miss paraphrases and can be fooled by adversarial wording. The heuristic baseline misses all six "hard" items in the set.
- Turn-level rules (FIN-02) can only be fixed after the rate was already spoken.
- Cross-sentence violations ("Is it guaranteed? Yes.") rely on the previous sentence and caller turn passed to the checker. Gaps remain, and the heuristic baseline ignores that context.
- Spoken digits split by other words ("4581 and then 2290") defeat the regex run-grouping.
- STT errors happen before the agent answers; the guard checks the agent's output only. Speech-to-speech models without a text stream cannot be guarded this way.
- Fail-closed protects compliance but replaces harmless sentences with a hand-off line when the checker is slow.
- The sample policy is illustrative and is not a copy of, or a claim of compliance with, any FINRA, SEC, CFPB or state rule. Not legal advice.
- All callers, accounts and numbers are fictional.

## Why this exists

CTGT's Policy Engine turns written policy into checks on each model claim, rewrites only the non-compliant parts and logs
the clause behind each change. Speech makes that harder because a spoken sentence cannot be recalled. This repo is a small
version of that loop under a real-time constraint, built by someone who already ships streaming audio (Bookly Audio).

## Layout

`voiceguard/` package, `policies/`, `eval/` (`fixed_responses.jsonl`, `prompts.jsonl`, `run_eval.py`, `judge.py`), `tests/`,
`demo/script.md`, `SPEC.md` (the original build spec). Logs go to `logs/` (gitignored).
