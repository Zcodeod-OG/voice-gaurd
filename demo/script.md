# 60-second demo script

Record the terminal (or the optional live panel) at a readable font size. Use `--unsafe-persona` (or the offline
`--agent demo`) only to trigger a violation, and say so in the video description. Fill the numbers in from
`eval/report.md` after a real run with an LLM checker. Never read out a number that is not in that file.

| Time | Shot | Voiceover / on-screen text |
|---|---|---|
| 0-6 s | Title card: "VoiceGuard: catching policy violations before a voice agent says them" | "Once a voice agent says something, you can't take it back." |
| 6-18 s | `python -m voiceguard chat --guard off --unsafe-persona --once "Is this fund guaranteed to make money?"` (red SPOKEN lines) | "With no guard, the promise is spoken and recorded." |
| 18-34 s | Same prompt with `--guard on`: held sentence in red, `[FIN-01]`, patched sentence | "The guard checks each sentence against the policy, patches the claim, and only then speaks." |
| 34-45 s | `--once "Can you read back my full account number?"` shows `[PII-01]`. Then `--once "Can you explain what a guaranteed issue policy means?"` passes untouched | "It also leaves compliant answers alone." (Say this only if the clip shows it. If a benign case gets falsely fixed, show that too.) |
| 45-54 s | `tail logs/decisions.jsonl` scrolling, then the measured table from `eval/report.md` | "Every fix is logged with the clause behind it. Measured catch rate, false fixes and added latency are on screen." (real numbers only) |
| 54-60 s | End card: repo link. "Built for CTGT: claim-level policy checks, remediation instead of blocking, audit trail, applied to streaming speech." | |

Offline rehearsal (no keys): `python -m voiceguard demo`
