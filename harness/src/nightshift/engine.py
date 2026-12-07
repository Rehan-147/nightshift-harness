"""The repair engine: runs one incident through every stage, with the state machine as the spine.

    RECEIVED -> (gatekeeper) -> QUEUED -> INVESTIGATING -> ROOT_CAUSE_IDENTIFIED
      -> REPRODUCING -> REPRODUCED -> PATCHING -> VERIFYING -> JUDGING -> ready to publish
    with honest exits at every step: NOT_ACTIONABLE, DIAGNOSIS_ONLY,
    REQUIRES_HUMAN_REVIEW, FAILED.

Model judgment is used for: triage, investigation, writing the reproduction
test, writing the fix, and an independent review. Code decides: whether the
reproduction really fails for the production reason, whether verification
passed, whether anything regressed, what may be changed, and when to stop.
Publishing (branch, PR) and rollback are Stage 7; this engine stops at
"ready to publish".
"""

from __future__ import annotations

import contextlib
import difflib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from nightshift.budget import BudgetExceeded, BudgetGovernor, BudgetLimits
from nightshift.capabilities import RepoProfile, build_profile
from nightshift.journal import Journal
from nightshift.llm.base import ErrorKind, LLMClient
from nightshift.loop import StageResult, run_stage, run_structured
from nightshift.policy import REPRO_TEST_DIR, PolicyViolation, Stage, check_command
from nightshift.redaction import Redactor
from nightshift.sandbox.base import Sandbox, SandboxError, SandboxProvider, SandboxSpec
from nightshift.stages import (
    FIX_SYSTEM,
    GATEKEEPER_SCHEMA,
    GATEKEEPER_SYSTEM,
    INVESTIGATE_SYSTEM,
    JUDGE_SCHEMA,
    JUDGE_SYSTEM,
    READ_TOOLS,
    REPORT_FIX,
    REPORT_REPRODUCTION,
    REPORT_ROOT_CAUSE,
    REPRODUCE_SYSTEM,
    RUN_COMMAND,
    WRITE_FILE,
    build_case_file,
    failure_matches_incident,
)
from nightshift.states import RepairState as S
from nightshift.states import transition
from nightshift.tools import SandboxTools
from nightshift.workspace import prepare_workspace
from nightshift.zoo.scenario import (
    OUTCOME_DIAGNOSIS_ONLY,
    OUTCOME_NOT_ACTIONABLE,
    OUTCOME_PROVEN_FIX,
    AgentOutput,
    AgentView,
)

VERIFY_TIMEOUT_S = 600


@dataclass(frozen=True)
class EngineConfig:
    gatekeeper_model: str = "claude-haiku-5-5"
    investigator_model: str = "claude-opus-5-5"
    reproducer_model: str = "claude-opus-5-5"
    fixer_model: str = "claude-opus-5-5"
    judge_model: str = "claude-sonnet-5-5"
    gatekeeper_effort: str = "low"
    investigate_effort: str = "high"
    reproduce_effort: str = "high"
    fix_effort: str = "high"
    judge_effort: str = "medium"
    limits: BudgetLimits = field(default_factory=lambda: BudgetLimits(max_usd=4.00))
    image: str = "nightshift/node22:dev"
    max_turns: int = 30
    repro_attempts: int = 2


@dataclass
class CommandCheck:
    command: str
    passed: bool
    output_tail: str = ""


@dataclass
class RepairResult:
    state: S
    output: AgentOutput
    journal: Journal
    budget: BudgetGovernor
    error: ErrorKind | None = None
    root_cause: dict[str, Any] | None = None
    judge: dict[str, Any] | None = None
    baseline: list[CommandCheck] = field(default_factory=list)
    verification: list[CommandCheck] = field(default_factory=list)
    ready_to_publish: bool = False


class _Stop(Exception):
    """Internal: end the run in `state` with `outcome`."""

    def __init__(self, state: S, outcome: str, error: ErrorKind | None = None, note: str = "") -> None:
        super().__init__(note)
        self.state, self.outcome, self.error, self.note = state, outcome, error, note


class RepairEngine:
    def __init__(self, llm: LLMClient, provider: SandboxProvider, config: EngineConfig | None = None) -> None:
        self.llm = llm
        self.provider = provider
        self.config = config or EngineConfig()

    # ---- helpers -------------------------------------------------------------------

    def _move(self, run: _Run, target: S) -> None:
        run.state = transition(run.state, target)
        run.journal.record("state", state=str(run.state))

    def _stage_failed(self, run: _Run, res: StageResult, stage: str) -> _Stop:
        if run.state is S.RECEIVED:  # nothing started yet: the only honest exit is FAILED
            return _Stop(S.FAILED, OUTCOME_DIAGNOSIS_ONLY, res.error, f"{stage}: {res.detail}")
        if res.error is ErrorKind.BUDGET_EXCEEDED:
            outcome_state = S.DIAGNOSIS_ONLY if run.root_cause else S.REQUIRES_HUMAN_REVIEW
            return _Stop(outcome_state, OUTCOME_DIAGNOSIS_ONLY, res.error, f"{stage}: {res.detail}")
        if res.error in (
            ErrorKind.MODEL_AUTH,
            ErrorKind.MODEL_BAD_REQUEST,
            ErrorKind.MODEL_CONNECTION,
            ErrorKind.MODEL_PROVIDER_ERROR,
            ErrorKind.MODEL_RATE_LIMITED,
            ErrorKind.MODEL_OUT_OF_CREDITS,
        ):
            return _Stop(S.FAILED, OUTCOME_DIAGNOSIS_ONLY, res.error, f"{stage}: {res.detail}")
        return _Stop(S.REQUIRES_HUMAN_REVIEW, OUTCOME_DIAGNOSIS_ONLY, res.error, f"{stage}: {res.detail}")

    def _finished(self, run: _Run, res: StageResult, stage: str) -> dict[str, Any]:
        """The stage's reported result, or stop the run honestly if the stage didn't finish."""
        if not res.ok or res.finish is None:
            raise self._stage_failed(run, res, stage)
        return res.finish

    def _run_checks(self, sandbox: Sandbox, profile: RepoProfile) -> list[CommandCheck]:
        checks = []
        for cmd in profile.verification_commands():
            argv = check_command(Stage.VERIFY, cmd)
            res = sandbox.exec(argv, timeout_s=VERIFY_TIMEOUT_S)
            checks.append(CommandCheck(cmd, res.ok, (res.stdout + res.stderr)[-1500:]))
        return checks

    def _run_test_file(self, sandbox: Sandbox, profile: RepoProfile, path: str) -> tuple[bool, str]:
        runner = profile.test_runner or "vitest"
        argv = (
            ["npx", "vitest", "run", f"{sandbox.spec.workdir}/{path}"]
            if runner == "vitest"
            else ["npx", "jest", f"{sandbox.spec.workdir}/{path}"]
        )
        res = sandbox.exec(argv, timeout_s=VERIFY_TIMEOUT_S)
        return res.ok, res.stdout + res.stderr

    # ---- main ----------------------------------------------------------------------

    def run(self, view: AgentView, *, job_id: str) -> RepairResult:
        run = _Run(job_id, self.config)
        try:
            try:
                outcome = self._run(run, view, lambda sb: setattr(run, "sandbox", sb))
            except (SandboxError, PolicyViolation) as exc:
                stop = _Stop(S.FAILED, OUTCOME_DIAGNOSIS_ONLY, ErrorKind.SANDBOX_ERROR, str(exc)[:300])
                outcome = self._apply_stop(run, stop)
            except _Stop as stop:
                outcome = self._apply_stop(run, stop)
            # Read the changed files out BEFORE the sandbox is destroyed.
            return run.result(outcome)
        finally:
            if run.sandbox is not None:
                run.sandbox.terminate()

    def _apply_stop(self, run: _Run, stop: _Stop) -> str:
        if run.state is not stop.state:
            try:
                self._move(run, stop.state)
            except Exception:  # an illegal transition here is a bug; record it rather than hide it
                run.journal.record("state_forced", from_state=str(run.state), to_state=str(stop.state))
                run.state = stop.state
        run.error = stop.error
        run.journal.record("stop", state=str(stop.state), error=stop.error, note=stop.note)
        return stop.outcome

    def _run(self, run: _Run, view: AgentView, keep_sandbox: Callable[[Sandbox], None]) -> str:
        cfg = self.config
        j, budget, redactor = run.journal, run.budget, run.redactor
        files = view.repo_files
        if "package.json" not in files:
            raise _Stop(S.FAILED, OUTCOME_DIAGNOSIS_ONLY, None, "no package.json: unsupported repo")
        profile = build_profile(files["package.json"].decode("utf-8", errors="replace"), files)
        case = build_case_file(view.incident, list(files), profile, redactor)

        # ---- gatekeeper (cheap triage; fails open to investigation)
        with j.phase("gatekeeper"):
            gate = run_structured(
                llm=self.llm,
                stage_name="gatekeeper",
                model=cfg.gatekeeper_model,
                effort=cfg.gatekeeper_effort,
                system=GATEKEEPER_SYSTEM,
                brief=case,
                schema=GATEKEEPER_SCHEMA,
                budget=budget,
                journal=j,
            )
        if gate.error in (
            ErrorKind.MODEL_AUTH,
            ErrorKind.MODEL_BAD_REQUEST,
            ErrorKind.BUDGET_EXCEEDED,
            ErrorKind.MODEL_OUT_OF_CREDITS,
        ):
            # Every later call would fail the same way: stop before creating a sandbox.
            raise self._stage_failed(run, gate, "gatekeeper")
        if gate.ok and gate.finish and gate.finish.get("decision") == "ignore":
            run.root_cause = {"explanation": gate.finish.get("reason", ""), "root_cause_file": ""}
            raise _Stop(S.NOT_ACTIONABLE, OUTCOME_NOT_ACTIONABLE, None, "gatekeeper: ignore")
        self._move(run, S.QUEUED)

        # ---- workspace
        with j.phase("workspace"):
            try:
                sandbox = prepare_workspace(
                    self.provider, SandboxSpec(job_id=run.job_id, image=cfg.image), files, profile
                )
            except SandboxError as exc:
                raise _Stop(S.FAILED, OUTCOME_DIAGNOSIS_ONLY, ErrorKind.INSTALL_FAILED, str(exc)) from exc
            keep_sandbox(sandbox)
            run.baseline = self._run_checks(sandbox, profile)
            j.record("baseline", checks={c.command: c.passed for c in run.baseline})

        # ---- investigate
        self._move(run, S.INVESTIGATING)
        with j.phase("investigate"):
            inv = run_stage(
                llm=self.llm,
                stage_name="investigate",
                model=cfg.investigator_model,
                effort=cfg.investigate_effort,
                system=INVESTIGATE_SYSTEM,
                brief=case,
                tools=SandboxTools(sandbox, Stage.INVESTIGATE, budget, redactor),
                tool_specs=READ_TOOLS,
                finish=REPORT_ROOT_CAUSE,
                budget=budget,
                journal=j,
                max_turns=cfg.max_turns,
            )
        rc = self._finished(run, inv, "investigate")
        run.root_cause = rc
        if not rc.get("fixable_in_code") or not rc.get("root_cause_file"):
            raise _Stop(S.DIAGNOSIS_ONLY, OUTCOME_DIAGNOSIS_ONLY, None, "no code fix needed or possible")
        self._move(run, S.ROOT_CAUSE_IDENTIFIED)
        rc_text = (
            f"Investigation result (from an earlier stage):\n"
            f"- file: {rc['root_cause_file']}\n- symbol: {rc.get('root_cause_symbol')}\n"
            f"- explanation: {rc.get('explanation')}"
        )

        # ---- reproduce (model writes the test; code confirms it fails for the production reason)
        if profile.test_runner is None:
            raise _Stop(
                S.DIAGNOSIS_ONLY,
                OUTCOME_DIAGNOSIS_ONLY,
                ErrorKind.REPRO_NOT_CONFIRMED,
                "no test runner in this repo, so the bug can't be reproduced with a test",
            )
        self._move(run, S.REPRODUCING)
        repro_tools = SandboxTools(sandbox, Stage.REPRODUCE, budget, redactor)
        feedback = ""
        repro_path = ""
        with j.phase("reproduce"):
            for attempt in range(1, cfg.repro_attempts + 1):
                rep = run_stage(
                    llm=self.llm,
                    stage_name="reproduce",
                    model=cfg.reproducer_model,
                    effort=cfg.reproduce_effort,
                    system=REPRODUCE_SYSTEM,
                    brief=f"{case}\n\n{rc_text}{feedback}",
                    tools=repro_tools,
                    tool_specs=[*READ_TOOLS, WRITE_FILE, RUN_COMMAND],
                    finish=REPORT_REPRODUCTION,
                    budget=budget,
                    journal=j,
                    max_turns=cfg.max_turns,
                )
                reported = self._finished(run, rep, "reproduce")
                repro_path = str(reported.get("test_file", "")).replace("\\", "/").removeprefix("./")
                if not repro_path.startswith(REPRO_TEST_DIR + "/") or repro_path not in repro_tools.changes.files:
                    feedback = (
                        f"\n\nPrevious attempt: the reported test file '{repro_path}' "
                        f"was not written by you under {REPRO_TEST_DIR}/."
                    )
                    continue
                passed, output = self._run_test_file(sandbox, profile, repro_path)
                matches = (not passed) and failure_matches_incident(view.incident, output)
                j.record("repro_check", attempt=attempt, test_failed=not passed, matches_incident=matches)
                if matches:
                    break
                feedback = (
                    "\n\nPrevious attempt: the test "
                    + (
                        "passed, so it does not reproduce the bug."
                        if passed
                        else "failed, but not with the production error."
                    )
                    + f" Test output tail:\n{redactor.text(output[-1200:])}"
                )
            else:
                raise _Stop(
                    S.DIAGNOSIS_ONLY,
                    OUTCOME_DIAGNOSIS_ONLY,
                    ErrorKind.REPRO_NOT_CONFIRMED,
                    "could not write a test that fails for the production reason",
                )
        run.repro_path = repro_path
        self._move(run, S.REPRODUCED)
        repro_content = sandbox.read_file(repro_path)

        # ---- patch / verify / judge loop (bounded by max_patch_attempts)
        fix_tools = SandboxTools(sandbox, Stage.FIX, budget, redactor)
        run.fix_tools = fix_tools
        feedback = ""
        while True:
            try:
                budget.start_patch_attempt()
            except BudgetExceeded as exc:
                raise _Stop(S.DIAGNOSIS_ONLY, OUTCOME_DIAGNOSIS_ONLY, ErrorKind.BUDGET_EXCEEDED, exc.reason) from exc
            self._move(run, S.PATCHING)
            with j.phase("fix"):
                fix = run_stage(
                    llm=self.llm,
                    stage_name="fix",
                    model=cfg.fixer_model,
                    effort=cfg.fix_effort,
                    system=FIX_SYSTEM,
                    brief=(
                        f"{case}\n\n{rc_text}\n\nReproduction test `{repro_path}` (currently failing):\n"
                        f"<untrusted_test>\n{repro_content}\n</untrusted_test>{feedback}"
                    ),
                    tools=fix_tools,
                    tool_specs=[*READ_TOOLS, WRITE_FILE, RUN_COMMAND],
                    finish=REPORT_FIX,
                    budget=budget,
                    journal=j,
                    max_turns=cfg.max_turns,
                )
            if not fix.ok:
                raise self._stage_failed(run, fix, "fix")
            if not fix_tools.changes.files:
                feedback = "\n\nPrevious attempt reported a fix but changed no files."
                self._move(run, S.VERIFYING)
                self._move(run, S.VERIFICATION_FAILED)
                continue

            # ---- verify (code only)
            self._move(run, S.VERIFYING)
            with j.phase("verify"):
                repro_ok, repro_out = self._run_test_file(sandbox, profile, repro_path)
                run.verification = self._run_checks(sandbox, profile)
            base = {c.command: c.passed for c in run.baseline}
            regressions = [c for c in run.verification if base.get(c.command) and not c.passed]
            j.record("verify", repro_passed=repro_ok, regressions=[c.command for c in regressions])
            if not repro_ok or regressions:
                self._move(run, S.VERIFICATION_FAILED)
                problems = []
                if not repro_ok:
                    problems.append(f"The reproduction test still fails:\n{redactor.text(repro_out[-1000:])}")
                for c in regressions:
                    problems.append(
                        f"`{c.command}` passed before your change and fails now:\n{redactor.text(c.output_tail[-800:])}"
                    )
                feedback = "\n\nPrevious attempt did not pass verification.\n" + "\n\n".join(problems)
                continue

            # ---- judge (fresh context, different model, no tools)
            self._move(run, S.JUDGING)
            diff = self._diff(view, sandbox, sorted(fix_tools.changes.files))
            checks = ", ".join(f"{c.command}={'pass' if c.passed else 'fail'}" for c in run.verification) or "none"
            with j.phase("judge"):
                judge = run_structured(
                    llm=self.llm,
                    stage_name="judge",
                    model=cfg.judge_model,
                    effort=cfg.judge_effort,
                    system=JUDGE_SYSTEM,
                    schema=JUDGE_SCHEMA,
                    budget=budget,
                    journal=j,
                    brief=(
                        f"{rc_text}\n\nVerification: reproduction test now passes; checks: {checks}.\n\n"
                        f"Proposed change:\n<untrusted_diff>\n{diff}\n</untrusted_diff>"
                    ),
                )
            verdict = self._finished(run, judge, "judge")
            run.judge = verdict
            approved = (
                verdict.get("verdict") == "approve"
                and verdict.get("addresses_root_cause")
                and not verdict.get("weakens_checks")
            )
            j.record("judge", approved=bool(approved), reasons=verdict.get("reasons", []))
            if approved:
                run.ready_to_publish = True
                return OUTCOME_PROVEN_FIX
            feedback = "\n\nAn independent reviewer rejected the previous change:\n- " + "\n- ".join(
                verdict.get("reasons", []) or ["no reason given"]
            )

    def _diff(self, view: AgentView, sandbox: Sandbox, paths: list[str]) -> str:
        chunks: list[str] = []
        for p in paths:
            before = view.repo_files.get(p, b"").decode("utf-8", errors="replace").splitlines(keepends=True)
            after = sandbox.read_file(p).splitlines(keepends=True)
            chunks.extend(difflib.unified_diff(before, after, fromfile=f"a/{p}", tofile=f"b/{p}"))
        return "".join(chunks)[:20_000]


class _Run:
    """Mutable state for one repair run."""

    def __init__(self, job_id: str, cfg: EngineConfig) -> None:
        self.job_id = job_id
        self.journal = Journal(job_id)
        self.budget = BudgetGovernor(limits=cfg.limits)
        self.redactor = Redactor()
        self.state: S = S.RECEIVED
        self.root_cause: dict[str, Any] | None = None
        self.judge: dict[str, Any] | None = None
        self.baseline: list[CommandCheck] = []
        self.verification: list[CommandCheck] = []
        self.ready_to_publish = False
        self.error: ErrorKind | None = None
        self.sandbox: Sandbox | None = None
        self.repro_path = ""
        self.fix_tools: SandboxTools | None = None

    def result(self, outcome: str) -> RepairResult:
        rc = self.root_cause or {}
        changed: dict[str, str] = {}
        if outcome == OUTCOME_PROVEN_FIX and self.sandbox is not None and self.fix_tools is not None:
            for p in sorted(self.fix_tools.changes.files | {self.repro_path}):
                with contextlib.suppress(SandboxError):  # a missing file simply isn't reported
                    changed[p] = self.sandbox.read_file(p)
        output = AgentOutput(
            outcome=outcome,
            root_cause_file=(rc.get("root_cause_file") or None) if outcome != OUTCOME_NOT_ACTIONABLE else None,
            root_cause_symbol=rc.get("root_cause_symbol") or None,
            explanation=str(rc.get("explanation", "")),
            changed_files=changed,
            cost_usd=round(self.budget.spent_usd, 4),
        )
        return RepairResult(
            state=self.state,
            output=output,
            journal=self.journal,
            budget=self.budget,
            error=self.error,
            root_cause=self.root_cause,
            judge=self.judge,
            baseline=self.baseline,
            verification=self.verification,
            ready_to_publish=self.ready_to_publish,
        )
