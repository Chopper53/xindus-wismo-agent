"""Gemini agent: a read-only tool loop that ends when Gemini calls submit_verdict (and the guard accepts it).

In case-file mode a normal enquiry takes one call; see config.AGENT_MODE.

Every call to Gemini is recorded twice, for audit:
  - in Langfuse, as a generation with the full conversation sent and the full response received
  - in the investigation log, as an "llm" entry the ops dashboard shows (what we sent, what came back)
"""

from __future__ import annotations

import os
import time
from collections.abc import Sequence
from typing import Any

from google import genai
from google.genai import errors, types

from .. import tracing
from ..config import AGENT_MODE, GEMINI_MODEL, MAX_AGENT_TURNS
from ..domain import Verdict
from .base import MAX_REVISIONS, AgentError, Review, rejection, submit_outcome
from .prompts import NUDGE, PROMPT_VERSION, SYSTEM_PROMPTS, user_prompt
from .tools import Investigation, tool_schemas

RETRY_CODES = {429, 500, 503}  # rate limit / overloaded: worth a short retry
RETRIES = 4  # waits 2s, 4s, 8s between attempts
TEMPERATURE = 0.2


def make_config(mode: str) -> types.GenerateContentConfig:
    tools = types.Tool(function_declarations=[
        types.FunctionDeclaration(name=t["name"], description=t["description"],
                                  parameters_json_schema=t["input_schema"])
        for t in tool_schemas(mode)
    ])
    return types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPTS[mode],
        tools=[tools],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),  # we run the tools
        temperature=TEMPERATURE,
    )


def view(content: types.Content) -> dict:
    """A readable copy of one message (drops binary thought signatures)."""
    parts: list[dict[str, Any]] = []
    for part in content.parts or []:
        if part.function_call:
            parts.append({"function_call": {"name": part.function_call.name, "args": dict(part.function_call.args or {})}})
        elif part.function_response:
            parts.append({"function_response": {"name": part.function_response.name,
                                                "response": part.function_response.response}})
        elif part.text and not part.thought:
            parts.append({"text": part.text})
    return {"role": content.role, "parts": parts}


class GeminiAgent:
    name = "gemini"

    def __init__(self, client: genai.Client | None = None, mode: str = AGENT_MODE):
        self.client = client or genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        self.mode, self.config = mode, make_config(mode)

    def run(self, message: str, investigation: Investigation, reference: str | None = None,
            review: Review | None = None, history: Sequence[dict] = ()) -> Verdict:
        with tracing.observation("gemini-agent", as_type="agent", metadata={"mode": self.mode},
                                 input={"message": message, "earlier_reference": reference}) as agent:
            verdict = self._loop(message, investigation, reference, review, history)
            agent.update(output={"status": verdict.status,
                                 "drafts": {a: d.text for a, d in verdict.drafts.items()}})
            return verdict

    def _loop(self, message: str, investigation: Investigation, reference: str | None,
              review: Review | None, history: Sequence[dict] = ()) -> Verdict:
        case_file = investigation.ensure_diagnosis().to_dict() if self.mode == "casefile" else None
        prompt = user_prompt(message, investigation.network.now, reference, case_file, history)
        contents: list[types.Content] = [types.Content(role="user", parts=[types.Part(text=prompt)])]
        revisions = 0

        for llm_call in range(1, MAX_AGENT_TURNS + 1):
            response = self._call(contents, llm_call, investigation)
            if not response.candidates or not response.candidates[0].content:
                raise AgentError(f"Gemini returned no content ({response.prompt_feedback})")
            contents.append(response.candidates[0].content)  # keeps Gemini's thought signatures

            calls = response.function_calls or []
            if not calls:
                contents.append(types.Content(role="user", parts=[types.Part(text=NUDGE)]))
                continue

            replies = []
            for call in calls:
                args = dict(call.args or {})
                if call.name == "submit_verdict":
                    verdict = Verdict.from_tool_input(args, author=self.name)
                    last_try = revisions >= MAX_REVISIONS
                    with tracing.observation("guard-review", as_type="guardrail", input=args) as guard:
                        problems = review(verdict) if review else []
                        outcome = submit_outcome(problems, last_try)
                        guard.update(output={"outcome": outcome, "problems": problems})
                    investigation.log("submit", "submit_verdict", {"status": verdict.status}, outcome, llm_call,
                                      verdict=args)
                    if not problems or last_try:
                        return verdict  # if it still fails, the final checks escalate it
                    revisions += 1
                    output = rejection(problems)
                else:
                    output = investigation.dispatch(call.name, args, llm_call)
                replies.append(types.Part.from_function_response(name=call.name, response={"result": output}))
            contents.append(types.Content(role="user", parts=replies))

        raise AgentError(f"No verdict after {MAX_AGENT_TURNS} turns")

    def _call(self, contents: list[types.Content], llm_call: int, investigation: Investigation):
        conversation = [view(c) for c in contents]
        started = time.perf_counter()
        with tracing.observation(f"gemini-call-{llm_call}", as_type="generation", model=GEMINI_MODEL,
                                 input={"system": self.config.system_instruction, "messages": conversation},
                                 model_parameters={"temperature": TEMPERATURE},
                                 metadata={"mode": self.mode, "prompt_version": PROMPT_VERSION}) as generation:
            response = self._generate(contents)
            usage = response.usage_metadata
            tokens = {"input": (usage.prompt_token_count or 0) if usage else 0,
                      "output": (usage.candidates_token_count or 0) if usage else 0}
            received = view(response.candidates[0].content) if response.candidates and \
                response.candidates[0].content else {"parts": []}
            generation.update(output=received, usage_details=tokens)

        asked = [p["function_call"]["name"] for p in received["parts"] if "function_call" in p]
        investigation.log(
            "llm", self.name, {}, f"asked for {', '.join(asked)}" if asked else "replied with text",
            llm_call, sent=conversation[-1], received=received, tokens=tokens, model=GEMINI_MODEL,
            ms=(time.perf_counter() - started) * 1000)
        return response

    def _generate(self, contents: list[types.Content]):
        for attempt in range(RETRIES):
            try:
                return self.client.models.generate_content(model=GEMINI_MODEL, contents=contents, config=self.config)
            except errors.APIError as exc:
                if exc.code not in RETRY_CODES or attempt == RETRIES - 1:
                    raise AgentError(f"Gemini API error: {exc}") from exc
                time.sleep(2 * 2 ** attempt)  # 2s, 4s
            except Exception as exc:  # network errors etc.: no answer, let the pipeline fall back
                raise AgentError(f"Gemini API error: {exc}") from exc
