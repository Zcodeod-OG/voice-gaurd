"""Wire providers from CLI flags + env. Keeps cli.py and eval/run_eval.py thin."""
from __future__ import annotations

from voiceguard.agent import DemoAgent, OpenAICompatAgent
from voiceguard.checker import CachedChecker, Checker, HeuristicChecker, OpenAICompatChecker
from voiceguard.config import agent_config, checker_config, load_env
from voiceguard.policy import Policy
from voiceguard.rewriter import ChainRewriter, LLMRewriter, StaticFallbackRewriter, TemplateRewriter


def build_checker(kind: str, policy: Policy, cache_dir: str | None = None) -> Checker:
    load_env()
    if kind == "heuristic":
        chk: Checker = HeuristicChecker()
    elif kind == "openai":
        cfg = checker_config()
        if not cfg.usable:
            raise SystemExit("CHECKER_API_KEY is not set (see .env.example). Use --checker heuristic for offline mode.")
        chk = OpenAICompatChecker(cfg.base_url, cfg.api_key, cfg.model, cfg.extra)
    else:
        raise SystemExit(f"unknown checker: {kind}")
    return CachedChecker(chk, cache_dir, policy.policy_version) if cache_dir else chk


def build_rewriter(kind: str) -> ChainRewriter:
    load_env()
    chain = [TemplateRewriter()]
    if kind == "openai":
        cfg = checker_config()
        if cfg.usable:
            chain.append(LLMRewriter(cfg.base_url, cfg.api_key, cfg.model, cfg.extra))
    chain.append(StaticFallbackRewriter())
    return ChainRewriter(*chain)


def build_agent(kind: str, unsafe: bool):
    load_env()
    if kind == "demo":
        return DemoAgent(unsafe=unsafe)
    if kind == "openai":
        cfg = agent_config()
        if not cfg.usable:
            raise SystemExit("AGENT_API_KEY is not set (see .env.example). Use --agent demo for canned offline replies.")
        return OpenAICompatAgent(cfg.base_url, cfg.api_key, cfg.model, unsafe=unsafe)
    raise SystemExit(f"unknown agent: {kind}")
