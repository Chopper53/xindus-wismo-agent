"""Gemini through OpenRouter: the same model, reached with the OpenRouter key instead of a Google key.

A drop-in for `genai.Client`: it offers `client.models.generate_content(model=..., contents=..., config=...)`,
translates Gemini's messages and tools to OpenRouter's (OpenAI-style) chat format, and translates the answer
back into Gemini's types. So the agent loop, the guard, the traces and the timeout/retry policy in
`gemini_agent.py` are unchanged; only the transport differs.

  GEMINI_VIA=openrouter        use it (or WISMO_PROVIDER=gemini with no GEMINI_API_KEY); an OpenRouter key
                               alone only turns on the Jev router, not this
  OPENROUTER_GEMINI_MODEL      default google/gemini-3-flash-preview
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from types import SimpleNamespace
from typing import Any

from google.genai import errors, types

URL = "https://openrouter.ai/api/v1/chat/completions"
MAX_OUTPUT_TOKENS = 4096  # a verdict with three drafts is ~1,000; without a cap OpenRouter reserves 65k per call
# Gemini 3 Flash: the current Flash model with tool use on OpenRouter.
MODEL = os.getenv("OPENROUTER_GEMINI_MODEL", "google/gemini-3-flash-preview")


def to_messages(contents: list[types.Content], system: Any, reasoning: dict | None = None) -> list[dict]:
    """Gemini contents -> OpenAI-style messages. Tool calls get ids; tool results answer them in order.
    `reasoning` maps a tool-call id to the reasoning details OpenRouter returned with it: Gemini 3 needs them
    sent back with its own tool calls (its "thought signatures"), or it rejects the next request."""
    messages: list[dict] = [{"role": "system", "content": str(system)}] if system else []
    pending: list[str] = []  # ids of the last assistant tool calls, answered in the same order
    for n, content in enumerate(contents):
        parts = content.parts or []
        if content.role == "model":
            text = "".join(p.text for p in parts if p.text and not p.thought)
            calls = [p.function_call for p in parts if p.function_call]
            pending = [c.id or f"call_{n}_{i}" for i, c in enumerate(calls)]
            message: dict[str, Any] = {"role": "assistant", "content": text or None}
            if calls and reasoning and pending[0] in reasoning:
                message["reasoning_details"] = reasoning[pending[0]]
            if calls:
                message["tool_calls"] = [
                    {"id": pending[i], "type": "function",
                     "function": {"name": c.name, "arguments": json.dumps(dict(c.args or {}))}}
                    for i, c in enumerate(calls)]
            messages.append(message)
            continue
        responses = [p.function_response for p in parts if p.function_response]
        for i, r in enumerate(responses):
            call_id = r.id or (pending[i] if i < len(pending) else f"call_{n}_{i}")
            messages.append({"role": "tool", "tool_call_id": call_id,
                             "content": json.dumps(r.response, default=str)})
        text = "".join(p.text for p in parts if p.text)
        if text:
            messages.append({"role": "user", "content": text})
    return messages


def to_tools(config: types.GenerateContentConfig) -> list[dict]:
    return [{"type": "function", "function": {"name": d.name, "description": d.description or "",
                                              "parameters": d.parameters_json_schema or {"type": "object"}}}
            for tool in (config.tools or []) for d in (getattr(tool, "function_declarations", None) or [])]


def to_response(data: dict) -> types.GenerateContentResponse:
    """OpenRouter's answer -> a Gemini response (text and function calls, token usage)."""
    choice = (data.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    parts: list[types.Part] = []
    if message.get("content"):
        parts.append(types.Part(text=message["content"]))
    for call in message.get("tool_calls") or []:
        fn = call.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {"_unparsed": fn.get("arguments")}  # the guard rejects it; the model is asked again
        parts.append(types.Part(function_call=types.FunctionCall(id=call.get("id"), name=fn.get("name"),
                                                                 args=args if isinstance(args, dict) else {})))
    usage = data.get("usage") or {}
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=parts))] if parts else [],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=usage.get("prompt_tokens"), candidates_token_count=usage.get("completion_tokens")))


class _Models:
    def __init__(self, api_key: str, model: str):
        self.api_key, self.model = api_key, model
        self.reasoning: dict[str, list] = {}  # tool-call id -> reasoning details to send back

    def generate_content(self, model: str, contents: list[types.Content], config: types.GenerateContentConfig):
        body = {"model": self.model, "messages": to_messages(contents, config.system_instruction, self.reasoning),
                "tools": to_tools(config), "temperature": config.temperature,
                "max_tokens": MAX_OUTPUT_TOKENS}
        timeout_ms = config.http_options.timeout if config.http_options and config.http_options.timeout else 75_000
        request = urllib.request.Request(URL, data=json.dumps(body).encode(), headers={
            "Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout_ms / 1000) as response:
                data = json.loads(response.read())
        except urllib.error.HTTPError as exc:  # same error type as Google's client, so the retry policy applies
            raise errors.APIError(exc.code, _error_body(exc)) from exc
        except TimeoutError as exc:
            raise TimeoutError(f"OpenRouter gave no answer in {timeout_ms / 1000:.0f}s") from exc
        except urllib.error.URLError as exc:
            raise ConnectionError(f"OpenRouter unreachable: {exc.reason}") from exc
        if "error" in data:  # OpenRouter can answer 200 with an upstream error inside
            code = int((data["error"] or {}).get("code") or 502)
            raise errors.APIError(code, {"error": data["error"]})
        message = (data.get("choices") or [{}])[0].get("message") or {}
        if message.get("reasoning_details") and message.get("tool_calls"):
            self.reasoning[message["tool_calls"][0].get("id")] = message["reasoning_details"]
        return to_response(data)


def _error_body(exc: urllib.error.HTTPError) -> dict:
    try:
        return json.loads(exc.read() or b"{}")
    except (ValueError, OSError):
        return {"error": {"message": str(exc)}}


class OpenRouterGemini:
    """Looks like `genai.Client` to GeminiAgent."""

    def __init__(self, api_key: str | None = None, model: str = MODEL):
        self.models = _Models(api_key or os.environ["OPENROUTER_API_KEY"], model)
        self.vertexai = False
        self._api_client = SimpleNamespace(vertexai=False)
