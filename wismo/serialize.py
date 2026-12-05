"""A pipeline result as JSON for the screens and the API (one shape, used by /ops and /ops/tech)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .domain import JOURNEY, fmt_day
from .guard.checks import FAMILY_OF

if TYPE_CHECKING:
    from .pipeline import Pipeline, Result

OPTIONAL = {"US_CUSTOMS_FILED", "CARRIER_IN_TRANSIT"}  # journey steps not shown when skipped


def result_to_json(result: Result, pipeline: Pipeline) -> dict:
    v, d, dec, rules = result.verdict, result.truth, result.decision, pipeline.rules
    reached = {e.milestone.value: e for e in d.timeline}
    return {
        "agent": result.agent or v.author,
        "route": result.route and result.route.model_dump(mode="json"),
        "trace_url": result.trace_url,
        "flow": result.flow,
        "shipment_id": d.shipment_id,
        "status": d.status.value,
        "agent_status": v.status,
        "decision": {"action": dec.action.value, "reasons": dec.reasons, "partner_draft": dec.partner_draft.value,
                     "task": dec.task and dec.task.to_dict(), "notes": dec.notes},
        "bottleneck": d.bottleneck and {"step": d.bottleneck.step, "holder": d.bottleneck.holder,
                                        "reason": d.bottleneck.reason},
        "contact": d.contact and rules.partner_label(d.contact),
        "next_action": d.next_action,
        "flags": d.flags,
        "data_trust": d.data_trust,
        "journey": [{"label": rules.label(m.value), "done": m.value in reached, "current": d.current_step is m,
                     "date": fmt_day(reached[m.value].at) if m.value in reached else None}
                    for m in JOURNEY if m.value not in OPTIONAL],
        "drafts": {a: {"text": dr.text, "cited_ids": dr.cited_ids} for a, dr in v.drafts.items()},
        "facts": [e.to_dict() for e in d.facts],
        "unknowns": [e.to_dict() for e in d.unknowns],
        "checks": [{"name": c.name, "family": FAMILY_OF.get(c.name, ""), "passed": c.passed, "severity": c.severity,
                    "detail": c.detail}
                   for c in result.checks],
        "tool_calls": result.tool_calls,
        "notes": result.notes,
    }
