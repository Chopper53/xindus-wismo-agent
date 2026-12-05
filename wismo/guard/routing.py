"""Two decisions in plain code over rules.yaml (the model never decides its own routing):

  1. the customer reply: AUTO_SEND once the guard passes it, unless the case is critical
     (ESCALATE: a person writes it) or the system is degraded (HUMAN_REVIEW: a person glances first);
  2. the parcel: an ops task when a partner must be chased. Routine chases are sent automatically;
     the ones in `person_task_on` need a person to act. A task never holds the customer's reply back.
"""

from __future__ import annotations

from collections.abc import Sequence

from ..config import Rules
from ..domain import Action, CheckResult, Decision, Diagnosis, PartnerDraft, Task, TaskKind


def decide(truth: Diagnosis, checks: list[CheckResult], message: str, rules: Rules,
           extra_flags: Sequence[str] = (), agent_escalation: str = "", handover: str = "",
           contact_count: int = 1, open_case: str = "") -> Decision:
    """`agent_escalation` (the agent's judgement) and `handover` (the router's) both hand the reply to a
    person; either can only make routing stricter, never looser. `contact_count`: this chat's turns about
    this shipment, this one included. `open_case`: an earlier case in this chat that a person still holds
    (sticky: once a chat raised something critical, later messages go to that person too, until resolved)."""
    policy = rules.routing
    flags = [*truth.flags, *extra_flags]

    critical = [f"flag {f}" for f in flags if f in policy["person_replies_on"]]
    critical += [f"hard check failed: {c.name} ({c.detail})" for c in checks if not c.passed and c.severity == "hard"]
    critical += [f"customer mentioned '{w}'" for w in rules.sensitive_words_in(message)]
    critical += [f"router: {handover}"] if handover else []
    critical += [f"agent asked for a person: {agent_escalation}"] if agent_escalation else []
    critical += [f"this chat already has a case with a person: {open_case}"] if open_case else []
    if truth.shipment_id and contact_count >= policy["repeat_contact_after"]:
        critical.append(f"repeat contact: turn {contact_count} about {truth.shipment_id} in this chat")

    review = [f"flag {f}" for f in flags if f in policy["review_on"]]
    notes = [f"soft check: {c.name} ({c.detail})" for c in checks if not c.passed and c.severity == "soft"]

    if critical:
        action, reasons = Action.ESCALATE, critical + review
    elif review:
        action, reasons = Action.HUMAN_REVIEW, review
    else:
        action, reasons = Action.AUTO_SEND, ["guard passed, nothing critical"]

    task = parcel_task(truth, flags, rules)
    partner_draft = (PartnerDraft.NONE if not truth.contact or task is None else
                     PartnerDraft.QUEUE_FOR_APPROVAL if task.kind is TaskKind.PERSON else PartnerDraft.SEND)
    return Decision(action, reasons, partner_draft, task, notes)


def parcel_task(truth: Diagnosis, flags: Sequence[str], rules: Rules) -> Task | None:
    """What someone (or the system) must do about the parcel itself, separate from the customer reply."""
    needs_person = [f for f in flags if f in rules.routing["person_task_on"]]
    if not truth.contact and not needs_person:
        return None
    return Task(kind=TaskKind.PERSON if needs_person else TaskKind.AUTO, why=needs_person,
                flags=[f for f in flags if f != "AGENT_FALLBACK"],
                partner=truth.contact and rules.partner_label(truth.contact), reference=truth.contact_reference,
                ask=truth.partner_ask, next_action=truth.next_action)
