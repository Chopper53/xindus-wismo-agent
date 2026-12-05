"""The simple ops view (/ops): each case in plain words for a non-technical support person.

No flags, check names, tokens or model names: what is happening, why it needs a person, the drafted
reply, and the parcel task (chase a partner) with its message. The technical portal (/ops/tech) shows everything.

A case can need a person for two separate reasons: the customer reply (only critical cases) or the parcel
(a task, e.g. customs needs documents). The reply is never held back for a parcel task.
"""

from __future__ import annotations

STATUS = {  # status -> (headline, tone)
    "ON_TRACK": ("On its way", "good"),
    "DELIVERED": ("Delivered", "good"),
    "DELAYED": ("Running late", "bad"),
    "MISSED_CONNECTION": ("Missed its planned flight", "warn"),
    "HELD_IN_CUSTOMS": ("Held at customs", "bad"),
    "DELIVERY_EXCEPTION": ("Problem at delivery", "bad"),
    "NEEDS_VERIFICATION": ("Partners disagree or did not answer", "warn"),
    "NOT_FOUND": ("Shipment number not found", "warn"),
    "NO_REFERENCE": ("No shipment number given", "neutral"),
    "OFF_TOPIC": ("Not about a shipment", "neutral"),
}
FLAGS = {
    "CUSTOMS_HOLD": "The parcel is held at customs",
    "CONFLICT": "Partners report conflicting information",
    "PARTNER_UNAVAILABLE": "A partner's tracking system did not respond",
    "SEVERELY_OVERDUE": "It is well past the promised delivery date",
    "HANDOVER_UNCONFIRMED": "FedEx has not confirmed it received the parcel",
    "OVERDUE": "A step is taking longer than usual",
    "PROMISE_AT_RISK": "It may miss the promised delivery date",
    "MISSED_CONNECTION": "It missed its planned flight",
    "STALE_DATA": "Tracking has not updated recently",
    "DATA_GAP": "A tracking step is missing",
    "DELIVERY_EXCEPTION": "Something went wrong at delivery",
    "AGENT_FALLBACK": "The AI assistant was unavailable, so a standard reply was drafted",
    "UNKNOWN_EVENT": "A partner sent a tracking update we don't recognise (it could mean returned or lost)",
}
DATA_TRUST = {  # how far the tracking data can be trusted, apart from whether the parcel is late
    "fresh": "",
    "stale": "The partner's tracking has gone quiet: the data may be late, not just the parcel",
    "incomplete": "A tracking step is missing from a partner's data",
    "unavailable": "A partner's tracking system is not answering",
    "conflicting": "Partners' tracking data contradicts itself",
    "unrecognised": "A partner sent a tracking code we don't recognise",
}
TOPIC = {"small_talk": "Small talk", "off_topic": "Off-topic", "gibberish": "Unclear message",
         "abuse": "Upset customer", "other_request": "Change request"}
NEEDS_YOU = {"awaiting_review", "escalated", "failed"}  # the customer reply waits for a person
UNDERSTOOD = {  # router intent -> what the customer is doing, in plain words
    "tracking": "Asking where their parcel is",
    "small_talk": "Saying hello or thanks",
    "off_topic": "Asking about something unrelated to shipping",
    "gibberish": "Sent a message that doesn't make sense",
    "abuse": "Upset, rude or threatening",
    "other_request": "Wants something changed (address, refund, cancellation…)",
}


def understood(route: dict) -> dict | None:
    """How the assistant read the message (the router's typed answer), for a non-technical reader."""
    if not route:
        return None
    confidence = route.get("confidence") or 0
    if route.get("source") == "fallback":
        sure = "The message checker was unavailable, so the assistant took the careful path"
    elif route.get("source") == "keywords":
        sure = "Read with simple keyword rules (the AI message checker is off)"
    else:
        sure = ("Very sure" if confidence >= 0.9 else "Fairly sure" if confidence >= 0.8 else
                "Not sure, so the assistant took the careful path") + f" ({round(confidence * 100)}%)"
    did = ("Answered with a standard reply; no tracking lookup was needed" if route.get("path") == "quick_reply" else
           "Checked the shipment with all partners, then passed it to a person" if route.get("handover") else
           "Checked the shipment with all partners and drafted a reply")
    return {"what": UNDERSTOOD.get(route.get("intent") or "", "Unclear"), "sure": sure, "did": did,
            "careful": confidence < 0.8 or route.get("source") != "jev"}


def plain_reason(reason: str) -> str:
    """One routing reason, as a sentence for a support person."""
    kind, _, rest = reason.partition(": ")
    if reason.startswith("flag "):
        return FLAGS.get(reason[5:], "A tracking warning was raised")
    if reason.startswith("customer mentioned"):
        return "The customer " + reason[len("customer "):].replace("'", "“", 1).replace("'", "”", 1)
    if kind == "router":
        return rest[:1].upper() + rest[1:]
    if kind == "agent asked for a person":
        return f"The assistant suggests a person: {rest}"
    if kind == "repeat contact":
        return "The customer has asked about this parcel " + rest.split()[1] + " times in this chat"
    if reason.startswith("hard check failed"):
        return "The drafted reply did not pass a safety check: please read it carefully before sending"
    if reason.startswith("soft check failed"):
        return "The drafted reply needs a quick read (wording or length)"
    return reason


def why_you(reasons: list[str]) -> list[str]:
    """Plain reasons, the ones about the customer (upset, asked for a refund) first, then the parcel."""
    about_customer = [r for r in reasons if not r.startswith(("flag ", "hard check", "soft check"))]
    rest = [r for r in reasons if r not in about_customer]
    return list(dict.fromkeys(plain_reason(r) for r in about_customer + rest))


def parcel_task(task: dict | None, state: str, partner: dict | None) -> dict | None:
    """The parcel's to-do, in plain words. `state`: open (a person acts) | auto (routine, sent) | done."""
    if not task:
        return None
    person = task["kind"] == "person"
    if state == "linked":
        return {"state": state, "person": False, "title": "Already being handled in an earlier case for this parcel",
                "why": [], "ask": "", "partner": None}
    title = (f"Act on this parcel with {task['partner']}" if person and task.get("partner") else
             "Act on this parcel" if person else f"Routine check sent to {task['partner']}")
    return {"state": state, "person": person, "title": title,
            "why": [FLAGS.get(f, f) for f in (task["why"] if person else task["flags"])],
            "ask": task.get("ask") or "", "partner": partner}


def inbox_item(case, chat: list[dict], others_open: int = 0) -> dict:
    r = case.result or {}
    status = r.get("status") or ("PROCESSING" if case.state == "processing" else "")
    headline, tone = STATUS.get(status, ("Working on it…" if case.state == "processing" else "Could not process", "neutral"))
    journey = r.get("journey") or []
    last = next((j for j in reversed(journey) if j["done"]), None)
    bottleneck = r.get("bottleneck") or {}
    detail = bottleneck.get("reason") or (f"Last update: {last['label'].lower()} on {last['date']}." if last else "")
    drafts, decision, route = r.get("drafts") or {}, r.get("decision") or {}, r.get("route") or {}
    sent = [m["text"] for m in chat if m["sender"] == "xindus"]
    partner = {"name": r.get("contact"), "text": (drafts.get("partner") or {}).get("text", ""),
               "state": case.partner_state} if r.get("contact") else None
    task_state = getattr(case, "task_state", "none")
    return {
        "id": case.id, "created": case.created, "state": case.state,
        "needs_you": case.state in NEEDS_YOU,          # the reply waits for a person
        "task_open": task_state == "open",             # the parcel waits for a person
        "task": parcel_task(decision.get("task"), task_state, partner),
        "customer_message": case.message, "shipment_id": r.get("shipment_id"),
        "headline": headline, "tone": tone, "detail": detail,
        "progress": [{"label": j["label"], "done": j["done"], "current": j["current"], "date": j["date"]} for j in journey]
                    if status not in ("OFF_TOPIC", "NO_REFERENCE", "NOT_FOUND") else [],
        "data_note": DATA_TRUST.get(r.get("data_trust") or "", ""),
        "unknowns": [u["text"] for u in r.get("unknowns") or [] if not u["text"].startswith("The message has no")],
        "next_step": r.get("next_action") or "",
        "topic": TOPIC.get(route.get("intent") or "", ""),
        "why_you": why_you(decision.get("reasons", [])) if case.state in NEEDS_YOU else [],
        "reply_draft": (drafts.get("consumer") or {}).get("text", ""),
        "auto_reply": case.state == "auto_sent",
        "seller_note": (drafts.get("seller") or {}).get("text", ""),
        "partner": partner,
        "conversation": chat[-12:],
        "last_reply": sent[-1] if sent else "",
        "error": bool(r.get("error")),
        "understood": understood(route),
        "parts": getattr(case, "parts", 1),
        "focus": getattr(case, "focus", ""),
        "others_open": others_open,
    }
