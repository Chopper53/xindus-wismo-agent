"""Claude agent: a small, read-only tool-use loop that ends when Claude calls submit_verdict.

Recorded the same way as the Gemini agent: a Langfuse generation per call, and an "llm" entry
in the investigation log for the ops dashboard.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from typing import Any

import anthropic

from .. import tracing
from ..config import AGENT_MODE, EFFORT, MAX_AGENT_TURNS, MODEL
from ..domain import Verdict
from .base import ATTEMPT_TIMEOUT_S, MAX_RETRIES, MAX_REVISIONS, AgentError, Review, rejection, submit_outcome
from .prompts import NUDGE, PROMPT_VERSION, SYSTEM_PROMPTS, user_prompt
from .tools import Investigation, tool_schemas


def view(content) -> list[dict]:
    """A readable copy of message content (string or blocks); thinking blocks are left out."""
    if isinstance(content, str):
        return [{"text": content}]
    parts = []
    for block in content:
        if not isinstance(block, dict):
            block = block.model_dump() if hasattr(block, "model_dump") else vars(block)
        if block["type"] == "text":
            parts.append({"text": block["text"]})
        elif block["type"] == "tool_use":
            parts.append({"function_call": {"name": block["name"], "args": block["input"]}})
        elif block["type"] == "tool_result":
            parts.append({"function_response": {"id": block["tool_use_id"], "response": block["content"]}})
    return parts


class ClaudeAgent:
    name = "claude"

    def __init__(self, client: anthropic.Anthropic | None = None, mode: str = AGENT_MODE):
        # Same limits as Gemini: the SDK retries timeouts, rate limits and overloads with its own back-off.
        self.client = client or anthropic.Anthropic(timeout=ATTEMPT_TIMEOUT_S, max_retries=MAX_RETRIES)
        self.mode, self.system, self.tools = mode, SYSTEM_PROMPTS[mode], tool_schemas(mode)

    def run(self, message: str, investigation: Investigation, reference: str | None = None,
            review: Review | None = None, history: Sequence[dict] = ()) -> Verdict:
        with tracing.observation("claude-agent", as_type="agent", metadata={"mode": self.mode},
                                 input={"message": message, "earlier_reference": reference}) as agent:
            verdict = self._loop(message, investigation, reference, review, history)
            agent.update(output={"status": verdict.status,
                                 "drafts": {a: d.text for a, d in verdict.drafts.items()}})
            return verdict

    def _loop(self, message: str, investigation: Investigation, reference: str | None,
              review: Review | None, history: Sequence[dict] = ()) -> Verdict:
        case_file = investigation.ensure_diagnosis().to_dict() if self.mode == "casefile" else None
        prompt = user_prompt(message, investigation.network.now, reference, case_file, history)
        messages: list[dict] = [{"role": "user", "content": prompt}]
        revisions = 0

        for llm_call in range(1, MAX_AGENT_TURNS + 1):
            response = self._call(messages, llm_call, investigation)
            if response.stop_reason == "refusal":
                raise AgentError("Claude declined to answer")
            messages.append({"role": "assistant", "content": response.content})

            tool_uses = [block for block in response.content if block.type == "tool_use"]
            if not tool_uses:
                messages.append({"role": "user", "content": NUDGE})
                continue

            results = []
            for block in tool_uses:
                if block.name == "submit_verdict":
                    verdict = Verdict.from_tool_input(block.input, author=self.name)
                    last_try = revisions >= MAX_REVISIONS
                    with tracing.observation("guard-review", as_type="guardrail", input=block.input) as guard:
                        problems = review(verdict) if review else []
                        outcome = submit_outcome(problems, last_try)
                        guard.update(output={"outcome": outcome, "problems": problems})
                    investigation.log("submit", "submit_verdict", {"status": verdict.status}, outcome, llm_call,
                                      verdict=block.input)
                    if not problems or last_try:
                        return verdict  # if it still fails, the final checks escalate it
                    revisions += 1
                    output = rejection(problems)
                else:
                    output = investigation.dispatch(block.name, block.input, llm_call)
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": json.dumps(output, default=str)})
            messages.append({"role": "user", "content": results})

        raise AgentError(f"No verdict after {MAX_AGENT_TURNS} turns")

    def _call(self, messages: list[dict], llm_call: int, investigation: Investigation):
        conversation = [{"role": m["role"], "parts": view(m["content"])} for m in messages]
        started = time.perf_counter()
        with tracing.observation(f"claude-call-{llm_call}", as_type="generation", model=MODEL,
                                 input={"system": self.system, "messages": conversation},
                                 metadata={"mode": self.mode, "prompt_version": PROMPT_VERSION}) as generation:
            try:
                response = self.client.beta.messages.create(  # type: ignore[call-overload]  # plain dicts, not SDK TypedDicts
                    model=MODEL,
                    max_tokens=8000,
                    system=self.system,
                    tools=self.tools,
                    messages=messages,
                    thinking={"type": "adaptive"},
                    output_config={"effort": EFFORT},
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                )
            except anthropic.APIError as exc:
                raise AgentError(f"Claude API error: {exc}") from exc
            tokens = {"input": response.usage.input_tokens, "output": response.usage.output_tokens}
            received: dict[str, Any] = {"role": "assistant", "parts": view(response.content)}
            generation.update(output=received, usage_details=tokens, metadata={"stop_reason": response.stop_reason})

        asked = [p["function_call"]["name"] for p in received["parts"] if "function_call" in p]
        investigation.log(
            "llm", self.name, {}, f"asked for {', '.join(asked)}" if asked else "replied with text",
            llm_call, sent=conversation[-1], received=received, tokens=tokens, model=response.model,
            ms=(time.perf_counter() - started) * 1000)
        return response
