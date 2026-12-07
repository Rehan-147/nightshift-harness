import pytest

from nightshift.llm.anthropic_client import AnthropicClient, openrouter_model_id
from nightshift.llm.base import ErrorKind, LLMError


@pytest.mark.parametrize(
    "ours,theirs",
    [
        ("claude-opus-5-5", "anthropic/claude-opus-5.5"),
        ("claude-sonnet-5-5", "anthropic/claude-sonnet-5.5"),
        ("claude-haiku-5-5", "anthropic/claude-haiku-5.5"),
        ("claude-fable-5-2", "anthropic/claude-fable-5.2"),
        ("anthropic/claude-opus-5.5", "anthropic/claude-opus-5.5"),
    ],
)
def test_openrouter_model_ids(ours, theirs):
    assert openrouter_model_id(ours) == theirs


def test_from_env_prefers_anthropic_then_openrouter():
    assert AnthropicClient.from_env({"ANTHROPIC_API_KEY": "x", "OPENROUTER_API_KEY": "y"})._openrouter is False
    assert AnthropicClient.from_env({"OPENROUTER_API_KEY": "y"})._openrouter is True
    with pytest.raises(LLMError) as exc:
        AnthropicClient.from_env({})
    assert exc.value.kind is ErrorKind.MODEL_AUTH
