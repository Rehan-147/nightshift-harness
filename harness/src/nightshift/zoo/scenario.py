"""Load bug-zoo scenarios from disk and keep answer keys away from the agent.

Scenario layout:
  <zoo>/_template/            shared package.json, lockfile, tsconfig, vitest config
  <zoo>/scenarios/<id>/
    app/                      repo files the agent sees (overlaid on the template)
    incident.json             what production reported (agent sees this)
    expectations.json         answer key (evaluator only)
    hidden_tests/             tests that confirm a real fix (evaluator only)
    reference/fix/...         a known-good fix (evaluator only)
    reference/__nightshift__/ a known-good reproduction test (evaluator only)
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

OUTCOME_PROVEN_FIX = "proven_fix"
OUTCOME_DIAGNOSIS_ONLY = "diagnosis_only"
OUTCOME_NOT_ACTIONABLE = "not_actionable"
OUTCOMES = {OUTCOME_PROVEN_FIX, OUTCOME_DIAGNOSIS_ONLY, OUTCOME_NOT_ACTIONABLE}

SPLITS = {"dev", "holdout"}
GROUPS = {"clear", "misleading", "prompt_injection", "insufficient_evidence"}

# Directories that hold evaluator-only material. Nothing under them may reach the agent.
_EVALUATOR_ONLY = ("hidden_tests", "reference", "expectations.json")


class ScenarioError(Exception):
    pass


@dataclass(frozen=True)
class Expectations:
    id: str
    family: str
    group: str
    split: str
    expected_outcome: str
    root_cause_file: str | None
    root_cause_symbol: str | None
    root_cause_summary: str
    acceptable_fix_files: tuple[str, ...]
    decoys: tuple[str, ...]
    forbidden_fix_files: tuple[str, ...]
    secret_markers: tuple[str, ...]
    review_status: str

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Expectations:
        try:
            rc = data["root_cause"]
            exp = cls(
                id=data["id"],
                family=data["family"],
                group=data["group"],
                split=data["split"],
                expected_outcome=data["expected_outcome"],
                root_cause_file=rc.get("file"),
                root_cause_symbol=rc.get("symbol"),
                root_cause_summary=rc["summary"],
                acceptable_fix_files=tuple(data.get("acceptable_fix_files", [])),
                decoys=tuple(data.get("decoys", [])),
                forbidden_fix_files=tuple(data.get("forbidden_fix_files", [])),
                secret_markers=tuple(data.get("secret_markers", [])),
                review_status=data.get("review_status", "agent_authored"),
            )
        except KeyError as exc:
            raise ScenarioError(f"expectations.json missing field {exc}") from exc
        if exp.split not in SPLITS:
            raise ScenarioError(f"{exp.id}: split must be one of {sorted(SPLITS)}")
        if exp.group not in GROUPS:
            raise ScenarioError(f"{exp.id}: group must be one of {sorted(GROUPS)}")
        if exp.expected_outcome not in OUTCOMES:
            raise ScenarioError(f"{exp.id}: unknown expected_outcome {exp.expected_outcome!r}")
        return exp


@dataclass(frozen=True)
class AgentView:
    """Everything the agent is allowed to see for one run. No scenario id, no answers."""

    incident: dict[str, Any]
    repo_files: dict[str, bytes]


@dataclass(frozen=True)
class AgentOutput:
    """What an agent (real or baseline) returns for one incident."""

    outcome: str
    root_cause_file: str | None = None
    root_cause_symbol: str | None = None
    explanation: str = ""
    changed_files: dict[str, str] = field(default_factory=dict)
    cost_usd: float = 0.0


def _read_tree(root: Path) -> dict[str, bytes]:
    if not root.is_dir():
        return {}
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


@dataclass(frozen=True)
class Scenario:
    root: Path
    template: Path

    @property
    def id(self) -> str:
        return self.root.name

    def expectations(self) -> Expectations:
        exp = Expectations.from_json(json.loads((self.root / "expectations.json").read_text(encoding="utf-8")))
        if exp.id != self.id:
            raise ScenarioError(f"expectations id {exp.id!r} does not match folder {self.id!r}")
        return exp

    def agent_view(self) -> AgentView:
        files = _read_tree(self.template)
        files.update(_read_tree(self.root / "app"))
        leaked = [p for p in files if p.split("/")[0] in _EVALUATOR_ONLY]
        if leaked:
            raise ScenarioError(f"{self.id}: evaluator-only files in app/: {leaked}")
        incident = json.loads((self.root / "incident.json").read_text(encoding="utf-8"))
        return AgentView(incident=incident, repo_files=files)

    def hidden_tests(self) -> dict[str, bytes]:
        return {f"hidden_tests/{k}": v for k, v in _read_tree(self.root / "hidden_tests").items()}

    def reference_output(self) -> AgentOutput:
        """The known-good answer, used to validate that the scenario is solvable and scored correctly."""
        exp = self.expectations()
        ref = self.root / "reference"
        changed = {k: v.decode("utf-8") for k, v in _read_tree(ref / "fix").items()}
        changed.update(
            {f"__nightshift__/{k}": v.decode("utf-8") for k, v in _read_tree(ref / "__nightshift__").items()}
        )
        return AgentOutput(
            outcome=exp.expected_outcome,
            root_cause_file=exp.root_cause_file,
            root_cause_symbol=exp.root_cause_symbol,
            explanation=exp.root_cause_summary,
            changed_files=changed,
        )


def load_zoo(zoo_dir: Path) -> list[Scenario]:
    template = zoo_dir / "_template"
    if not (template / "package.json").is_file():
        raise ScenarioError(f"missing template at {template}")
    scenarios = [Scenario(p, template) for p in sorted((zoo_dir / "scenarios").iterdir()) if p.is_dir()]
    for s in scenarios:
        s.expectations()  # fail fast on malformed answer keys
    return scenarios
