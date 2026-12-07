"""Provider-neutral model interface used by the agent loop.

`ModelResponse.content` is kept opaque: the loop appends it back to the
conversation unchanged (thinking blocks must be passed back exactly as
received), and reads tool calls and text from the parsed fields.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from nightshift.budget import Usage


class ErrorKind(StrEnum):
    """Stable, user-actionable error kinds."""

    BUDGET_EXCEEDED = "budget_exceeded"
    MODEL_REFUSED = "model_refused"
    MODEL_RATE_LIMITED = "model_rate_limited"
    MODEL_PROVIDER_ERROR = "model_provider_error"
    MODEL_CONNECTION = "model_connection"
    MODEL_AUTH = "model_auth"
    MODEL_OUT_OF_CREDITS = "model_out_of_credits"
    MODEL_BAD_REQUEST = "model_bad_request"
    OUTPUT_TRUNCATED = "output_truncated"
    NO_FINISH = "no_finish"
    STAGNATION = "stagnation"
    MAX_TURNS = "max_turns"
    INSTALL_FAILED = "install_failed"
    SANDBOX_ERROR = "sandbox_error"
    REPRO_NOT_CONFIRMED = "repro_not_confirmed"
    VERIFICATION_FAILED = "verification_failed"
    JUDGE_REJECTED = "judge_rejected"


class LLMError(Exception):
    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]

    def to_api(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "strict": True, "input_schema": self.input_schema}


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class ModelResponse:
    content: list[Any]
    text: str
    tool_calls: list[ToolCall]
    stop_reason: str
    usage: Usage
    model: str
    request_id: str | None = None
    refusal_category: str | None = None


@dataclass(frozen=True)
class ModelRequest:
    model: str
    system: str
    messages: list[dict[str, Any]]
    tools: list[ToolSpec] = field(default_factory=list)
    max_tokens: int = 16_000
    effort: str = "high"
    json_schema: dict[str, Any] | None = None


class LLMClient(Protocol):
    def create(self, request: ModelRequest) -> ModelResponse: ...
