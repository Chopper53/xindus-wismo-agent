"""Rebuild one clean timeline from partner data and say what is wrong. Plain code, no LLM.

Order of work:
  1. collect events from the partners that answered; note who was not checked or did not answer
  2. sort, de-duplicate, turn each event into a citable fact
  3. look for contradictions and missing steps
  4. find where the parcel is, compare with where it should be (rules.yaml), name the bottleneck
  5. flag stale feeds and a promised date at risk
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

from .config import Rules
from .domain import RANK, Bottleneck, Diagnosis, Event, Evidence, Status
from .domain import Milestone as M
from .partners import CODE_MAP, PARTNER_REF, PARTNERS, PartnerResponse, Shipment

# Which partner reports each milestone.
REPORTER = {milestone: partner for partner, codes in CODE_MAP.items() for milestone in codes.values()}
OPTIONAL_STEPS = {M.US_CUSTOMS_FILED, M.CARRIER_IN_TRANSIT}  # may legitimately be skipped
CONFLICT_TOLERANCE = timedelta(hours=1)
DUPLICATE_WINDOW = timedelta(minutes=10)
# When several flags apply, the partner ask follows this priority.
ASK_PRIORITY = ["UNKNOWN_EVENT", "CONFLICT", "CUSTOMS_HOLD", "HANDOVER_UNCONFIRMED", "MISSED_CONNECTION", "DELIVERY_EXCEPTION",
                "PARTNER_UNAVAILABLE", "OVERDUE", "STALE_DATA", "DATA_GAP"]


def no_reference() -> Diagnosis:
    return Diagnosis(None, Status.NO_REFERENCE, unknowns=[Evidence(
        "U1", "The message has no shipment number (Xindus number or FedEx tracking number).")])


def not_found(reference: str) -> Diagnosis:
    return Diagnosis(None, Status.NOT_FOUND, reference=reference,
                     unknowns=[Evidence("U1", f"No Xindus shipment matches the number {reference}.")])


def diagnose(shipment: Shipment, results: dict[str, PartnerResponse | Exception],
             rules: Rules, now: datetime) -> Diagnosis:
    """`results` holds what the agent gathered: a response or the error per partner it queried."""
    return _Diagnoser(shipment, results, rules, now).run()


class _Diagnoser:
    def __init__(self, shipment: Shipment, results: dict, rules: Rules, now: datetime):
        self.s, self.results, self.rules, self.now = shipment, results, rules, now
        self.d = Diagnosis(shipment.id, Status.ON_TRACK, reference=shipment.id)
        self.fact_of_event: dict[str, str] = {}
        self.unavailable: set[str] = set()
        self.gap_partners: list[str] = []
        self.unrecognised: list[tuple[str, dict]] = []  # (partner, raw event) with a code we cannot map

    # ---- evidence helpers -------------------------------------------------------------------
    def fact(self, text: str, at: datetime | None = None, event_ids: tuple[str, ...] = (), role: str = "") -> str:
        fid = f"F{len(self.d.facts) + 1}"
        self.d.facts.append(Evidence(fid, text, at, event_ids))
        if role:
            self.d.key_facts[role] = fid
        return fid

    def unknown(self, text: str, flag: str, at: datetime | None = None) -> None:
        self.d.unknowns.append(Evidence(f"U{len(self.d.unknowns) + 1}", text, at))
        self.flag(flag)

    def flag(self, flag: str) -> None:
        if flag and flag not in self.d.flags:
            self.d.flags.append(flag)

    def label(self, milestone: M | str) -> str:
        return self.rules.label(getattr(milestone, "value", milestone))

    def partner(self, partner: str) -> str:
        return self.rules.partner_label(partner)

    # ---- pipeline ---------------------------------------------------------------------------
    def run(self) -> Diagnosis:
        timeline = self.collect()
        promise = self.promise_fact()
        if not timeline and self.unrecognised:
            self.d.status = Status.NEEDS_VERIFICATION
            return self.finish(contact=self.unrecognised[-1][0])
        if not timeline:
            self.d.status = Status.NEEDS_VERIFICATION
            self.unknown("No partner returned any tracking events for this shipment.", "DATA_GAP")
            return self.finish(contact=None)

        conflicts = self.find_conflicts(timeline)
        journey = [e for e in timeline if e.milestone in RANK]
        current = max(journey, key=lambda e: (RANK[e.milestone], e.at)) if journey else timeline[-1]
        self.d.current_step = current.milestone
        self.d.key_facts["current"] = self.fact_of_event[current.id]
        if not conflicts:
            self.find_gaps(journey, current)

        contact = self.assess(timeline, current, conflicts)
        if self.d.status is not Status.DELIVERED:
            self.check_promise(current, promise)
        contact = self.unrecognised_after(current) or contact
        return self.finish(contact)

    def unrecognised_after(self, current: Event) -> str | None:
        """An unrecognised event at or after the latest known step: the status we computed can't be trusted."""
        newer = [(p, raw) for p, raw in self.unrecognised
                 if not raw.get("time") or datetime.fromisoformat(raw["time"]).astimezone(UTC) >= current.at]
        if not newer:
            return None
        partner, raw = newer[-1]
        self.d.status = Status.NEEDS_VERIFICATION
        self.d.bottleneck = Bottleneck("Unrecognised partner event", "unclear",
                                       f"{self.partner(partner)} reported code {raw['code']}, which we do not "
                                       "recognise", None)
        return partner

    def collect(self) -> list[Event]:
        events: list[Event] = []
        for partner in PARTNERS:
            reference = self.s.refs.get(PARTNER_REF[partner])
            if not reference:
                continue  # partner not involved yet (e.g. no FedEx number before US customs)
            self.d.partners.append(partner)
            result = self.results.get(partner)
            if result is None:
                self.unknown(f"{self.partner(partner)} was not checked for this enquiry.", "DATA_GAP")
            elif isinstance(result, Exception):
                self.unavailable.add(partner)
                self.unknown(f"{self.partner(partner)}'s tracking system could not be reached.", "")
            else:
                events.extend(result.events)
                self.unrecognised += [(partner, raw) for raw in result.unrecognised]

        timeline: list[Event] = []
        for event in sorted(events, key=lambda e: e.at):
            if not any(self.is_duplicate(event, kept) for kept in timeline):
                timeline.append(event)
        for event in timeline:
            text = f"{self.label(event.milestone)} at {event.location}, reported by {self.partner(event.partner)}"
            self.fact_of_event[event.id] = self.fact(text + (f" ({event.note})" if event.note else ""),
                                                     event.at, (event.id,))
        self.d.timeline = timeline
        self.note_unrecognised()
        return timeline

    def note_unrecognised(self) -> None:
        """A partner code we have no mapping for may mean anything (returned, lost, destroyed). It is never
        dropped: it becomes a fact, an unknown, and the UNKNOWN_EVENT flag, which always reaches a person."""
        for partner, raw in self.unrecognised:
            at = datetime.fromisoformat(raw["time"]).astimezone(UTC) if raw.get("time") else None
            note = f": {raw['note']}" if raw.get("note") else ""
            fid = self.fact(f"{self.partner(partner)} reported an event we do not recognise (code {raw['code']})"
                            f"{note}", at, (raw.get("id", ""),))
            self.unknown(f"What {self.partner(partner)}'s event '{raw['code']}' ({fid}) means for the parcel "
                         "is not confirmed yet.", "UNKNOWN_EVENT", at=at)

    @staticmethod
    def is_duplicate(a: Event, b: Event) -> bool:
        return a.milestone == b.milestone and a.location == b.location and abs(a.at - b.at) <= DUPLICATE_WINDOW

    def promise_fact(self) -> date:
        promised = date.fromisoformat(self.s.promised_delivery)
        noon = datetime.combine(promised, time(12), tzinfo=UTC)  # same calendar day in IN and US zones
        self.fact("Promised delivery date given to the customer", noon, role="promise")
        return promised

    def find_conflicts(self, timeline: list[Event]) -> list[tuple[Event, Event]]:
        """A later journey step recorded clearly *before* an earlier one means partners disagree."""
        journey = [e for e in timeline if e.milestone in RANK]
        conflicts = [(late, early) for late in journey for early in journey
                     if RANK[late.milestone] > RANK[early.milestone] and late.at < early.at - CONFLICT_TOLERANCE]
        for late, early in conflicts:
            self.unknown(
                f"Partners disagree: {self.partner(late.partner)} reports '{self.label(late.milestone)}' "
                f"({self.fact_of_event[late.id]}) before {self.partner(early.partner)} reports "
                f"'{self.label(early.milestone)}' ({self.fact_of_event[early.id]}).", "CONFLICT")
        return conflicts

    def find_gaps(self, journey: list[Event], current: Event) -> None:
        seen = {e.milestone for e in journey}
        for milestone in list(RANK)[: RANK[current.milestone]]:
            if milestone not in seen and milestone not in OPTIONAL_STEPS:
                self.gap_partners.append(REPORTER[milestone])
                self.unknown(f"No record of '{self.label(milestone)}' from "
                             f"{self.partner(REPORTER[milestone])}.", "DATA_GAP")

    def active_exception(self, timeline: list[Event]) -> Event | None:
        for event in reversed(timeline):
            rule = self.rules.exception(event.milestone.value)
            if rule and rule.get("resolved_by"):
                resolved = any(e.milestone.value == rule["resolved_by"] and e.at > event.at for e in timeline)
                return None if resolved else event
        return None

    def assess(self, timeline: list[Event], current: Event, conflicts: list) -> str | None:
        """Set status and bottleneck. Returns the partner to contact, if any."""
        if conflicts:
            late = conflicts[0][0]
            self.d.status = Status.NEEDS_VERIFICATION
            self.d.bottleneck = Bottleneck("Conflicting partner reports", "unclear (partner data conflicts)",
                                           "Partner tracking data contradicts itself", None)
            return late.partner

        if current.milestone is M.DELIVERED:
            self.d.status = Status.DELIVERED
            if current.at.date() > date.fromisoformat(self.s.promised_delivery):
                self.fact("Delivered after the promised delivery date", role="late")
            return None

        exception = self.active_exception(timeline)
        if exception:
            rule = self.rules.exception(exception.milestone.value)
            assert rule is not None  # active_exception only returns events that have a rule
            self.d.status = Status(rule["status"])
            self.flag(rule["flag"])
            self.d.key_facts["exception"] = self.fact_of_event[exception.id]
            reason = exception.note or rule["label"]
            self.d.bottleneck = Bottleneck(rule["label"], rule["holder"], reason, exception.at)
            self.check_overdue(exception.at, rule["max_hours"], rule["label"], rule["resolved_by"])
            self.check_stale(rule["contact"])
            return rule["contact"]

        step = self.rules.step(current.milestone.value)
        next_step = step["next"]
        reporter = REPORTER[M(next_step)]
        if reporter in self.unavailable:
            self.d.status = Status.NEEDS_VERIFICATION
            self.flag("PARTNER_UNAVAILABLE")
            self.d.bottleneck = Bottleneck(step["label"], step["holder"],
                                           f"{self.partner(reporter)} data unavailable", current.at)
            return reporter

        stale = self.check_stale(reporter)
        if self.check_overdue(current.at, step["max_hours"], step["label"], next_step):
            self.d.status = Status.DELAYED
            reason = f"Waiting for '{self.label(next_step)}' longer than the usual {step['max_hours']} hours"
            if current.milestone is M.HANDED_TO_CARRIER:
                self.unknown("FedEx has not confirmed it physically received the parcel, so its exact "
                             "location is unconfirmed.", "HANDOVER_UNCONFIRMED")
                label_only = any(e.milestone is M.CARRIER_LABEL_CREATED for e in timeline)
                reason = "FedEx has not scanned the parcel since the handover" + (
                    "; FedEx shows only a label created" if label_only else "")
            self.d.bottleneck = Bottleneck(step["label"], step["holder"], reason, current.at)
            return step["contact"]

        self.fact(f"Next expected step: {self.label(next_step)}, normally within {step['typical_hours']} hours",
                  role="next_step")
        if stale:
            return reporter
        return self.gap_partners[0] if self.gap_partners else None

    def check_overdue(self, since: datetime, max_hours: int, step_label: str, waiting_for: str) -> bool:
        elapsed = (self.now - since).total_seconds() / 3600
        if elapsed <= max_hours:
            return False
        self.flag("OVERDUE")
        if elapsed > max_hours + self.rules.routing["severely_overdue_after_hours"]:
            self.flag("SEVERELY_OVERDUE")
        self.fact(f"'{self.label(waiting_for)}' was expected within {max_hours} hours of '{step_label}'; "
                  f"it has now been {elapsed:.0f} hours", role="overdue")
        return True

    def check_stale(self, partner: str) -> bool:
        response = self.results.get(partner)
        if not isinstance(response, PartnerResponse):
            return False
        hours = (self.now - response.last_updated).total_seconds() / 3600
        if hours <= self.rules.partners[partner]["stale_after_hours"]:
            return False
        self.unknown(f"No tracking update received from {self.partner(partner)} since "
                     f"{response.last_updated:%d %b} ({hours / 24:.0f} days ago).", "STALE_DATA",
                     at=response.last_updated)
        return True

    def check_promise(self, current: Event, promised: date) -> None:
        """Project arrival with typical step times; flag if the promised date is at risk."""
        projected = max(current.at, self.now)
        milestone = current.milestone.value if current.milestone in RANK else None
        while milestone and milestone != M.DELIVERED.value:
            step = self.rules.step(milestone)
            projected += timedelta(hours=step["typical_hours"])
            milestone = step["next"]
        if self.now.date() > promised:
            self.fact("The promised delivery date has passed", role="risk")
            if self.d.status is Status.ON_TRACK:  # moving normally is not "on track" once the promise is broken
                self.d.status = Status.DELAYED
                holder = self.rules.step(current.milestone.value)["holder"] if current.milestone in RANK else ""
                self.d.bottleneck = Bottleneck("Past the promised delivery date", holder,
                                               "Still moving normally, but the promised delivery date has passed", None)
        elif projected.date() > promised:
            self.fact("At standard transit times, the promised delivery date is at risk", role="risk")
        else:
            return
        self.flag("PROMISE_AT_RISK")

    def finish(self, contact: str | None) -> Diagnosis:
        if contact:
            self.d.contact = contact
            self.d.contact_reference = self.s.refs.get(PARTNER_REF[contact])
            flag = next((f for f in ASK_PRIORITY if f in self.d.flags), "OVERDUE")
            self.d.partner_ask = self.rules.partner_ask(flag)
            self.d.next_action = f"Contact {self.partner(contact)}: {self.d.partner_ask}"
        else:
            self.d.next_action = "No action needed; keep monitoring."
        return self.d
