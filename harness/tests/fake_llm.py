"""Scripted model for tests: returns pre-written responses in order and records requests."""

from __future__ import annotations

import copy
import dataclasses
import json
from collections.abc import Callable
from itertools import count
from typing import Any

from nightshift.budget import Usage
from nightshift.llm.base import LLMError, ModelRequest, ModelResponse, ToolCall

_ids = count(1)

Step = ModelResponse | LLMError | Callable[[ModelRequest], ModelResponse]


def tool_turn(*calls: tuple[str, dict[str, Any]], text: str = "", usage: Usage | None = None) -> ModelResponse:
    tcs = [ToolCall(id=f"toolu_{next(_ids)}", name=n, input=a) for n, a in calls]
    content: list[Any] = ([{"type": "text", "text": text}] if text else []) + [
        {"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.input} for tc in tcs
    ]
    return ModelResponse(
        content=content,
        text=text,
        tool_calls=tcs,
        stop_reason="tool_use",
        usage=usage or Usage(input_tokens=2000, output_tokens=200),
        model="fake",
    )


def text_turn(text: str, stop_reason: str = "end_turn", usage: Usage | None = None) -> ModelResponse:
    return ModelResponse(
        content=[{"type": "text", "text": text}],
        text=text,
        tool_calls=[],
        stop_reason=stop_reason,
        usage=usage or Usage(input_tokens=1000, output_tokens=100),
        model="fake",
    )


def json_turn(data: dict[str, Any]) -> ModelResponse:
    return text_turn(json.dumps(data))


class ScriptedLLM:
    def __init__(self, steps: list[Step]) -> None:
        self.steps = list(steps)
        self.requests: list[ModelRequest] = []

    def create(self, request: ModelRequest) -> ModelResponse:
        # Snapshot: the loop keeps appending to the same list after the call returns.
        self.requests.append(dataclasses.replace(request, messages=copy.deepcopy(request.messages)))
        if not self.steps:
            raise AssertionError(f"ScriptedLLM ran out of steps (request #{len(self.requests)}, model {request.model})")
        step = self.steps.pop(0)
        if isinstance(step, LLMError):
            raise step
        if callable(step) and not isinstance(step, ModelResponse):
            return step(request)
        return step
