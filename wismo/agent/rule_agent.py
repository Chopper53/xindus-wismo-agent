"""Offline agent: same tools, same verdict format, but fixed templates instead of an LLM.

Used when no API key is set, and as the fallback when the Claude agent fails. Because every
sentence is built from a diagnosis fact, its output passes the guard checks by construction.
"""

from __future__ import annotations

from ..domain import Diagnosis, Draft, Event, Status, Verdict, fmt_day
from ..partners import extract_reference, malformed_reference
from .tools import Investigation


class RuleAgent:
    name = "rules"
    mode = "casefile"  # uses the case file when the pipeline hands one over

    def run(self, message: str, investigation: Investigation, reference: str | None = None,
            review=None, history=()) -> Verdict:  # templates are grounded by construction; no review loop needed
        d = investigation.diagnosis or investigation.run_all(extract_reference(message) or reference)
        writer = _Templates(d, investigation)
        drafts = {
            "consumer": writer.consumer(asked_for_human=bool(investigation.rules.sensitive_words_in(message)),
                                        malformed=malformed_reference(message)),
            "seller": writer.seller(),
            "partner": writer.partner(),
        }
        cited = {i for draft in drafts.values() for i in draft.cited_ids}
        return Verdict(
            shipment_id=d.shipment_id,
            status=d.status.value,
            fact_ids=[f.id for f in d.facts if f.id in cited],
            unknown_ids=[u.id for u in d.unknowns],
            next_action=d.next_action,
            drafts=drafts,
            author=self.name,
        )


class _Draft:
    """Collects sentences together with the evidence ids each one relies on."""

    def __init__(self):
        self.sentences: list[str] = []
        self.ids: list[str] = []

    def say(self, text: str, *ids: str | None) -> None:
        self.sentences.append(text)
        self.ids += [i for i in ids if i and i not in self.ids]

    def build(self) -> Draft:
        return Draft(" ".join(self.sentences), self.ids)


class _Templates:
    def __init__(self, d: Diagnosis, investigation: Investigation):
        self.d, self.rules = d, investigation.rules
        self.ev = d.evidence()
        self.key = d.key_facts

    def day(self, role: str) -> str:
        at = self.ev[self.key[role]].at
        assert at is not None, f"fact {role} has no date"  # roles used here are always dated
        return fmt_day(at)

    def event(self, role: str) -> Event:
        event_id = self.ev[self.key[role]].event_ids[0]
        return next(e for e in self.d.timeline if e.id == event_id)

    def where(self, role: str) -> str:
        event = self.event(role)
        return f"{self.rules.label(event.milestone.value)} ({event.location}) on {fmt_day(event.at)}"

    # ---- consumer ---------------------------------------------------------------------------
    def consumer(self, asked_for_human: bool, malformed: str | None = None) -> Draft:
        d, k, out = self.d, self.key, _Draft()
        sid, reason = d.shipment_id, d.bottleneck.reason if d.bottleneck else ""

        if d.status is Status.NO_REFERENCE and malformed and malformed.isdigit():  # a bare number: ask, never assume
            out.say(f"Did you mean XD-{malformed}? Xindus numbers start with XD- (for example XD-12345). "
                    "Please send it with the XD- prefix, or your 12-digit FedEx tracking number."
                    if len(malformed) == 5 else
                    f"I couldn't match {malformed} to a shipment. Xindus numbers are XD- followed by 5 digits "
                    "(for example XD-12345), and FedEx tracking numbers have 12 digits. Could you check it?", "U1")
            return out.build()
        if d.status is Status.NO_REFERENCE and malformed:  # never guess the closest match
            out.say(f"{malformed} doesn't look complete: Xindus numbers are XD- followed by 5 digits "
                    "(for example XD-12345). Could you check it, or send your 12-digit FedEx tracking number?", "U1")
            return out.build()
        if d.status is Status.NO_REFERENCE:
            out.say("Happy to help! Please share your Xindus shipment number (it starts with XD-) "
                    "or your FedEx tracking number so I can look it up.", "U1")
            return out.build()
        if d.status is Status.NOT_FOUND:
            out.say(f"I couldn't find a shipment with the number {d.reference}. Could you double-check it? "
                    "Xindus numbers start with XD-, and FedEx numbers have 12 digits.", "U1")
            return out.build()

        status = d.status
        if status is Status.DELIVERED:
            out.say(f"Your parcel {sid} was delivered: {self.where('current')}.", k["current"])
        elif status is Status.ON_TRACK:
            out.say(f"Your parcel {sid} is on its way. Latest update: {self.where('current')}.", k["current"])
            if "next_step" in k:
                out.say(self.ev[k["next_step"]].text.replace("Next expected step", "Next step") + ".", k["next_step"])
        elif status is Status.DELAYED:
            out.say(f"Your parcel {sid} is taking longer than usual. "
                    f"Last confirmed update: {self.where('current')}.", k["current"])
        elif status is Status.MISSED_CONNECTION:
            out.say(f"Your parcel {sid} missed its planned flight on {self.day('exception')}. "
                    "We are confirming the next available flight.", k["exception"])
        elif status is Status.HELD_IN_CUSTOMS:
            out.say(f"Your parcel {sid} has been held by US customs since {self.day('exception')} ({reason}).",
                    k["exception"])
        elif status is Status.DELIVERY_EXCEPTION:
            out.say(f"FedEx could not deliver your parcel {sid} on {self.day('exception')}: {reason}.",
                    k["exception"])
        else:  # NEEDS_VERIFICATION: we deliberately do not state a location we cannot trust
            out.say(f"We are double-checking the latest status of your parcel {sid} "
                    "with our partners before giving you an update.")

        if "late" in k:
            out.say("It arrived later than promised, and we are sorry for the wait.", k["late"])
        if "overdue" in k or d.status in (Status.HELD_IN_CUSTOMS, Status.DELIVERY_EXCEPTION):
            out.say("Our team is following up with the partner handling it.", k.get("overdue"))
        if "risk" in k:
            out.say(f"We know you were expecting it by {self.day('promise')}, and we are sorry for the delay.",
                    k["promise"], k["risk"])
        if d.unknowns:
            out.say("Some tracking information is missing or out of date, so we are confirming it "
                    "directly with our partners.", *(u.id for u in d.unknowns))
        if asked_for_human:
            out.say("I've passed your request to a colleague, who will get back to you.")
        if d.status is not Status.DELIVERED:
            out.say("We'll message you as soon as there is an update.")
        return out.build()

    # ---- seller -----------------------------------------------------------------------------
    def seller(self) -> Draft:
        d, k, out = self.d, self.key, _Draft()
        if d.status in (Status.NO_REFERENCE, Status.NOT_FOUND):
            out.say(f"A customer enquiry could not be matched to a shipment. {d.unknowns[0].text}", "U1")
            return out.build()

        out.say(f"Update on Xindus shipment {d.shipment_id}: status {d.status.value}.")
        if "current" in k:
            label = "Latest reported event (disputed)" if "CONFLICT" in d.flags else "Current step"
            out.say(f"{label}: {self.where('current')}.", k["current"])
        if d.bottleneck:
            out.say(f"Bottleneck: {d.bottleneck.step}, held by {d.bottleneck.holder}. {d.bottleneck.reason}.",
                    k.get("exception"))
        if "overdue" in k:
            out.say(self.ev[k["overdue"]].text + ".", k["overdue"])
        if "risk" in k:
            out.say(f"Promised delivery {self.day('promise')}: {self.ev[k['risk']].text.lower()}.",
                    k["promise"], k["risk"])
        if d.unknowns:
            out.say("Open questions: " + " ".join(u.text for u in d.unknowns), *(u.id for u in d.unknowns))
        out.say(f"Next step: {d.next_action}")
        return out.build()

    # ---- partner ----------------------------------------------------------------------------
    def partner(self) -> Draft:
        d, out = self.d, _Draft()
        if not d.contact:
            return out.build()
        out.say(f"Hello team, regarding your reference {d.contact_reference} (Xindus shipment {d.shipment_id}).")
        out.say(d.partner_ask)
        if "current" in self.key:
            out.say(f"The latest event we hold: {self.where('current')}.", self.key["current"])
        return out.build()
