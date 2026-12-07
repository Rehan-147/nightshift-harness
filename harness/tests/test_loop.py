from fake_llm import ScriptedLLM, json_turn, text_turn, tool_turn
from fakes import FakeSandbox

from nightshift.budget import BudgetGovernor, BudgetLimits, Usage
from nightshift.journal import Journal
from nightshift.llm.base import ErrorKind, LLMError, ModelResponse
from nightshift.loop import STUB, run_stage, run_structured, trim_context
from nightshift.policy import Stage
from nightshift.redaction import Redactor
from nightshift.stages import READ_TOOLS, REPORT_ROOT_CAUSE
from nightshift.tools import SandboxTools

ROOT_CAUSE = {
    "fixable_in_code": True,
    "root_cause_file": "src/a.ts",
    "root_cause_symbol": "f",
    "explanation": "x",
    "evidence": ["y"],
    "confidence": "high",
    "suspicious_instructions_seen": False,
}


def setup(steps, *, stage=Stage.INVESTIGATE, files=None, **limits):
    llm = ScriptedLLM(steps)
    budget = BudgetGovernor(limits=BudgetLimits(**limits))
    sb = FakeSandbox(files=files or {"src/a.ts": "export const f = () => 1;"})
    tools = SandboxTools(sb, stage, budget, Redactor())
    journal = Journal("t")
    return llm, budget, tools, journal, sb


def run(llm, budget, tools, journal, **kw):
    return run_stage(
        llm=llm,
        stage_name="investigate",
        model="claude-opus-5-5",
        effort="high",
        system="sys",
        brief="brief",
        tools=tools,
        tool_specs=READ_TOOLS,
        finish=REPORT_ROOT_CAUSE,
        budget=budget,
        journal=journal,
        **kw,
    )


def test_tools_then_finish():
    llm, budget, tools, journal, _ = setup(
        [
            tool_turn(("read_file", {"path": "src/a.ts"})),
            tool_turn(("report_root_cause", ROOT_CAUSE)),
        ]
    )
    res = run(llm, budget, tools, journal)
    assert res.ok and res.finish == ROOT_CAUSE and res.turns == 2
    # the second request carried the tool result back to the model
    tool_result = llm.requests[1].messages[-1]["content"][0]
    assert tool_result["type"] == "tool_result" and "export const f" in tool_result["content"]
    assert budget.model_calls == 2 and budget.spent_usd > 0
    assert [e["tool"] for e in journal.kinds("tool_call")] == ["read_file"]


def test_finish_tool_and_report_are_offered_with_strict_schemas():
    llm, budget, tools, journal, _ = setup([tool_turn(("report_root_cause", ROOT_CAUSE))])
    run(llm, budget, tools, journal)
    names = [t.name for t in llm.requests[0].tools]
    assert names[-1] == "report_root_cause" and "read_file" in names
    assert all(t.to_api()["strict"] is True for t in llm.requests[0].tools)


def test_policy_violation_is_returned_to_model_and_loop_continues():
    llm, budget, tools, journal, sb = setup(
        [
            tool_turn(("write_file", {"path": "src/a.ts", "content": "hacked"})),
            tool_turn(("report_root_cause", ROOT_CAUSE)),
        ]
    )
    res = run(llm, budget, tools, journal)
    assert res.ok
    err = llm.requests[1].messages[-1]["content"][0]
    assert err["is_error"] is True and "not allowed" in err["content"]
    assert sb.files["src/a.ts"] == "export const f = () => 1;"


def test_multiple_tool_calls_answered_in_one_message():
    llm, budget, tools, journal, _ = setup(
        [
            tool_turn(("read_file", {"path": "src/a.ts"}), ("list_dir", {"path": "."})),
            tool_turn(("report_root_cause", ROOT_CAUSE)),
        ]
    )
    run(llm, budget, tools, journal)
    last = llm.requests[1].messages[-1]
    assert last["role"] == "user" and len(last["content"]) == 2


def test_reminded_then_no_finish():
    llm, budget, tools, journal, _ = setup([text_turn("I think it's fine."), text_turn("Done."), text_turn("Bye.")])
    res = run(llm, budget, tools, journal)
    assert res.error is ErrorKind.NO_FINISH
    assert "report_root_cause" in llm.requests[1].messages[-1]["content"]


def test_reminder_can_recover():
    llm, budget, tools, journal, _ = setup(
        [text_turn("Looks like a null access."), tool_turn(("report_root_cause", ROOT_CAUSE))]
    )
    assert run(llm, budget, tools, journal).ok


def test_stagnation_stops_repeated_identical_calls():
    same = lambda: tool_turn(("read_file", {"path": "src/a.ts"}))
    llm, budget, tools, journal, _ = setup([same(), same(), same(), same()])
    res = run(llm, budget, tools, journal)
    assert res.error is ErrorKind.STAGNATION and res.turns == 3


def test_refusal_ends_stage_with_stable_kind():
    refusal = ModelResponse(
        content=[],
        text="",
        tool_calls=[],
        stop_reason="refusal",
        usage=Usage(10, 0),
        model="fake",
        refusal_category="cyber",
    )
    llm, budget, tools, journal, _ = setup([refusal])
    res = run(llm, budget, tools, journal)
    assert res.error is ErrorKind.MODEL_REFUSED and "cyber" in res.detail


def test_provider_error_kind_propagates():
    llm, budget, tools, journal, _ = setup([LLMError(ErrorKind.MODEL_RATE_LIMITED, "429")])
    assert run(llm, budget, tools, journal).error is ErrorKind.MODEL_RATE_LIMITED


def test_truncated_output_without_tools():
    llm, budget, tools, journal, _ = setup([text_turn("partial...", stop_reason="max_tokens")])
    assert run(llm, budget, tools, journal).error is ErrorKind.OUTPUT_TRUNCATED


def test_budget_stops_the_loop():
    expensive = Usage(input_tokens=1_000_000, output_tokens=0)  # $4 on Opus
    llm, budget, tools, journal, _ = setup(
        [tool_turn(("read_file", {"path": "src/a.ts"}), usage=expensive)] * 5, max_usd=5.0
    )
    res = run(llm, budget, tools, journal)
    assert res.error is ErrorKind.BUDGET_EXCEEDED
    assert budget.model_calls == 2


def test_max_turns():
    turns = [tool_turn(("read_file", {"path": f"src/{i}.ts"})) for i in range(5)]
    llm, budget, tools, journal, _ = setup(turns)
    assert run(llm, budget, tools, journal, max_turns=3).error is ErrorKind.MAX_TURNS


def test_tools_absent_in_stage_return_errors():
    llm = ScriptedLLM([tool_turn(("read_file", {"path": "x"})), tool_turn(("report_root_cause", ROOT_CAUSE))])
    res = run_stage(
        llm=llm,
        stage_name="s",
        model="claude-opus-5-5",
        effort="high",
        system="s",
        brief="b",
        tools=None,
        tool_specs=[],
        finish=REPORT_ROOT_CAUSE,
        budget=BudgetGovernor(),
        journal=Journal("t"),
    )
    assert res.ok
    assert llm.requests[1].messages[-1]["content"][0]["is_error"] is True


def test_secrets_in_tool_output_never_reach_the_model():
    files = {"src/a.ts": 'const k = "sk_live_51HxYzAbCdEfGhIjKlMnOp"'}
    llm, budget, tools, journal, _ = setup(
        [tool_turn(("read_file", {"path": "src/a.ts"})), tool_turn(("report_root_cause", ROOT_CAUSE))], files=files
    )
    run(llm, budget, tools, journal)
    sent = str(llm.requests[1].messages)
    assert "sk_live_51" not in sent and "[REDACTED:stripe_key]" in sent


# ---- context trimming ----------------------------------------------------------------


def test_trim_context_stubs_oldest_tool_outputs_only():
    big = "x" * 1000
    messages = [{"role": "user", "content": "brief " + big}]
    for i in range(6):
        messages.append(
            {"role": "assistant", "content": [{"type": "tool_use", "id": f"t{i}", "name": "read_file", "input": {}}]}
        )
        messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": big}]})
    stubs = trim_context(messages, limit=4000)
    assert stubs > 0
    assert messages[0]["content"].startswith("brief")  # task brief kept
    assert messages[-1]["content"][0]["content"] == big  # most recent observation kept
    assert messages[2]["content"][0]["content"] == STUB  # oldest stubbed
    # tool_use / tool_result pairing is intact
    assert all(
        m["content"][0]["tool_use_id"] == f"t{(i - 2) // 2}" for i, m in enumerate(messages) if i >= 2 and i % 2 == 0
    )


def test_trim_context_noop_when_small():
    messages = [{"role": "user", "content": "hi"}]
    assert trim_context(messages, limit=1000) == 0


# ---- structured calls ----------------------------------------------------------------


def test_run_structured_parses_json_and_sends_schema():
    llm = ScriptedLLM([json_turn({"decision": "attempt_fix", "category": "null", "reason": "r"})])
    res = run_structured(
        llm=llm,
        stage_name="g",
        model="claude-haiku-5-5",
        effort="low",
        system="s",
        brief="b",
        schema={"type": "object"},
        budget=BudgetGovernor(),
        journal=Journal("t"),
    )
    assert res.ok and res.finish["decision"] == "attempt_fix"
    assert llm.requests[0].json_schema == {"type": "object"}


def test_run_structured_invalid_json():
    llm = ScriptedLLM([text_turn("not json")])
    res = run_structured(
        llm=llm,
        stage_name="g",
        model="claude-haiku-5-5",
        effort="low",
        system="s",
        brief="b",
        schema={},
        budget=BudgetGovernor(),
        journal=Journal("t"),
    )
    assert res.error is ErrorKind.NO_FINISH
