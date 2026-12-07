"""Pick a model client from the environment. Keys are read only from environment variables.

Order of preference:
  1. ANTHROPIC_API_KEY  -> Anthropic API directly (all features, refusal fallbacks)
  2. OPENROUTER_API_KEY -> OpenRouter, Anthropic-format endpoint
  3. AIROUTER_API_KEY   -> AIRouter, OpenAI-format endpoint (UPI payments)
"""

from __future__ import annotations

import os

from nightshift.llm.base import ErrorKind, LLMClient, LLMError


def client_from_env(env: dict[str, str] | None = None) -> tuple[LLMClient, str]:
    """Returns (client, provider name). NIGHTSHIFT_LLM_PROVIDER=anthropic|openrouter|airouter forces a choice."""
    env = dict(os.environ) if env is None else env
    forced = (env.get("NIGHTSHIFT_LLM_PROVIDER") or "").strip().lower()
    if forced == "airouter":
        env = {k: v for k, v in env.items() if k not in ("ANTHROPIC_API_KEY", "OPENROUTER_API_KEY")}
    elif forced == "openrouter":
        env = {k: v for k, v in env.items() if k != "ANTHROPIC_API_KEY"}
    elif forced not in ("", "anthropic"):
        raise LLMError(ErrorKind.MODEL_AUTH, f"unknown NIGHTSHIFT_LLM_PROVIDER {forced!r}")
    if env.get("ANTHROPIC_API_KEY") or env.get("OPENROUTER_API_KEY"):
        from nightshift.llm.anthropic_client import AnthropicClient

        client = AnthropicClient.from_env(env)
        return client, ("openrouter" if client._openrouter else "anthropic")
    if env.get("AIROUTER_API_KEY"):
        from nightshift.llm.openai_compat_client import OpenAICompatClient

        return OpenAICompatClient.airouter(env["AIROUTER_API_KEY"]), "airouter"
    raise LLMError(
        ErrorKind.MODEL_AUTH, "no model key found: set ANTHROPIC_API_KEY, OPENROUTER_API_KEY or AIROUTER_API_KEY"
    )
