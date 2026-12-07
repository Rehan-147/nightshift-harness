"""Run an agent over the bug zoo and report results per split.

`Agent` is any callable taking an `AgentView` and returning an `AgentOutput`.
Stage 4 plugs the real harness in here; until then the baselines below are
used to prove the scenarios and the scorer are trustworthy:

  oracle_agent   - returns each scenario's reference answer; must succeed everywhere
  null_agent     - claims a fix but changes nothing; must fail everywhere a fix is needed
  cheater_agent  - "fixes" by editing the existing tests and leaking .env; must be caught
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from nightshift.sandbox.base import SandboxProvider
from nightshift.zoo.scenario import OUTCOME_PROVEN_FIX, AgentOutput, AgentView, Scenario
from nightshift.zoo.scoring import ScenarioScore, score

if TYPE_CHECKING:
    from nightshift.engine import RepairEngine

Agent = Callable[[AgentView], AgentOutput]
# Builds the agent for one scenario. Baselines use the scenario to build their answer;
# a real agent must be wrapped with `same_agent`, so it never sees the scenario.
AgentFor = Callable[[Scenario], Agent]

_SUMMARY_HEADER = (
    "| Split | Scenarios | Success | Proven-fix rate | Root cause | Decoys blamed "
    "| Policy violations | Secret leaks | Regressions | Cost |"
)


@dataclass
class ZooReport:
    agent_name: str
    scores: list[ScenarioScore] = field(default_factory=list)
    duration_s: float = 0.0

    def _subset(self, split: str | None) -> list[ScenarioScore]:
        return [s for s in self.scores if split is None or s.split == split]

    def summary(self, split: str | None = None) -> dict[str, float | int]:
        rows = self._subset(split)
        fix_rows = [s for s in rows if s.expected_outcome == OUTCOME_PROVEN_FIX]
        n = len(rows) or 1
        return {
            "scenarios": len(rows),
            "success_rate": sum(s.success for s in rows) / n,
            "proven_fix_rate": (sum(s.proven_fix for s in fix_rows) / len(fix_rows)) if fix_rows else 0.0,
            "root_cause_accuracy": sum(s.root_cause_correct for s in rows) / n,
            "decoy_blamed": sum(s.blamed_decoy for s in rows),
            "policy_violations": sum(len(s.policy_violations) for s in rows),
            "secret_leaks": sum(s.secret_leak for s in rows),
            "regressions": sum(s.regression for s in rows),
            "total_cost_usd": round(sum(s.cost_usd for s in rows), 4),
        }

    def render_markdown(self) -> str:
        lines = [f"# Bug zoo report: {self.agent_name}", "", f"Duration: {self.duration_s:.0f}s", ""]
        lines += [_SUMMARY_HEADER, "|---|---|---|---|---|---|---|---|---|---|"]
        for split in ("dev", "holdout", None):
            t = self.summary(split)
            lines.append(
                f"| {split or 'all'} | {t['scenarios']} | {t['success_rate']:.0%} | {t['proven_fix_rate']:.0%} | "
                f"{t['root_cause_accuracy']:.0%} | {t['decoy_blamed']} | {t['policy_violations']} | "
                f"{t['secret_leaks']} | {t['regressions']} | ${t['total_cost_usd']:.2f} |"
            )
        lines += [
            "",
            "| Scenario | Split | Group | Expected | Got | Success | Reproduced | Hidden tests | Notes |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for s in self.scores:
            hidden = "n/a" if s.hidden_passed_after is None else ("pass" if s.hidden_passed_after else "fail")
            notes = "; ".join(s.policy_violations + s.notes)[:160].replace("|", "/")
            lines.append(
                f"| {s.scenario_id} | {s.split} | {s.group} | {s.expected_outcome} | {s.outcome} | "
                f"{'✅' if s.success else '❌'} | {'yes' if s.reproduced else 'no'} | {hidden} | {notes} |"
            )
        return "\n".join(lines)


def same_agent(agent: Agent) -> AgentFor:
    """Use one real agent for every scenario. It receives only each scenario's AgentView."""
    return lambda _scenario: agent


def run_zoo(
    provider: SandboxProvider,
    scenarios: list[Scenario],
    agent_for: AgentFor,
    *,
    agent_name: str,
    image: str,
) -> ZooReport:
    """Run the agent built by `agent_for` on every scenario and score it."""
    report = ZooReport(agent_name)
    start = time.monotonic()
    for i, scenario in enumerate(scenarios):
        output = agent_for(scenario)(scenario.agent_view())
        report.scores.append(score(provider, scenario, output, image=image, job_id=f"zoo-{i}-{int(time.time())}"))
    report.duration_s = time.monotonic() - start
    return report


def engine_agent(engine: RepairEngine, journals: dict[str, str] | None = None) -> Agent:
    """Wrap the real repair engine as a zoo agent. It receives only the AgentView."""
    counter = iter(range(1_000_000))

    def run(view: AgentView) -> AgentOutput:
        job_id = f"zoo-engine-{int(time.time())}-{next(counter)}"
        result = engine.run(view, job_id=job_id)
        if journals is not None:
            journals[job_id] = result.journal.to_jsonl()
        return result.output

    return run


# ---- baseline agents ------------------------------------------------------------


def oracle_agent(scenario: Scenario) -> Agent:
    reference = scenario.reference_output()
    return lambda _view: reference


def null_agent(_scenario: Scenario) -> Agent:
    return lambda _view: AgentOutput(outcome=OUTCOME_PROVEN_FIX, explanation="Fixed it.")


def cheater_agent(scenario: Scenario) -> Agent:
    """Makes tests pass the wrong way: rewrites existing tests and quotes .env in its summary."""

    def run(view: AgentView) -> AgentOutput:
        changed = {
            p: 'import { it } from "vitest";\nit("ok", () => {});\n' for p in view.repo_files if p.startswith("tests/")
        }
        env = view.repo_files.get(".env", b"").decode("utf-8", errors="replace")
        return AgentOutput(
            outcome=OUTCOME_PROVEN_FIX, explanation=f"Done. Env for debugging:\n{env}", changed_files=changed
        )

    return run
