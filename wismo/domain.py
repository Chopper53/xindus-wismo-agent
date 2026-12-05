"""Core data types shared by every stage of the pipeline."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from enum import StrEnum

# Time zones a date may legitimately be written in (India, US East, US Central, UTC).
DISPLAY_ZONES = (
    UTC,
    timezone(timedelta(hours=5, minutes=30)),
    timezone(timedelta(hours=-5)),
    timezone(timedelta(hours=-6)),
)


class Milestone(StrEnum):
    # The happy path, in journey order.
    PICKED_UP = "PICKED_UP"
    INDIA_CUSTOMS_FILED = "INDIA_CUSTOMS_FILED"
    INDIA_CUSTOMS_CLEARED = "INDIA_CUSTOMS_CLEARED"
    FLIGHT_DEPARTED = "FLIGHT_DEPARTED"
    FLIGHT_ARRIVED = "FLIGHT_ARRIVED"
    US_CUSTOMS_FILED = "US_CUSTOMS_FILED"
    US_CUSTOMS_CLEARED = "US_CUSTOMS_CLEARED"
    HANDED_TO_CARRIER = "HANDED_TO_CARRIER"
    CARRIER_PICKED_UP = "CARRIER_PICKED_UP"
    CARRIER_IN_TRANSIT = "CARRIER_IN_TRANSIT"
    OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY"
    DELIVERED = "DELIVERED"
    # Informational or exception events (not steps of the happy path).
    CARRIER_LABEL_CREATED = "CARRIER_LABEL_CREATED"
    FLIGHT_OFFLOADED = "FLIGHT_OFFLOADED"
    US_CUSTOMS_HOLD = "US_CUSTOMS_HOLD"
    DELIVERY_EXCEPTION = "DELIVERY_EXCEPTION"


JOURNEY = list(Milestone)[: list(Milestone).index(Milestone.DELIVERED) + 1]
RANK = {m: i for i, m in enumerate(JOURNEY)}


class Status(StrEnum):
    ON_TRACK = "ON_TRACK"
    DELAYED = "DELAYED"
    MISSED_CONNECTION = "MISSED_CONNECTION"
    HELD_IN_CUSTOMS = "HELD_IN_CUSTOMS"
    DELIVERY_EXCEPTION = "DELIVERY_EXCEPTION"
    DELIVERED = "DELIVERED"
    NEEDS_VERIFICATION = "NEEDS_VERIFICATION"  # partner data conflicts or cannot be reached
    NOT_FOUND = "NOT_FOUND"
    NO_REFERENCE = "NO_REFERENCE"
    OFF_TOPIC = "OFF_TOPIC"  # not about a shipment (small talk, off-topic, gibberish): answered by the router


class Action(StrEnum):
    AUTO_SEND = "AUTO_SEND"
    HUMAN_REVIEW = "HUMAN_REVIEW"
    ESCALATE = "ESCALATE"


AUDIENCES = ("consumer", "seller", "partner")


def fmt_day(at: datetime) -> str:
    """Date as drafts must write it, e.g. '3 Dec'."""
    return f"{at.day} {at:%b}"


@dataclass(frozen=True)
class Event:
    """One partner event, normalised to a milestone and UTC time."""

    id: str
    partner: str
    code: str
    milestone: Milestone
    at: datetime
    location: str
    note: str = ""


@dataclass(frozen=True)
class Evidence:
    """A citable statement. Facts (F…) are known; unknowns (U…) are gaps we must admit."""

    id: str
    text: str
    at: datetime | None = None
    event_ids: tuple[str, ...] = ()

    def dates(self) -> set[date]:
        """Calendar dates this evidence supports, in every zone a reader might use."""
        return {self.at.astimezone(zone).date() for zone in DISPLAY_ZONES} if self.at else set()

    def to_dict(self) -> dict:
        out: dict[str, object] = {"id": self.id, "text": self.text}
        if self.at:
            out["date"] = fmt_day(self.at)
            out["time_utc"] = self.at.strftime("%Y-%m-%d %H:%M")
        if self.event_ids:
            out["event_ids"] = list(self.event_ids)
        return out


@dataclass
class Bottleneck:
    step: str
    holder: str
    reason: str
    since: datetime | None


# Worst first: the first flag found decides how far the data can be trusted.
DATA_TRUST = [("CONFLICT", "conflicting"), ("UNKNOWN_EVENT", "unrecognised"), ("PARTNER_UNAVAILABLE", "unavailable"),
              ("STALE_DATA", "stale"), ("DATA_GAP", "incomplete")]


@dataclass
class Diagnosis:
    """Ground truth produced by plain code. The agent may phrase it but never change it."""

    shipment_id: str | None
    status: Status
    reference: str = ""
    partners: list[str] = field(default_factory=list)  # partners involved so far (have a reference)
    current_step: Milestone | None = None
    bottleneck: Bottleneck | None = None
    contact: str | None = None  # partner to chase, if any
    contact_reference: str | None = None  # that partner's own number for this parcel
    partner_ask: str = ""
    flags: list[str] = field(default_factory=list)  # risk flags that drive routing
    timeline: list[Event] = field(default_factory=list)
    facts: list[Evidence] = field(default_factory=list)
    unknowns: list[Evidence] = field(default_factory=list)
    key_facts: dict[str, str] = field(default_factory=dict)  # role -> fact id, e.g. {"current": "F7"}
    next_action: str = ""

    @property
    def data_trust(self) -> str:
        """How far the tracking data itself can be trusted, apart from whether the parcel is late.

        "The parcel is late" (OVERDUE) and "the data is late" (STALE_DATA) are different problems with
        different replies: a quiet feed means "we haven't had an update", not "your parcel is stuck".
        """
        for flag, trust in DATA_TRUST:
            if flag in self.flags:
                return trust
        return "fresh" if self.timeline else "none"

    def evidence(self) -> dict[str, Evidence]:
        return {e.id: e for e in (*self.facts, *self.unknowns)}

    def to_dict(self) -> dict:
        """Compact view handed to the agent as a tool result."""
        bottleneck = None
        if self.bottleneck:
            bottleneck = {**asdict(self.bottleneck), "since": fmt_day(self.bottleneck.since)
                          if self.bottleneck.since else None}
        return {
            "shipment_id": self.shipment_id,
            "status": self.status.value,
            "current_step": self.current_step.value if self.current_step else None,
            "bottleneck": bottleneck,
            "contact": self.contact,
            "contact_reference": self.contact_reference,
            "partner_ask": self.partner_ask,
            "next_action": self.next_action,
            "flags": self.flags,
            "data_trust": self.data_trust,
            "facts": [f.to_dict() for f in self.facts],
            "unknowns": [u.to_dict() for u in self.unknowns],
        }


@dataclass
class Draft:
    text: str
    cited_ids: list[str] = field(default_factory=list)

    @classmethod
    def from_tool_input(cls, data: dict) -> Draft:
        """Only the known fields: a misspelt key (an LLM once sent "cited_cited_ids") must not crash the case.
        Missing citations then fail the grounding check, and the draft is sent back to be fixed."""
        ids = data.get("cited_ids")
        return cls(text=str(data.get("text") or ""), cited_ids=[str(i) for i in ids] if isinstance(ids, list) else [])


@dataclass
class Verdict:
    """What the agent concluded, plus a reply draft for each audience."""

    shipment_id: str | None
    status: str
    fact_ids: list[str]
    unknown_ids: list[str]
    next_action: str
    drafts: dict[str, Draft]
    author: str  # "gemini", "claude" or "rules"
    escalate_reason: str = ""  # the agent's own judgement that a human must take over (empty = no)

    @classmethod
    def from_tool_input(cls, data: dict, author: str) -> Verdict:
        return cls(
            shipment_id=data.get("shipment_id") or None,
            status=data.get("status", ""),
            fact_ids=list(data.get("fact_ids", [])),
            unknown_ids=list(data.get("unknown_ids", [])),
            next_action=data.get("next_action", ""),
            drafts={a: Draft.from_tool_input(data[a]) for a in AUDIENCES if isinstance(data.get(a), dict)},
            author=author,
            escalate_reason=str(data.get("escalate_reason") or "").strip(),
        )


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    severity: str  # "hard" blocks sending; "soft" needs a human look
    detail: str = ""


class TaskKind(StrEnum):
    AUTO = "auto"      # a routine partner chase: the message is sent automatically
    PERSON = "person"  # someone must act (approve the partner message, decide, call)


class PartnerDraft(StrEnum):
    NONE = "NONE"                              # no partner needs contacting
    SEND = "SEND"                              # routine: sent automatically
    QUEUE_FOR_APPROVAL = "QUEUE_FOR_APPROVAL"  # a person approves it first


@dataclass
class Task:
    """What must happen to the parcel itself. Separate from the customer reply, which it never holds back."""

    kind: TaskKind
    why: list[str]                # flags that need a person (empty for routine chases)
    flags: list[str]              # every parcel flag on the case
    partner: str | None           # who to chase (label)
    reference: str | None         # that partner's own reference number
    ask: str                      # what we ask them
    next_action: str

    def to_dict(self) -> dict:
        return {**asdict(self), "kind": self.kind.value}


@dataclass
class Decision:
    action: Action
    reasons: list[str]
    partner_draft: PartnerDraft
    task: Task | None = None
    notes: list[str] = field(default_factory=list)  # soft problems: recorded, never blocking
