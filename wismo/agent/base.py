"""Pieces shared by the LLM agents."""

from __future__ import annotations

from collections.abc import Callable

from ..domain import Verdict

# The guard, handed to the agent: returns the hard-check problems with a verdict (empty list = accepted).
Review = Callable[[Verdict], list[str]]

MAX_REVISIONS = 1  # one fix-up attempt; if the agent still fails, the case goes to a human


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
