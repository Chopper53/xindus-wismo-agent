"""Gemini over OpenRouter: messages and tools translate both ways; errors keep the retry policy's types."""

import json

from google.genai import errors, types

from wismo.agent import gemini_agent as ga
from wismo.agent import openrouter_gemini as og
from wismo.domain import Draft, Verdict


def test_round_trip_of_a_tool_loop():
    contents = [
        types.Content(role="user", parts=[types.Part(text="where is XD-10001?")]),
        types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(
            id="c1", name="find_shipment", args={"reference": "XD-10001"}))]),
        types.Content(role="user", parts=[types.Part.from_function_response(name="find_shipment",
                                                                            response={"result": {"id": "XD-10001"}})]),
    ]
    msgs = og.to_messages(contents, "system rules")
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "tool"]
    assert msgs[2]["tool_calls"][0]["id"] == "c1" and msgs[3]["tool_call_id"] == "c1"
    assert json.loads(msgs[2]["tool_calls"][0]["function"]["arguments"]) == {"reference": "XD-10001"}

    tools = og.to_tools(ga.make_config("casefile"))
    assert any(t["function"]["name"] == "submit_verdict" for t in tools)

    resp = og.to_response({"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "c2", "type": "function", "function": {"name": "submit_verdict", "arguments": '{"status": "ON_TRACK"}'}}]}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20}})
    assert resp.function_calls[0].name == "submit_verdict" and resp.function_calls[0].args == {"status": "ON_TRACK"}
    assert resp.usage_metadata.prompt_token_count == 100


def test_errors_map_to_the_retry_policy(monkeypatch):
    import urllib.error
    import urllib.request

    def boom(*a, **k):
        raise urllib.error.HTTPError("u", 503, "overloaded", {}, None)
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    models = og._Models("k", "m")
    try:
        models.generate_content("m", [], ga.make_config("casefile"))
    except errors.APIError as exc:
        assert exc.code == 503 and exc.code in ga.RETRY_CODES
    else:
        raise AssertionError("expected APIError")


def test_daily_quota_is_not_retried():
    exc = errors.APIError(429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED",
                                          "details": [{"retryDelay": "70598s"}]}})
    assert ga.retry_after(exc) == 70598


def test_misspelt_draft_field_does_not_crash():
    d = Draft.from_tool_input({"text": "hi", "cited_cited_ids": ["E1"]})
    assert d == Draft(text="hi", cited_ids=[])
    v = Verdict.from_tool_input({"status": "ON_TRACK", "consumer": {"text": "x", "extra": 1}}, author="t")
    assert v.drafts["consumer"].text == "x"
