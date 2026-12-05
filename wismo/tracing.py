"""Optional Langfuse tracing: one trace per customer message.

Set LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY and LANGFUSE_HOST (or LANGFUSE_BASE_URL) to turn it on.
Without them every function here does nothing, so the project runs with no Langfuse account.
Tracing must never break an enquiry: if Langfuse is unreachable, these calls log and carry on.

Trace layout (what you see in Langfuse):
  handle-enquiry                     the message in, the routing decision out
    guard-diagnosis   (chain)        plain-code ground truth; partner API calls inside as tools
    gemini-agent      (agent)
      gemini-call-N   (generation)   full input sent to Gemini and full output, with tokens
      <tool>          (tool)         each tool Gemini asked for, with arguments and result
      guard-review    (guardrail)    each submitted verdict: accepted or sent back
    final-checks      (guardrail)    the 10 checks
    routing           (span)         auto-send / review / escalate and why
"""

from __future__ import annotations

import logging
import os
from contextlib import ExitStack, contextmanager, nullcontext
from functools import cache

from . import config  # noqa: F401  (loads .env before we read the keys)

os.environ.setdefault("LANGFUSE_HOST", os.getenv("LANGFUSE_BASE_URL", ""))
ENABLED = bool(os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY"))
log = logging.getLogger(__name__)

if ENABLED:
    from langfuse import get_client, propagate_attributes


class _NoOp:
    def update(self, **_):
        pass


@contextmanager
def observation(name: str, as_type: str = "span", **fields):
    """A Langfuse observation (span, generation, tool, ...) around a block. Call .update(output=...)."""
    with ExitStack() as stack:
        obs = _NoOp()
        if ENABLED:
            try:
                obs = stack.enter_context(get_client().start_as_current_observation(  # type: ignore[call-overload]
                    name=name, as_type=as_type, **fields))  # as_type is chosen at run time
            except Exception as exc:  # noqa: BLE001
                log.warning("Langfuse observation %s not recorded: %s", name, exc)
        yield obs


def trace_attributes(**attributes):
    """Tags every observation inside it (session id, tags, trace name, metadata)."""
    if not ENABLED:
        return nullcontext()
    try:
        return propagate_attributes(**attributes)
    except Exception as exc:  # noqa: BLE001
        log.warning("Langfuse attributes not set: %s", exc)
        return nullcontext()


@cache
def _project_url() -> str | None:
    """Looked up once (one API call); None if Langfuse cannot be reached."""
    try:
        project_id = get_client().api.projects.get().data[0].id
        return f"{os.environ['LANGFUSE_HOST'].rstrip('/')}/project/{project_id}"
    except Exception as exc:  # noqa: BLE001
        log.warning("Langfuse unreachable, no trace links: %s", exc)
        return None


def trace_url() -> str | None:
    """Link to the current trace in the Langfuse UI (None if tracing is off or unreachable)."""
    if not ENABLED or not (project := _project_url()):
        return None
    try:
        return f"{project}/traces/{get_client().get_current_trace_id()}"
    except Exception:  # noqa: BLE001
        return None


def score(name: str, value: float | str, comment: str | None = None) -> None:
    if ENABLED:
        try:
            get_client().score_current_trace(name=name, value=value, comment=comment)
        except Exception as exc:  # noqa: BLE001
            log.warning("Langfuse score failed: %s", exc)


def flush() -> None:
    if ENABLED:
        try:
            get_client().flush()
        except Exception as exc:  # noqa: BLE001
            log.warning("Langfuse flush failed: %s", exc)
