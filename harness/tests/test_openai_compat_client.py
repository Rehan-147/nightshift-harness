"""AIRouter adapter: translation to/from the OpenAI chat format, with a fake client (no network)."""

import json
from types import SimpleNamespace as NS

import httpx2 as httpx
import openai
import pytest

from nightshift.budget import BudgetGovernor
from nightshift.journal import Journal
from nightshift.llm.base import ErrorKind, LLMError, ModelRequest
from nightshift.llm.factory import client_from_env
from nightshift.llm.openai_compat_client import OpenAICompatClient, router_model_id, to_openai_messages
from nightshift.loop import run_stage
from nightshift.stages import READ_TOOLS, REPORT_ROOT_CAUSE


class FakeCompletions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(json.loads(json.dumps(kwargs)))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def fake_client(*responses):
    comps = FakeCompletions(responses)
    return OpenAICompatClient(NS(chat=NS(completions=comps))), comps


def completion(text=None, tool_calls=None, finish="stop", prompt=100, completion_tokens=20, cached=0):
    tcs = [NS(id=tid, function=NS(name=n, arguments=json.dumps(a))) for tid, n, a in (tool_calls or [])]
    return NS(
        id="gen-1",
        model="anthropic/claude-haiku-5.5",
        choices=[NS(finish_reason=finish, message=NS(content=text, tool_calls=tcs or None))],
        usage=NS(
            prompt_tokens=prompt, completion_tokens=completion_tokens, prompt_tokens_details=NS(cached_tokens=cached)
        ),
    )


# ---- pure translation ---------------------------------------------------------------


@pytest.mark.parametrize(
    "ours,theirs",
    [
        ("claude-opus-5-5", "anthropic/claude-opus-5.5"),
        ("claude-haiku-5-5", "anthropic/claude-haiku-5.5"),
        ("anthropic/claude-sonnet-5.5", "anthropic/claude-sonnet-5.5"),
    ],
)
def test_router_model_ids(ours, theirs):
    assert router_model_id(ours) == theirs


def test_conversation_translation_round_trip_shapes():
    history = [
        {"role": "user", "content": "brief"},
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Looking."},
                {"type": "tool_use", "id": "c1", "name": "read_file", "input": {"path": "a.ts"}},
            ],
        },
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "c1", "content": "file body"},
                {"type": "tool_result", "tool_use_id": "c2", "content": "denied", "is_error": True},
            ],
        },
        {"role": "user", "content": "Report your result."},
    ]
    out = to_openai_messages("SYS", history)
    assert out[0] == {
        "role": "system",
        "content": [{"type": "text", "text": "SYS", "cache_control": {"type": "ephemeral"}}],
    }
    assert out[1] == {"role": "user", "content": "brief"}
    assert out[2]["role"] == "assistant" and out[2]["content"] == "Looking."
    assert out[2]["tool_calls"][0]["function"] == {"name": "read_file", "arguments": json.dumps({"path": "a.ts"})}
    assert out[3] == {"role": "tool", "tool_call_id": "c1", "content": "file body"}
    assert out[4] == {"role": "tool", "tool_call_id": "c2", "content": "ERROR: denied"}
    assert out[5] == {"role": "user", "content": "Report your result."}


def test_request_carries_tools_schema_effort_and_model():
    client, comps = fake_client(completion(text='{"decision":"ignore","category":"x","reason":"y"}'))
    client.create(
        ModelRequest(
            model="claude-haiku-5-5",
            system="s",
            messages=[{"role": "user", "content": "b"}],
            tools=READ_TOOLS,
            effort="xhigh",
            json_schema={"type": "object"},
        )
    )
    sent = comps.calls[0]
    assert sent["model"] == "anthropic/claude-haiku-5.5" and sent["reasoning_effort"] == "high"
    assert sent["tools"][0]["function"]["strict"] is True and sent["tools"][0]["type"] == "function"
    assert sent["response_format"]["type"] == "json_schema"


def test_response_parsing_tool_calls_usage_and_cache():
    client, _ = fake_client(
        completion(
            tool_calls=[("t1", "read_file", {"path": "x"})],
            finish="tool_calls",
            prompt=1000,
            completion_tokens=50,
            cached=800,
        )
    )
    r = client.create(ModelRequest(model="claude-opus-5-5", system="s", messages=[{"role": "user", "content": "b"}]))
    assert r.stop_reason == "tool_use" and r.tool_calls[0].input == {"path": "x"}
    assert r.content[-1] == {"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "x"}}
    assert (r.usage.input_tokens, r.usage.cache_read_input_tokens, r.usage.output_tokens) == (200, 800, 50)


@pytest.mark.parametrize("finish,stop", [("stop", "end_turn"), ("length", "max_tokens"), ("content_filter", "refusal")])
def test_finish_reason_mapping(finish, stop):
    client, _ = fake_client(completion(text="t", finish=finish))
    assert (
        client.create(ModelRequest(model="m", system="s", messages=[{"role": "user", "content": "b"}])).stop_reason
        == stop
    )


def _status_error(cls, code):
    req = httpx.Request("POST", "https://api.airouter.in/v1/chat/completions")
    return cls(message="x", response=httpx.Response(code, request=req), body=None)


@pytest.mark.parametrize(
    "exc,kind",
    [
        (lambda: _status_error(openai.APIStatusError, 402), ErrorKind.MODEL_OUT_OF_CREDITS),
        (lambda: _status_error(openai.AuthenticationError, 401), ErrorKind.MODEL_AUTH),
        (lambda: _status_error(openai.RateLimitError, 429), ErrorKind.MODEL_RATE_LIMITED),
        (lambda: _status_error(openai.APIStatusError, 503), ErrorKind.MODEL_PROVIDER_ERROR),
    ],
)
def test_errors_map_to_stable_kinds(exc, kind):
    client, _ = fake_client(exc())
    with pytest.raises(LLMError) as e:
        client.create(ModelRequest(model="m", system="s", messages=[{"role": "user", "content": "b"}]))
    assert e.value.kind is kind


# ---- works inside our real loop ------------------------------------------------------


def test_adapter_drives_the_real_agent_loop():
    rc = {
        "fixable_in_code": True,
        "root_cause_file": "a.ts",
        "root_cause_symbol": "f",
        "explanation": "e",
        "evidence": ["x"],
        "confidence": "high",
        "suspicious_instructions_seen": False,
    }
    client, comps = fake_client(
        completion(tool_calls=[("t1", "list_dir", {"path": "."})], finish="tool_calls"),
        completion(tool_calls=[("t2", "report_root_cause", rc)], finish="tool_calls"),
    )
    from fakes import FakeSandbox

    from nightshift.policy import Stage
    from nightshift.redaction import Redactor
    from nightshift.tools import SandboxTools

    budget = BudgetGovernor()
    tools = SandboxTools(FakeSandbox(files={"a.ts": "x"}), Stage.INVESTIGATE, budget, Redactor())
    res = run_stage(
        llm=client,
        stage_name="investigate",
        model="claude-opus-5-5",
        effort="high",
        system="s",
        brief="b",
        tools=tools,
        tool_specs=READ_TOOLS,
        finish=REPORT_ROOT_CAUSE,
        budget=budget,
        journal=Journal("j"),
    )
    assert res.ok and res.finish == rc
    second = comps.calls[1]["messages"]
    assert second[-1]["role"] == "tool" and second[-1]["tool_call_id"] == "t1"
    assert second[-2]["tool_calls"][0]["id"] == "t1"


# ---- provider selection -------------------------------------------------------------


def test_factory_order_and_override():
    assert client_from_env({"AIROUTER_API_KEY": "a"})[1] == "airouter"
    assert client_from_env({"OPENROUTER_API_KEY": "o", "AIROUTER_API_KEY": "a"})[1] == "openrouter"
    forced = {"OPENROUTER_API_KEY": "o", "AIROUTER_API_KEY": "a", "NIGHTSHIFT_LLM_PROVIDER": "airouter"}
    assert client_from_env(forced)[1] == "airouter"
    with pytest.raises(LLMError):
        client_from_env({})
