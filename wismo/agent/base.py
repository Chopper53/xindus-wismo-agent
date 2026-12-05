"""Pieces shared by the LLM agents."""

from __future__ import annotations

from collections.abc import Callable

from ..domain import Verdict

# The guard, handed to the agent: returns the hard-check problems with a verdict (empty list = accepted).
Review = Callable[[Verdict], list[str]]

MAX_REVISIONS = 1  # one fix-up attempt; if the agent still fails, the case goes to a human

# Every LLM call is bounded, so one silent server can never hang a customer's case (it once hung an eval run
# for 50 minutes). Both agents use these limits; worst case one message waits about 5.5 minutes, then the
# pipeline falls back (template reply, or a person).
ATTEMPT_TIMEOUT_S = 75   # one call
MAX_RETRIES = 3          # after the first attempt: 4 attempts at most


class AgentError(RuntimeError):
    """The agent could not produce a verdict (refusal, turn limit, API error)."""


def rejection(problems: list[str]) -> dict:
    """What the agent is told when the guard rejects its verdict."""
    return {"accepted": False, "problems": problems,
            "instruction": "Fix exactly these problems, keep everything else, and call submit_verdict again."}


def submit_outcome(problems: list[str], last_try: bool) -> str:
    """How a submit_verdict attempt is recorded in the trace."""
    if not problems:
        return "accepted"
    prefix = "still failing, no retries left" if last_try else "rejected by guard, sent back to fix"
    return f"{prefix}: {'; '.join(problems)}"
