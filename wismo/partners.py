"""Simulated partner APIs (Xindus, airline, US customs broker, FedEx).

Each partner is looked up by its *own* reference number and answers in its *own* codes and time zone,
the way real integrations do. Adapters translate those codes into our standard milestones.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from .config import DATA_PATH
from .domain import Event
from .domain import Milestone as M

PARTNERS = ("xindus", "airline", "customs_broker", "fedex")

# Partner code -> our milestone. A code not listed here is never dropped: it is kept as an
# unrecognised event, and the diagnosis flags it (UNKNOWN_EVENT) so a person looks at it.
CODE_MAP: dict[str, dict[str, M]] = {
    "xindus": {"PICKUP_DONE": M.PICKED_UP, "SB_FILED": M.INDIA_CUSTOMS_FILED,
               "LEO_GRANTED": M.INDIA_CUSTOMS_CLEARED, "HANDED_TO_CARRIER": M.HANDED_TO_CARRIER},
    "airline": {"DEP": M.FLIGHT_DEPARTED, "ARR": M.FLIGHT_ARRIVED, "OFLD": M.FLIGHT_OFFLOADED},
    "customs_broker": {"ENTRY_FILED": M.US_CUSTOMS_FILED, "HOLD_DUTY": M.US_CUSTOMS_HOLD,
                       "HOLD_DOCS": M.US_CUSTOMS_HOLD, "RELEASED": M.US_CUSTOMS_CLEARED},
    "fedex": {"OC": M.CARRIER_LABEL_CREATED, "PU": M.CARRIER_PICKED_UP, "IT": M.CARRIER_IN_TRANSIT,
              "OD": M.OUT_FOR_DELIVERY, "DL": M.DELIVERED, "DE": M.DELIVERY_EXCEPTION},
}

# Which reference number each partner is keyed by.
PARTNER_REF = {"xindus": "xindus", "airline": "awb", "customs_broker": "customs_entry", "fedex": "fedex"}

# How each partner is reached. Simulated here from data/shipments.json; `endpoint` mirrors the real API shape.
PARTNER_API = {
    "xindus": {"name": "Xindus TMS", "endpoint": "GET /v1/shipments/{ref}/events", "keyed_by": "Xindus number (XD-…)",
               "timezone": "local time of the event (IST in India, ET in New York)"},
    "airline": {"name": "Airline cargo tracking", "endpoint": "GET /cargo/v1/awb/{ref}/status",
                "keyed_by": "Air waybill (176-…)", "timezone": "local time of the airport (IST / ET)"},
    "customs_broker": {"name": "US customs broker", "endpoint": "GET /v1/entries/{ref}",
                       "keyed_by": "US customs entry (ENT-…)", "timezone": "ET (New York)"},
    "fedex": {"name": "FedEx Track API", "endpoint": "POST /track/v1/trackingnumbers {trackingNumber: {ref}}",
              "keyed_by": "FedEx tracking number (12 digits)", "timezone": "local time of the scan (ET / CT)"},
}

REFERENCE_PATTERN = re.compile(r"\bXD-\d{5}\b|\b\d{3}-\d{8}\b|\bENT-\d{7}\b|\b\d{12}\b", re.IGNORECASE)

# How people actually type numbers: "xd 10006", "XD10006", "xd_10006", "7712 1134 5677", "176 12345678".
# Code rewrites these into the canonical form before matching, so no model is needed to read them.
_TIDY = [
    (re.compile(r"\b(XD|ENT)[\s_.:#-]*(\d+)\b", re.I), lambda m: f"{m[1].upper()}-{m[2]}"),
    (re.compile(r"(?<![\d-])(\d{4})[\s.-](\d{4})[\s.-](\d{4})(?![\d-])"), lambda m: m[1] + m[2] + m[3]),
    (re.compile(r"(?<![\d-])(\d{3})[\s.](\d{8})(?![\d-])"), lambda m: f"{m[1]}-{m[2]}"),
]
# A Xindus number with the wrong digit count: answered by code ("doesn't look complete"), never guessed.
MALFORMED_XD = re.compile(r"\bXD-(\d{1,4}|\d{6,9})\b", re.I)


def tidy_references(text: str) -> str:
    for pattern, fix in _TIDY:
        text = pattern.sub(fix, text or "")
    return text


BARE_NUMBER = re.compile(r"(?<![\w-])\d{4,11}(?![\w-])")


def malformed_reference(text: str) -> str | None:
    """A number that is not a valid reference, so the reply can name it instead of asking again:
    'XD-1006' (4 digits, cannot be complete) or a bare '10011' / '5033' typed without its prefix.
    Never resolved to a shipment: the reply asks. None if there is none."""
    tidy = tidy_references(text)
    match = MALFORMED_XD.search(tidy) or BARE_NUMBER.search(tidy)
    return match.group(0).upper() if match else None


class PartnerUnavailable(Exception):
    """The partner API failed (timeout, 5xx). Real integrations do this regularly."""


@dataclass
class Shipment:
    id: str
    seller: str
    origin: str
    destination: str
    promised_delivery: str
    refs: dict[str, str | None]
    feeds: dict[str, dict] = field(repr=False)
    scenario: str = ""  # human description of the mock scenario (not visible to the agent)
    simulate: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass
class PartnerResponse:
    partner: str
    reference: str
    last_updated: datetime
    events: list[Event]
    raw: dict = field(repr=False)
    unrecognised: list[dict] = field(default_factory=list)  # raw events whose code we have no mapping for


def extract_reference(text: str) -> str | None:
    """First shipment reference in free text (Xindus, AWB, US entry or FedEx number)."""
    match = REFERENCE_PATTERN.search(tidy_references(text))
    return match.group(0).upper() if match else None


def extract_references(text: str) -> list[str]:
    """Every distinct shipment reference in free text, in the order written."""
    return list(dict.fromkeys(m.upper() for m in REFERENCE_PATTERN.findall(tidy_references(text))))


class PartnerNetwork:
    """In-memory stand-in for the four partner APIs, backed by data/shipments.json."""

    def __init__(self, path: Path = DATA_PATH):
        data = json.loads(path.read_text())
        self.now = datetime.fromisoformat(data["now"])
        fields = Shipment.__dataclass_fields__
        self.shipments = [Shipment(**{k: v for k, v in s.items() if k in fields}) for s in data["shipments"]]

    def find(self, reference: str) -> Shipment | None:
        """Resolve any of the parcel's numbers (Xindus, AWB, entry, FedEx) to the shipment."""
        reference = reference.strip().upper()
        return next((s for s in self.shipments if reference in s.refs.values()), None)

    def fetch(self, partner: str, reference: str) -> PartnerResponse:
        """Call one partner's tracking API with that partner's own reference number."""
        shipment = next((s for s in self.shipments if s.refs.get(PARTNER_REF[partner]) == reference), None)
        if shipment is None:
            raise LookupError(f"{partner} has no record for {reference}")
        if shipment.simulate.get(partner) == "timeout":
            raise PartnerUnavailable(f"{partner} API timed out")
        feed = shipment.feeds.get(partner, {"events": [], "last_updated": self.now.isoformat()})
        return PartnerResponse(
            partner=partner,
            reference=reference,
            last_updated=datetime.fromisoformat(feed["last_updated"]),
            events=[e for raw in feed["events"] if (e := to_event(partner, raw))],
            raw={"reference": reference, **feed},
            unrecognised=[raw for raw in feed["events"] if raw["code"] not in CODE_MAP[partner]],
        )


def to_event(partner: str, raw: dict) -> Event | None:
    """Adapter: one raw partner event -> a normalised Event in UTC (None if the code is unknown)."""
    milestone = CODE_MAP[partner].get(raw["code"])
    if milestone is None:
        return None
    return Event(
        id=raw["id"],
        partner=partner,
        code=raw["code"],
        milestone=milestone,
        at=datetime.fromisoformat(raw["time"]).astimezone(UTC),
        location=raw.get("location", ""),
        note=raw.get("note", ""),
    )
