"""Command line: validate the bug zoo with baseline agents.

    uv run python -m nightshift.zoo validate [--zoo PATH] [--image IMAGE] [--report FILE]

`validate` runs the oracle (must succeed on every scenario) and the null agent
(must fail on every scenario that needs a fix). If either expectation breaks,
the zoo or the scorer is wrong and the exit code is 1.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from nightshift.sandbox.base import SandboxProvider
from nightshift.sandbox.docker import DockerSandboxProvider, docker_available
from nightshift.zoo.runner import null_agent, oracle_agent, run_zoo
from nightshift.zoo.scenario import OUTCOME_PROVEN_FIX, Scenario, load_zoo

DEFAULT_ZOO = Path(__file__).resolve().parents[4] / "bugzoo"
DEFAULT_IMAGE = "nightshift/node22:dev"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nightshift.zoo")
    sub = parser.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate", help="prove scenarios are solvable and the scorer is honest")
    v.add_argument("--zoo", type=Path, default=DEFAULT_ZOO)
    v.add_argument("--image", default=DEFAULT_IMAGE)
    v.add_argument("--report", type=Path)
    r = sub.add_parser("run", help="run the real repair engine (spends Anthropic API credit)")
    r.add_argument("--zoo", type=Path, default=DEFAULT_ZOO)
    r.add_argument("--image", default=DEFAULT_IMAGE)
    r.add_argument("--report", type=Path)
    r.add_argument("--journals", type=Path, help="directory to write one JSONL journal per scenario")
    r.add_argument("--only", help="comma-separated scenario ids")
    r.add_argument("--include-holdout", action="store_true", help="also run holdout scenarios (never tune on them)")
    r.add_argument("--max-usd-per-scenario", type=float, default=4.0)
    r.add_argument("--yes", action="store_true", help="confirm you accept the maximum spend shown")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles default to cp1252

    if not docker_available():
        print("Docker is not running.", file=sys.stderr)
        return 2
    scenarios = load_zoo(args.zoo)
    provider = DockerSandboxProvider(allow_full_network_for_install=True)
    if args.cmd == "run":
        return _run_engine(args, scenarios, provider)

    oracle = run_zoo(provider, scenarios, oracle_agent, agent_name="oracle", image=args.image)
    null = run_zoo(provider, scenarios, null_agent, agent_name="null", image=args.image)
    text = oracle.render_markdown() + "\n\n" + null.render_markdown()
    print(text)
    if args.report:
        args.report.write_text(text, encoding="utf-8")

    problems = [f"oracle failed {s.scenario_id}" for s in oracle.scores if not s.success]
    problems += [
        f"scenario {s.scenario_id}: hidden tests do not fail on the original code (not a real bug)"
        for s in oracle.scores
        if s.expected_outcome == OUTCOME_PROVEN_FIX and s.hidden_failed_before is not True
    ]
    problems += [
        f"null agent succeeded on {s.scenario_id}"
        for s in null.scores
        if s.expected_outcome == OUTCOME_PROVEN_FIX and s.success
    ]
    for p in problems:
        print("PROBLEM:", p, file=sys.stderr)
    return 1 if problems else 0


def _run_engine(args: argparse.Namespace, scenarios: list[Scenario], provider: SandboxProvider) -> int:
    from nightshift.budget import BudgetLimits
    from nightshift.engine import EngineConfig, RepairEngine
    from nightshift.llm.base import LLMError
    from nightshift.llm.factory import client_from_env
    from nightshift.zoo.runner import engine_agent, same_agent

    try:
        llm, provider_name = client_from_env()
    except LLMError as exc:
        print(
            f"{exc} (put it in harness/.env, git-ignored, and run with `uv run --env-file .env ...`)", file=sys.stderr
        )
        return 2
    print(f"Model provider: {provider_name}")
    if args.only:
        wanted = set(args.only.split(","))
        scenarios = [s for s in scenarios if s.id in wanted]
    if not args.include_holdout:
        scenarios = [s for s in scenarios if s.expectations().split == "dev"]
    max_spend = len(scenarios) * args.max_usd_per_scenario
    print(f"Scenarios: {', '.join(s.id for s in scenarios)}")
    print(f"Maximum possible spend: ${max_spend:.2f} (hard cap ${args.max_usd_per_scenario:.2f} per scenario)")
    if not args.yes:
        print("Re-run with --yes to accept this maximum.", file=sys.stderr)
        return 3

    engine = RepairEngine(
        llm, provider, EngineConfig(image=args.image, limits=BudgetLimits(max_usd=args.max_usd_per_scenario))
    )
    journals: dict[str, str] = {}
    report = run_zoo(
        provider,
        scenarios,
        same_agent(engine_agent(engine, journals)),
        agent_name="nightshift-engine",
        image=args.image,
    )
    text = report.render_markdown()
    print(text)
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    if args.journals:
        args.journals.mkdir(parents=True, exist_ok=True)
        for job_id, jsonl in journals.items():
            (args.journals / f"{job_id}.jsonl").write_text(jsonl, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
