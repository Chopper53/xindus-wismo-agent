"""Plain-text rendering of a pipeline result for the terminal."""

from __future__ import annotations

import textwrap

from .pipeline import Result

ICON = {"AUTO_SEND": "SEND", "HUMAN_REVIEW": "REVIEW", "ESCALATE": "ESCALATE"}


def render(result: Result, verbose: bool = False) -> str:
    v, d, dec = result.verdict, result.truth, result.decision
    lines = [
        f"Shipment : {v.shipment_id or '-'}    Status: {v.status}    Agent: {v.author}",
        f"Decision : {ICON[dec.action.value]}  (partner draft: {dec.partner_draft.value})",
    ]
    lines += [f"           - {r}" for r in dec.reasons]
    if d.bottleneck:
        lines.append(f"Bottleneck: {d.bottleneck.step} | held by {d.bottleneck.holder} | {d.bottleneck.reason}")
    lines += [f"Note     : {n}" for n in result.notes]

    for audience, draft in v.drafts.items():
        if draft.text:
            lines.append(f"\n[{audience}]  cites {', '.join(draft.cited_ids) or '-'}")
            lines += textwrap.wrap(draft.text, 100, initial_indent="  ", subsequent_indent="  ")

    if verbose:
        lines.append("\nEvidence:")
        lines += [f"  {e.id:4} {e.to_dict().get('date', ''):7} {e.text}" for e in (*d.facts, *d.unknowns)]
        lines.append("\nChecks:")
        lines += [f"  {'ok  ' if c.passed else 'FAIL'} {c.severity:4} {c.name} {c.detail}" for c in result.checks]
        lines.append("\nTool calls: " + " -> ".join(
            c["tool"] + (f"({c['args'].get('partner') or c['args'].get('reference', '')})" if c["args"] else "")
            for c in result.tool_calls))
    return "\n".join(lines)
