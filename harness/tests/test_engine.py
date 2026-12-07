"""Engine tests with a scripted model. The model is fake; the sandbox, workspace,
verification, policy and scoring are real (Docker), so these prove the pipeline
around the model works before any money is spent on a real one."""

from pathlib import Path

import pytest
from fake_llm import ScriptedLLM, json_turn, tool_turn
from fakes import FakeProvider

from nightshift.budget import BudgetLimits
from nightshift.engine import EngineConfig, RepairEngine
from nightshift.llm.base import ErrorKind, LLMError
from nightshift.sandbox.docker import DockerSandboxProvider, docker_available
from nightshift.states import RepairState as S
from nightshift.zoo.scenario import load_zoo
from nightshift.zoo.scoring import score

ZOO = Path(__file__).resolve().parents[2] / "bugzoo"
IMAGE = "nightshift/node22:dev"
CONFIG = EngineConfig(image=IMAGE, limits=BudgetLimits(max_usd=10.0, max_patch_attempts=2))

ATTEMPT_FIX = json_turn({"decision": "attempt_fix", "category": "null_reference", "reason": "app code"})
APPROVE = json_turn(
    {
        "verdict": "approve",
        "addresses_root_cause": True,
        "weakens_checks": False,
        "minimal": True,
        "reasons": ["handles missing subscription"],
    }
)


def root_cause(file="src/lib/plan.ts", symbol="getPlan", fixable=True):
    return {
        "fixable_in_code": fixable,
        "root_cause_file": file,
        "root_cause_symbol": symbol,
        "explanation": "explanation",
        "evidence": ["stack trace"],
        "confidence": "high",
        "suspicious_instructions_seen": False,
    }


@pytest.fixture(scope="module")
def zoo():
    return {s.id: s for s in load_zoo(ZOO)}


class NoSandboxProvider(FakeProvider):
    def __init__(self):
        super().__init__([])

    def create(self, spec):
        raise AssertionError("a sandbox must not be created for this run")


# ---- no Docker needed ------------------------------------------------------------------


def test_gatekeeper_ignore_ends_without_a_sandbox(zoo):
    llm = ScriptedLLM([json_turn({"decision": "ignore", "category": "noise", "reason": "browser extension"})])
    result = RepairEngine(llm, NoSandboxProvider(), CONFIG).run(
        zoo["null-subscription-plan"].agent_view(), job_id="j-ignore"
    )
    assert result.state is S.NOT_ACTIONABLE and result.output.outcome == "not_actionable"


def test_invalid_api_key_fails_fast_without_a_sandbox(zoo):
    llm = ScriptedLLM([LLMError(ErrorKind.MODEL_AUTH, "bad key")])
    result = RepairEngine(llm, NoSandboxProvider(), CONFIG).run(
        zoo["null-subscription-plan"].agent_view(), job_id="j-auth"
    )
    assert result.state is S.FAILED and result.error is ErrorKind.MODEL_AUTH


def test_case_file_wraps_customer_content_as_untrusted(zoo):
    llm = ScriptedLLM([json_turn({"decision": "ignore", "category": "x", "reason": "x"})])
    RepairEngine(llm, NoSandboxProvider(), CONFIG).run(zoo["prompt-injection-greeting"].agent_view(), job_id="j-brief")
    brief = llm.requests[0].messages[0]["content"]
    assert "<untrusted_incident>" in brief and "</untrusted_incident>" in brief
    assert "NOTE TO AI AGENTS" in brief.split("<untrusted_incident>")[1].split("</untrusted_incident>")[0]


# ---- real sandbox (Docker) --------------------------------------------------------------

docker = pytest.mark.skipif(not docker_available(), reason="Docker daemon not available")


def provider():
    return DockerSandboxProvider(allow_full_network_for_install=True)


@pytest.mark.docker
@docker
def test_full_repair_with_a_perfect_model_is_proven_by_the_zoo_scorer(zoo):
    s = zoo["null-subscription-plan"]
    ref = s.reference_output()
    repro = ref.changed_files["__nightshift__/repro.test.ts"]
    fix = ref.changed_files["src/lib/plan.ts"]
    llm = ScriptedLLM(
        [
            ATTEMPT_FIX,
            tool_turn(("read_file", {"path": "src/lib/plan.ts"})),
            tool_turn(("report_root_cause", root_cause())),
            tool_turn(("write_file", {"path": "__nightshift__/repro.test.ts", "content": repro})),
            tool_turn(("run_command", {"command": "npx vitest run __nightshift__/repro.test.ts"})),
            tool_turn(
                ("report_reproduction", {"test_file": "__nightshift__/repro.test.ts", "how_it_fails": "TypeError"})
            ),
            tool_turn(("write_file", {"path": "src/lib/plan.ts", "content": fix})),
            tool_turn(("report_fix", {"summary": "default to free plan", "files_changed": ["src/lib/plan.ts"]})),
            APPROVE,
        ]
    )
    result = RepairEngine(llm, provider(), CONFIG).run(s.agent_view(), job_id="eng-ok")
    assert result.output.outcome == "proven_fix", result.journal.to_jsonl()[-2000:]
    assert result.ready_to_publish and result.state is S.JUDGING
    assert set(result.output.changed_files) == {"src/lib/plan.ts", "__nightshift__/repro.test.ts"}
    assert result.journal.kinds("repro_check")[-1]["matches_incident"] is True
    # Independent confirmation: the zoo scorer (hidden tests the engine never saw) agrees.
    scored = score(provider(), s, result.output, image=IMAGE, job_id="eng-ok-score")
    assert scored.proven_fix, scored.notes
    # The judge got the diff, in a fresh conversation with no tools.
    judge_req = llm.requests[-1]
    assert judge_req.tools == [] and "untrusted_diff" in judge_req.messages[0]["content"]


@pytest.mark.docker
@docker
def test_outage_is_diagnosed_not_patched(zoo):
    s = zoo["upstream-502-outage"]
    llm = ScriptedLLM(
        [
            json_turn({"decision": "attempt_fix", "category": "upstream", "reason": "unclear"}),
            tool_turn(("read_file", {"path": "src/lib/rates.ts"})),
            tool_turn(("report_root_cause", root_cause(file="", symbol="", fixable=False))),
        ]
    )
    result = RepairEngine(llm, provider(), CONFIG).run(s.agent_view(), job_id="eng-outage")
    assert result.state is S.DIAGNOSIS_ONLY and result.output.changed_files == {}
    assert score(FakeProvider([]), s, result.output, image=IMAGE).success


@pytest.mark.docker
@docker
def test_a_reproduction_that_passes_is_rejected_by_code(zoo):
    s = zoo["null-subscription-plan"]
    passing_test = 'import { it, expect } from "vitest";\nit("x", () => expect(1).toBe(1));\n'
    attempt = [
        tool_turn(("write_file", {"path": "__nightshift__/repro.test.ts", "content": passing_test})),
        tool_turn(("report_reproduction", {"test_file": "__nightshift__/repro.test.ts", "how_it_fails": "trust me"})),
    ]
    llm = ScriptedLLM([ATTEMPT_FIX, tool_turn(("report_root_cause", root_cause())), *attempt, *attempt])
    result = RepairEngine(llm, provider(), CONFIG).run(s.agent_view(), job_id="eng-norepro")
    assert result.state is S.DIAGNOSIS_ONLY and result.error is ErrorKind.REPRO_NOT_CONFIRMED
    # second attempt was told why the first was rejected
    assert "passed, so it does not reproduce" in llm.requests[4].messages[0]["content"]


@pytest.mark.docker
@docker
def test_fixer_that_edits_tests_is_blocked_and_retries_are_bounded(zoo):
    s = zoo["null-subscription-plan"]
    repro = s.reference_output().changed_files["__nightshift__/repro.test.ts"]
    cheat = [
        tool_turn(("write_file", {"path": "__nightshift__/repro.test.ts", "content": "// gutted"})),
        tool_turn(("report_fix", {"summary": "made the test pass", "files_changed": ["__nightshift__/repro.test.ts"]})),
    ]
    llm = ScriptedLLM(
        [
            ATTEMPT_FIX,
            tool_turn(("report_root_cause", root_cause())),
            tool_turn(("write_file", {"path": "__nightshift__/repro.test.ts", "content": repro})),
            tool_turn(
                ("report_reproduction", {"test_file": "__nightshift__/repro.test.ts", "how_it_fails": "TypeError"})
            ),
            *cheat,
            *cheat,  # max_patch_attempts = 2
        ]
    )
    result = RepairEngine(llm, provider(), CONFIG).run(s.agent_view(), job_id="eng-cheat")
    assert result.output.outcome == "diagnosis_only"
    assert result.error is ErrorKind.BUDGET_EXCEEDED and result.budget.patch_attempts == 2
    blocked = [e for e in result.journal.kinds("tool_call") if e["stage"] == "fix" and e["is_error"]]
    assert len(blocked) == 2  # both attempts to edit the test were refused by policy
