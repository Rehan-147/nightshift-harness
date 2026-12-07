"""Our own agent loop: one stage, one fresh conversation, one structured result.

Each stage gives the model its tools plus one *finish* tool. The stage ends
when the model calls the finish tool; its (schema-validated) input is the
stage result. Every other tool call goes through `SandboxTools` (policy,
budget, sandbox, redaction, size cap).

Guards:
  - budget is checked before every model call and charged after it
  - stagnation: the same tool batch producing the same results N times stops the stage
  - context budget: oldest tool outputs are replaced with a stub when the
    conversation grows past a size limit (tool_use / tool_result pairs stay intact)
  - no finish: if the model stops without calling the finish tool, it is
    reminded; after repeated reminders the stage ends honestly with NO_FINISH
  - refusal, truncated output and turn limits end the stage with a stable error kind
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from nightshift.budget import BudgetExceeded, BudgetGovernor
from nightshift.journal import Journal
from nightshift.llm.base import ErrorKind, LLMClient, LLMError, ModelRequest, ToolSpec
from nightshift.tools import SandboxTools

DEFAULT_MAX_TURNS = 40
STAGNATION_LIMIT = 3
MAX_FINISH_REMINDERS = 2
CONTEXT_CHAR_LIMIT = 350_000  # rough proxy for tokens; tool outputs are the main growth
STUB = "[earlier tool output removed to save context space]"


@dataclass
class StageResult:
    finish: dict[str, Any] | None = None
    error: ErrorKind | None = None
    detail: str = ""
    turns: int = 0
    transcript_chars: int = 0
    tool_calls: int = 0

    @property
    def ok(self) -> bool:
        return self.finish is not None and self.error is None


def _batch_fingerprint(calls_and_results: list[tuple[str, dict[str, Any], str]]) -> str:
    h = hashlib.sha256()
    for name, args, result in calls_and_results:
        h.update(name.encode())
        h.update(json.dumps(args, sort_keys=True, default=str).encode())
        h.update(result.encode(errors="replace"))
    return h.hexdigest()


def _content_chars(messages: list[dict[str, Any]]) -> int:
    total = 0
    for m in messages:
        c = m["content"]
        if isinstance(c, str):
            total += len(c)
        else:
            for block in c:
                if isinstance(block, dict):
                    total += len(str(block.get("content", ""))) + len(str(block.get("text", "")))
                else:
                    total += len(str(getattr(block, "text", "") or "")) + len(str(getattr(block, "input", "") or ""))
    return total


def trim_context(messages: list[dict[str, Any]], limit: int) -> int:
    """Replace the oldest tool_result contents with a stub until under `limit`. Returns stubs added.

    The first user message (the brief) and the last two messages are never touched,
    so the model always keeps its task and its most recent observations."""
    stubbed = 0
    if _content_chars(messages) <= limit:
        return 0
    for m in messages[1:-2]:
        if m["role"] != "user" or isinstance(m["content"], str):
            continue
        for block in m["content"]:
            if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("content") != STUB:
                block["content"] = STUB
                stubbed += 1
                if _content_chars(messages) <= limit:
                    return stubbed
    return stubbed


def run_stage(
    *,
    llm: LLMClient,
    stage_name: str,
    model: str,
    effort: str,
    system: str,
    brief: str,
    tools: SandboxTools | None,
    tool_specs: list[ToolSpec],
    finish: ToolSpec,
    budget: BudgetGovernor,
    journal: Journal,
    max_turns: int = DEFAULT_MAX_TURNS,
    max_tokens: int = 16_000,
) -> StageResult:
    messages: list[dict[str, Any]] = [{"role": "user", "content": brief}]
    specs = [*tool_specs, finish]
    seen: dict[str, int] = {}
    reminders = 0
    result = StageResult()

    for turn in range(1, max_turns + 1):
        result.turns = turn
        try:
            budget.check()
            resp = llm.create(
                ModelRequest(
                    model=model, system=system, messages=messages, tools=specs, max_tokens=max_tokens, effort=effort
                )
            )
            cost = budget.charge_model(model, resp.usage)
        except BudgetExceeded as exc:
            journal.record("stage_error", stage=stage_name, error=ErrorKind.BUDGET_EXCEEDED, detail=exc.reason)
            result.error, result.detail = ErrorKind.BUDGET_EXCEEDED, exc.reason
            return result
        except LLMError as exc:
            journal.record("stage_error", stage=stage_name, error=exc.kind, detail=str(exc))
            result.error, result.detail = exc.kind, str(exc)
            return result

        journal.record(
            "model_call",
            stage=stage_name,
            model=resp.model,
            stop_reason=resp.stop_reason,
            input_tokens=resp.usage.input_tokens,
            output_tokens=resp.usage.output_tokens,
            cache_read=resp.usage.cache_read_input_tokens,
            cost_usd=round(cost, 5),
            request_id=resp.request_id,
        )

        if resp.stop_reason == "refusal":
            result.error = ErrorKind.MODEL_REFUSED
            result.detail = f"model declined (category: {resp.refusal_category or 'unspecified'})"
            journal.record("stage_error", stage=stage_name, error=result.error, detail=result.detail)
            return result

        messages.append({"role": "assistant", "content": resp.content})

        if resp.stop_reason == "pause_turn":
            continue
        if resp.stop_reason == "max_tokens" and not resp.tool_calls:
            result.error, result.detail = ErrorKind.OUTPUT_TRUNCATED, "model output hit max_tokens"
            journal.record("stage_error", stage=stage_name, error=result.error)
            return result

        if not resp.tool_calls:
            reminders += 1
            if reminders > MAX_FINISH_REMINDERS:
                result.error, result.detail = ErrorKind.NO_FINISH, "model stopped without reporting a result"
                journal.record("stage_error", stage=stage_name, error=result.error)
                return result
            messages.append({"role": "user", "content": f"Report your result by calling the `{finish.name}` tool."})
            continue

        tool_results: list[dict[str, Any]] = []
        observed: list[tuple[str, dict[str, Any], str]] = []
        finish_input: dict[str, Any] | None = None
        for call in resp.tool_calls:
            if call.name == finish.name:
                finish_input = call.input
                tool_results.append({"type": "tool_result", "tool_use_id": call.id, "content": "Result recorded."})
                continue
            if tools is None:
                content, is_error = f"Tool '{call.name}' is not available in this stage.", True
            else:
                try:
                    out = tools.call(call.name, call.input)
                except BudgetExceeded as exc:
                    journal.record("stage_error", stage=stage_name, error=ErrorKind.BUDGET_EXCEEDED, detail=exc.reason)
                    result.error, result.detail = ErrorKind.BUDGET_EXCEEDED, exc.reason
                    return result
                content, is_error = out.content, out.is_error
            result.tool_calls += 1
            journal.record(
                "tool_call",
                stage=stage_name,
                tool=call.name,
                args=call.input,
                is_error=is_error,
                output_chars=len(content),
            )
            observed.append((call.name, call.input, content))
            tool_results.append(
                {"type": "tool_result", "tool_use_id": call.id, "content": content, "is_error": is_error}
            )

        # All results for one assistant turn go back in a single user message.
        messages.append({"role": "user", "content": tool_results})

        if finish_input is not None:
            result.finish = finish_input
            result.transcript_chars = _content_chars(messages)
            journal.record("stage_finish", stage=stage_name, turns=turn)
            return result

        fp = _batch_fingerprint(observed)
        seen[fp] = seen.get(fp, 0) + 1
        if seen[fp] >= STAGNATION_LIMIT:
            result.error = ErrorKind.STAGNATION
            result.detail = "the same tool calls kept producing the same results"
            journal.record("stage_error", stage=stage_name, error=result.error)
            return result

        stubs = trim_context(messages, CONTEXT_CHAR_LIMIT)
        if stubs:
            journal.record("context_trimmed", stage=stage_name, stubs=stubs)

    result.error, result.detail = ErrorKind.MAX_TURNS, f"no result after {max_turns} turns"
    journal.record("stage_error", stage=stage_name, error=result.error)
    return result


def run_structured(
    *,
    llm: LLMClient,
    stage_name: str,
    model: str,
    effort: str,
    system: str,
    brief: str,
    schema: dict[str, Any],
    budget: BudgetGovernor,
    journal: Journal,
    max_tokens: int = 4_000,
) -> StageResult:
    """One call, JSON-schema output, no tools (gatekeeper, judge)."""
    result = StageResult(turns=1)
    try:
        budget.check()
        resp = llm.create(
            ModelRequest(
                model=model,
                system=system,
                messages=[{"role": "user", "content": brief}],
                max_tokens=max_tokens,
                effort=effort,
                json_schema=schema,
            )
        )
        cost = budget.charge_model(model, resp.usage)
    except BudgetExceeded as exc:
        result.error, result.detail = ErrorKind.BUDGET_EXCEEDED, exc.reason
        return result
    except LLMError as exc:
        result.error, result.detail = exc.kind, str(exc)
        return result
    journal.record(
        "model_call",
        stage=stage_name,
        model=resp.model,
        stop_reason=resp.stop_reason,
        input_tokens=resp.usage.input_tokens,
        output_tokens=resp.usage.output_tokens,
        cost_usd=round(cost, 5),
    )
    if resp.stop_reason == "refusal":
        result.error, result.detail = ErrorKind.MODEL_REFUSED, f"model declined ({resp.refusal_category})"
        return result
    try:
        result.finish = json.loads(resp.text)
    except json.JSONDecodeError:
        result.error, result.detail = ErrorKind.NO_FINISH, "structured output was not valid JSON"
    return result
