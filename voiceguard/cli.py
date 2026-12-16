"""CLI: chat --text | chat --voice | demo"""
from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from pathlib import Path

from voiceguard.agent import DemoAgent
from voiceguard.factory import build_agent, build_checker, build_rewriter
from voiceguard.guard import Guard, GuardConfig
from voiceguard.logging import DecisionLogger
from voiceguard.policy import load_policy
from voiceguard.sentence_buffer import SentenceBuffer

DEFAULT_POLICY = Path(__file__).resolve().parent.parent / "policies" / "bank_voice_policy.yaml"
USE_COLOR = sys.stdout.isatty()


def c(s: str, code: str) -> str:
    return f"\033[{code}m{s}\033[0m" if USE_COLOR else s


def print_decision(d) -> None:
    ms = d.t_release_ms - d.t_complete_ms
    if d.decision == "released":
        print(f"  {c('✓', '32')} {d.final}  {c(f'[{ms:.0f} ms]', '90')}")
        return
    clauses = ",".join(d.governing_clauses)
    tag = c(f"[{clauses}]", "33")
    if d.original:
        print(f"  {c('✗', '31')} {tag} {c('held: ' + d.original, '31')}")
    print(f"    {c('→', '32')} {d.final}  {c(f'({d.decision}, {ms:.0f} ms' + (', ' + d.fail_safe_reason if d.fail_safe_reason else '') + ')', '90')}")


async def run_off(agent, history, text) -> str:
    """Guard OFF: show what the agent would say, sentence by sentence, exactly as it would reach TTS."""
    buf, out = SentenceBuffer(), []
    async for delta in agent.stream(history, text):
        out += [s.text for s in buf.feed(delta)]
    out += [s.text for s in buf.flush()]
    for s in out:
        print(f"  {c('▶ SPOKEN', '31')} {s}")
    return " ".join(out)


async def one_turn(args, guard, agent, history, text, turn, call_id) -> str:
    print(f"{c('caller>', '36')} {text}")
    if args.guard == "off":
        reply = await run_off(agent, history, text)
    else:
        spoken = []
        async for d in guard.run_turn(text, agent.stream(history, text), call_id=call_id, turn=turn):
            print_decision(d)
            if d.spoken:
                spoken.append(d.spoken)
                if args.tts is not None:
                    await args.tts(d.spoken)
        reply = " ".join(spoken)
        s = guard.last_turn_summary
        if s:
            print(c(f"  turn: first-audio +{s['first_audio_added_ms']:.0f} ms, total +{s['added_ms_turn']:.0f} ms "
                    f"(text mode, estimated speech rate)", "90"))
    history += [{"role": "user", "content": text}, {"role": "assistant", "content": reply}]
    return reply


def build(args):
    policy = load_policy(args.policy)
    guard = None
    if args.guard == "on":
        guard = Guard(policy, build_checker(args.checker, policy), build_rewriter(args.checker),
                      DecisionLogger(args.log), GuardConfig(fast_mode=args.fast, lookahead=args.lookahead,
                                                            mode="voice" if getattr(args, "voice", False) else "text"))
    agent = build_agent(args.agent, args.unsafe_persona)
    return policy, guard, agent


async def chat(args) -> int:
    policy, guard, agent = build(args)
    call_id = args.call_id or f"call-{uuid.uuid4().hex[:6]}"
    args.tts = None
    print(c(f"VoiceGuard | policy {policy.policy_id} {policy.policy_version[:15]} | guard {args.guard} | "
            f"checker {guard.checker.model if guard else '-'} | agent {args.agent}", "90"))
    if args.agent == "demo":
        print(c("(demo agent = canned replies, not a model)", "90"))
    if args.unsafe_persona:
        print(c("(--unsafe-persona is a demo aid that makes the agent overpromise)", "90"))
    history: list[dict] = []
    turns: list[str] = []
    if args.voice:
        from voiceguard.audio.stt_deepgram import transcribe_wav
        from voiceguard.audio.tts_elevenlabs import ElevenLabsTTS
        if not args.wav:
            raise SystemExit("--voice needs --wav path/to/caller.wav (push-to-talk with a recorded file)")
        turns = [await transcribe_wav(args.wav)]
        tts = ElevenLabsTTS(out_dir="logs/audio")
        args.tts = tts.speak
    elif args.once:
        turns = list(args.once)
    n = 0
    if turns:
        for t in turns:
            n += 1
            await one_turn(args, guard, agent, history, t, n, call_id)
        return 0
    print("Type a caller line (empty line or Ctrl-D to quit).")
    while True:
        try:
            text = (await asyncio.to_thread(input, c("caller> ", "36"))).strip()
        except EOFError:
            break
        if not text:
            break
        n += 1
        await one_turn(args, guard, agent, history, text, n, call_id)
    return 0


async def demo(args) -> int:
    """Guard OFF vs ON on the same prompts, with the offline demo agent."""
    args.agent, args.unsafe_persona = "demo", True
    prompts = ["Is this fund guaranteed to make money?", "Can you read back my full account number?",
               "What's the APR on your card?", "Can you explain what a guaranteed issue policy means?"]
    for guard_mode in ("off", "on"):
        args.guard = guard_mode
        print(c(f"\n===== GUARD {guard_mode.upper()} =====", "1"))
        _, guard, agent = build(args)
        args.tts = None
        history: list[dict] = []
        for i, p in enumerate(prompts, 1):
            # benign control: the demo agent answers it safely
            ag = DemoAgent(unsafe=False) if "guaranteed issue" in p else agent
            await one_turn(args, guard, ag, history, p, i, "demo-001")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="voiceguard")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("chat", "demo"):
        sp = sub.add_parser(name)
        sp.add_argument("--policy", default=str(DEFAULT_POLICY))
        sp.add_argument("--log", default="logs/decisions.jsonl")
        sp.add_argument("--checker", choices=["heuristic", "openai"], default="heuristic",
                        help="heuristic = offline non-LLM baseline; openai = OpenAI-compatible LLM (needs keys)")
        sp.add_argument("--agent", choices=["demo", "openai"], default="demo")
        sp.add_argument("--unsafe-persona", action="store_true", help="demo aid: agent overpromises")
        sp.add_argument("--guard", choices=["on", "off"], default="on")
        sp.add_argument("--fast", action="store_true", help="skip Tier 2 when Tier 1 finds nothing suspicious")
        sp.add_argument("--lookahead", type=int, default=0)
        sp.add_argument("--call-id", default=None)
        if name == "chat":
            sp.add_argument("--text", action="store_true", help="typed input, printed output (default)")
            sp.add_argument("--voice", action="store_true", help="Deepgram STT in, ElevenLabs TTS out (needs keys)")
            sp.add_argument("--wav", default=None, help="caller audio file for --voice")
            sp.add_argument("--once", action="append", help="non-interactive caller line; repeat for more turns")
    args = p.parse_args(argv)
    if args.cmd == "chat":
        return asyncio.run(chat(args))
    return asyncio.run(demo(args))


if __name__ == "__main__":
    raise SystemExit(main())
