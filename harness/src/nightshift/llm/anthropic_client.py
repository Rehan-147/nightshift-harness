"""Anthropic implementation of `LLMClient`.

Choices (from the current Claude API docs for anthropic 1.x):
  - Thinking: not sent. Claude Opus 5.5 always thinks; depth is set with
    `output_config.effort` (its default is `medium`, so we always pass it).
  - Tool choice: `auto`. Forcing a tool returns 400 on Opus 5.5 / Sonnet 5.5,
    so each stage asks for its finish tool in the prompt, and tools use
    `strict: true` so their inputs always match the schema.
  - Refusal fallbacks: on by default (`fallbacks="default"` with the
    server-side-fallback beta), so a safety-classifier false positive on
    ordinary code doesn't silently end a repair.
  - Prompt caching: top-level automatic `cache_control`.
  - Retries: the SDK retries 408/409/429/5xx with backoff; we map what's left
    to stable `ErrorKind`s.
Credentials come from the environment (`ANTHROPIC_API_KEY`); never from code.
"""

from __future__ import annotations

from typing import Any

import anthropic

from nightshift.budget import Usage
from nightshift.llm.base import ErrorKind, LLMError, ModelRequest, ModelResponse, ToolCall

FALLBACK_BETA = "server-side-fallback-2026-07-01"
OPENROUTER_BASE_URL = "https://openrouter.ai/api"


def openrouter_model_id(model: str) -> str:
    """Our canonical ids ("claude-opus-5-5") -> OpenRouter ids ("anthropic/claude-opus-5.5")."""
    if model.startswith("anthropic/"):
        return model
    head, _, ver = model.rpartition("-")
    family, _, major = head.rpartition("-")
    if ver.isdigit() and major.isdigit():
        return f"anthropic/{family}-{major}.{ver}"
    return f"anthropic/{model}"


class AnthropicClient:
    """Calls Claude through the Anthropic API, or through OpenRouter's Anthropic-compatible
    endpoint (`via_openrouter=True`). Verified 2026-11-17 against OpenRouter: effort,
    JSON-schema output, prompt caching and strict tools work; the server-side refusal
    fallback beta does not (400), so it is not sent there and a refusal ends the stage
    with MODEL_REFUSED instead."""

    def __init__(
        self,
        client: anthropic.Anthropic | None = None,
        *,
        via_openrouter: bool = False,
        timeout_s: float = 600.0,
        max_retries: int = 3,
    ) -> None:
        self._openrouter = via_openrouter
        self._client = client or anthropic.Anthropic(timeout=timeout_s, max_retries=max_retries)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> AnthropicClient:
        """Prefer a direct Anthropic key; otherwise use OpenRouter. Keys come only from the environment."""
        import os

        env = dict(os.environ) if env is None else env
        if env.get("ANTHROPIC_API_KEY"):
            return cls()
        if env.get("OPENROUTER_API_KEY"):
            client = anthropic.Anthropic(
                base_url=OPENROUTER_BASE_URL,
                auth_token=env["OPENROUTER_API_KEY"],
                api_key=None,
                timeout=600.0,
                max_retries=3,
            )
            return cls(client, via_openrouter=True)
        raise LLMError(ErrorKind.MODEL_AUTH, "no ANTHROPIC_API_KEY or OPENROUTER_API_KEY in the environment")

    def create(self, request: ModelRequest) -> ModelResponse:
        output_config: dict[str, Any] = {"effort": request.effort}
        if request.json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": request.json_schema}
        kwargs: dict[str, Any] = {
            "model": openrouter_model_id(request.model) if self._openrouter else request.model,
            "max_tokens": request.max_tokens,
            "system": request.system,
            "messages": request.messages,
            "output_config": output_config,
            "cache_control": {"type": "ephemeral"},
        }
        if request.tools:
            kwargs["tools"] = [t.to_api() for t in request.tools]
        try:
            if self._openrouter:
                resp = self._client.messages.create(**kwargs)
            else:
                resp = self._client.beta.messages.create(**kwargs, betas=[FALLBACK_BETA], fallbacks="default")
        except anthropic.AuthenticationError as exc:
            raise LLMError(ErrorKind.MODEL_AUTH, "Anthropic API key missing or invalid") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError(ErrorKind.MODEL_RATE_LIMITED, "rate limited after retries") from exc
        except anthropic.BadRequestError as exc:
            raise LLMError(ErrorKind.MODEL_BAD_REQUEST, f"bad request: {exc.message}"[:300]) from exc
        except anthropic.APIConnectionError as exc:  # includes timeouts
            raise LLMError(ErrorKind.MODEL_CONNECTION, "could not reach the model API") from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code == 402:
                where = "OpenRouter account" if self._openrouter else "Anthropic account"
                raise LLMError(
                    ErrorKind.MODEL_OUT_OF_CREDITS, f"{where} has insufficient credits for {request.model} (HTTP 402)"
                ) from exc
            raise LLMError(ErrorKind.MODEL_PROVIDER_ERROR, f"model API error {exc.status_code}") from exc

        text_parts: list[str] = []
        calls: list[ToolCall] = []
        for block in resp.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                calls.append(ToolCall(id=block.id, name=block.name, input=dict(block.input or {})))
        u = resp.usage
        usage = Usage(
            input_tokens=u.input_tokens or 0,
            output_tokens=u.output_tokens or 0,
            cache_read_input_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
        )
        refusal = None
        if resp.stop_reason == "refusal" and getattr(resp, "stop_details", None):
            refusal = getattr(resp.stop_details, "category", None)
        return ModelResponse(
            content=list(resp.content),
            text="\n".join(text_parts),
            tool_calls=calls,
            stop_reason=resp.stop_reason or "",
            usage=usage,
            model=resp.model,
            request_id=getattr(resp, "_request_id", None),
            refusal_category=refusal,
        )
