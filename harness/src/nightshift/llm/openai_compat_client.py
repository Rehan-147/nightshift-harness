"""`LLMClient` for routers that only speak the OpenAI chat-completions format (AIRouter).

Use this only when no Anthropic-format endpoint is available: the native
Anthropic client (`anthropic_client.py`) is preferred and is picked first by
`client_from_env()`.

Translation, both ways, so the rest of the harness keeps Anthropic-style messages:
  ours (Anthropic style)                    OpenAI chat format
  system prompt                       ->    {"role": "system", content: [text + cache_control]}
  assistant [text, tool_use...]       ->    {"role": "assistant", content, tool_calls[...]}
  user [tool_result...]               ->    one {"role": "tool", tool_call_id, content} each
  ToolSpec (strict)                   ->    {"type": "function", function: {..., strict: true}}
  json_schema                         ->    response_format {"type": "json_schema", ...}
  effort                              ->    reasoning_effort
  finish_reason tool_calls/stop/length/content_filter -> tool_use/end_turn/max_tokens/refusal

Cost: computed by our own price table from usage (prompt, completion, cached tokens),
so budgets work the same way for every provider. The router's own reported cost
(`usage.total_cost`) is kept on the response for comparison.
"""

from __future__ import annotations

import json
from typing import Any

import openai

from nightshift.budget import Usage
from nightshift.llm.base import ErrorKind, LLMError, ModelRequest, ModelResponse, ToolCall

AIROUTER_BASE_URL = "https://api.airouter.in/v1"

_FINISH = {"tool_calls": "tool_use", "stop": "end_turn", "length": "max_tokens", "content_filter": "refusal"}
_EFFORT = {"low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "high"}


def router_model_id(model: str) -> str:
    """Our canonical ids ("claude-opus-5-5") -> router ids ("anthropic/claude-opus-5.5")."""
    if "/" in model:
        return model
    head, _, ver = model.rpartition("-")
    family, _, major = head.rpartition("-")
    if ver.isdigit() and major.isdigit():
        return f"anthropic/{family}-{major}.{ver}"
    return f"anthropic/{model}"


def _block_get(block: Any, key: str, default: Any = None) -> Any:
    return block.get(key, default) if isinstance(block, dict) else getattr(block, key, default)


def to_openai_messages(system: str, messages: list[dict[str, Any]], *, cache: bool = True) -> list[dict[str, Any]]:
    sys_part: dict[str, Any] = {"type": "text", "text": system}
    if cache:
        sys_part["cache_control"] = {"type": "ephemeral"}
    out: list[dict[str, Any]] = [{"role": "system", "content": [sys_part]}]
    for m in messages:
        role, content = m["role"], m["content"]
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        if role == "assistant":
            texts, calls = [], []
            for b in content:
                kind = _block_get(b, "type")
                if kind == "text" and _block_get(b, "text"):
                    texts.append(_block_get(b, "text"))
                elif kind == "tool_use":
                    calls.append(
                        {
                            "id": _block_get(b, "id"),
                            "type": "function",
                            "function": {
                                "name": _block_get(b, "name"),
                                "arguments": json.dumps(_block_get(b, "input") or {}),
                            },
                        }
                    )
            msg: dict[str, Any] = {"role": "assistant", "content": "\n".join(texts) or None}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
            continue
        # user turn: tool results become `tool` messages; any text becomes one user message
        texts = []
        for b in content:
            kind = _block_get(b, "type")
            if kind == "tool_result":
                body = str(_block_get(b, "content", ""))
                if _block_get(b, "is_error"):
                    body = "ERROR: " + body
                out.append({"role": "tool", "tool_call_id": _block_get(b, "tool_use_id"), "content": body})
            elif kind == "text":
                texts.append(_block_get(b, "text", ""))
        if texts:
            out.append({"role": "user", "content": "\n".join(texts)})
    return out


class OpenAICompatClient:
    def __init__(self, client: Any, *, provider: str = "airouter", cache: bool = True) -> None:
        self._client = client
        self._provider = provider
        self._cache = cache

    @classmethod
    def airouter(cls, api_key: str, *, timeout_s: float = 600.0, max_retries: int = 3) -> OpenAICompatClient:
        return cls(
            openai.OpenAI(api_key=api_key, base_url=AIROUTER_BASE_URL, timeout=timeout_s, max_retries=max_retries),
            provider="airouter",
        )

    def create(self, request: ModelRequest) -> ModelResponse:
        kwargs: dict[str, Any] = {
            "model": router_model_id(request.model),
            "max_tokens": request.max_tokens,
            "messages": to_openai_messages(request.system, request.messages, cache=self._cache),
            "reasoning_effort": _EFFORT.get(request.effort, "medium"),
        }
        if request.tools:
            kwargs["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                        "strict": True,
                    },
                }
                for t in request.tools
            ]
        if request.json_schema is not None:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "result", "schema": request.json_schema, "strict": True},
            }
        try:
            resp = self._client.chat.completions.create(**kwargs)
        except openai.AuthenticationError as exc:
            raise LLMError(ErrorKind.MODEL_AUTH, f"{self._provider} API key missing or invalid") from exc
        except openai.RateLimitError as exc:
            raise LLMError(ErrorKind.MODEL_RATE_LIMITED, "rate limited after retries") from exc
        except openai.BadRequestError as exc:
            raise LLMError(ErrorKind.MODEL_BAD_REQUEST, f"bad request: {exc.message}"[:300]) from exc
        except openai.APIConnectionError as exc:
            raise LLMError(ErrorKind.MODEL_CONNECTION, f"could not reach {self._provider}") from exc
        except openai.APIStatusError as exc:
            if exc.status_code == 402:
                raise LLMError(
                    ErrorKind.MODEL_OUT_OF_CREDITS,
                    f"{self._provider} account has insufficient credits for {request.model} (HTTP 402)",
                ) from exc
            raise LLMError(ErrorKind.MODEL_PROVIDER_ERROR, f"model API error {exc.status_code}") from exc
        return self._parse(resp)

    def _parse(self, resp: Any) -> ModelResponse:
        choice = resp.choices[0]
        msg = choice.message
        text = msg.content or ""
        calls: list[ToolCall] = []
        for tc in getattr(msg, "tool_calls", None) or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"__invalid_json__": tc.function.arguments}
            calls.append(ToolCall(id=tc.id, name=tc.function.name, input=args if isinstance(args, dict) else {}))
        content: list[dict[str, Any]] = ([{"type": "text", "text": text}] if text else []) + [
            {"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls
        ]
        u = resp.usage
        cached = 0
        details = getattr(u, "prompt_tokens_details", None)
        if details is not None:
            cached = getattr(details, "cached_tokens", 0) or 0
        prompt = getattr(u, "prompt_tokens", 0) or 0
        usage = Usage(
            input_tokens=max(0, prompt - cached),
            output_tokens=getattr(u, "completion_tokens", 0) or 0,
            cache_read_input_tokens=cached,
        )
        finish = choice.finish_reason or ""
        stop = _FINISH.get(finish, finish)
        if calls:
            stop = "tool_use"
        return ModelResponse(
            content=content,
            text=text,
            tool_calls=calls,
            stop_reason=stop,
            usage=usage,
            model=getattr(resp, "model", "") or "",
            request_id=getattr(resp, "id", None),
            refusal_category="content_filter" if stop == "refusal" else None,
        )
