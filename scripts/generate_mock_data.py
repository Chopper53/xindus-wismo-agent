"""Generate data/shipments.json: 24 India -> US shipments as four partner feeds would report them.

Each partner speaks its own language, as in real life:
  - Xindus        keyed by Xindus number (XD-…), Indian events in IST, New York events in ET
  - Airline       keyed by air waybill (176-…), IATA-style codes (DEP, ARR, OFLD)
  - Customs broker keyed by US entry number, codes like ENTRY_FILED / HOLD_DUTY / RELEASED
  - FedEx         keyed by 12-digit tracking number, FedEx-style codes (OC, PU, IT, OD, DL, DE)

Run:  python scripts/generate_mock_data.py
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
OUT = Path(__file__).resolve().parent.parent / "data" / "shipments.json"

IST = timezone(timedelta(hours=5, minutes=30))
ET = timezone(timedelta(hours=-5))
CT = timezone(timedelta(hours=-6))
CITY_TZ = {"Jaipur": IST, "Moradabad": IST, "Kochi": IST, "Surat": IST, "Delhi": IST, "Delhi (DEL)": IST,
           "New York (JFK)": ET, "Jamaica, NY": ET, "Memphis, TN": CT}

# The normal journey: (partner, code, hours after pickup, location). Location None = use a per-shipment value.
HAPPY_PATH = [
    ("xindus", "PICKUP_DONE", 0, None),
    ("xindus", "SB_FILED", 12, "Delhi"),
    ("xindus", "LEO_GRANTED", 40, "Delhi"),
    ("airline", "DEP", 60, "Delhi (DEL)"),
    ("airline", "ARR", 78, "New York (JFK)"),
    ("customs_broker", "ENTRY_FILED", 80, "New York (JFK)"),
    ("customs_broker", "RELEASED", 100, "New York (JFK)"),
    ("fedex", "OC", 104, "Jamaica, NY"),
    ("xindus", "HANDED_TO_CARRIER", 110, "Jamaica, NY"),
    ("fedex", "PU", 112, "Jamaica, NY"),
    ("fedex", "IT", 130, "Memphis, TN"),
    ("fedex", "OD", 160, "DEST"),
    ("fedex", "DL", 166, "DEST"),
]


def path(until: str, skip: tuple[str, ...] = ()) -> list[tuple]:
    """The happy path up to and including the step with code `until`."""
    steps = []
    for step in HAPPY_PATH:
        if step[1] not in skip:
            steps.append(step)
        if step[1] == until:
            return steps
    raise ValueError(until)


# Each scenario: pickup time (hours before NOW), events, promised date (days after NOW), extras.
SCENARIOS = [
    dict(note="Delivered on time", start=200, events=path("DL"), promise=0),
    dict(note="Delivered early", start=260, events=path("DL"), promise=-1),
    dict(note="In transit with FedEx; FedEx re-sent one scan (duplicate)", start=140,
         events=path("IT") + [("fedex", "IT", 130, "Memphis, TN")], promise=3),
    dict(note="Just picked up in India", start=8, events=path("PICKUP_DONE"), promise=8),
    dict(note="Flight departed India", start=70, events=path("DEP"), promise=5),
    dict(note="Out for delivery", start=162, events=path("OD"), promise=1),
    dict(note="Cleared US customs, FedEx label created, handover due", start=105, events=path("OC"), promise=4),
    dict(note="Export filed in India", start=20, events=path("SB_FILED"), promise=7),
    dict(note="Stuck in Indian customs for 5 days", start=140, events=path("SB_FILED"), promise=2),
    dict(note="Stuck in Indian customs, just overdue", start=82, events=path("SB_FILED"), promise=6),
    dict(note="Handed to FedEx 6 days ago, FedEx only shows a label (no scan)", start=260,
         events=path("HANDED_TO_CARRIER"), promise=-1),
    dict(note="FedEx picked up, then the FedEx feed went stale for 5+ days", start=250,
         events=path("PU"), promise=-1, stale={"fedex": 130}),
    dict(note="Missed flight connection, not yet rebooked", start=90,
         events=path("LEO_GRANTED") + [("airline", "OFLD", 58, "Delhi (DEL)", "Offloaded: flight over capacity")],
         promise=5),
    dict(note="Missed connection, recovered on next flight", start=100,
         events=path("LEO_GRANTED") + [("airline", "OFLD", 58, "Delhi (DEL)", "Offloaded: flight over capacity"),
                                       ("airline", "DEP", 84, "Delhi (DEL)")], promise=4),
    dict(note="Held in US customs: duty unpaid", start=110,
         events=path("ENTRY_FILED") + [("customs_broker", "HOLD_DUTY", 86, "New York (JFK)",
                                        "Duty payment pending: USD 38.40")], promise=2),
    dict(note="Held in US customs: documents missing", start=130,
         events=path("ENTRY_FILED") + [("customs_broker", "HOLD_DOCS", 84, "New York (JFK)",
                                        "Commercial invoice missing HS codes for 2 items")], promise=1),
    dict(note="Contradictory: FedEx says delivered before US customs released it", start=150,
         events=path("ENTRY_FILED") + [("fedex", "DL", 120, "DEST"),
                                       ("customs_broker", "RELEASED", 140, "New York (JFK)")], promise=2),
    dict(note="Missing data: airline never sent the departure event", start=110,
         events=path("RELEASED", skip=("DEP",)), promise=4),
    dict(note="FedEx API times out while FedEx holds the parcel", start=145, events=path("IT"), promise=2,
         simulate={"fedex": "timeout"}),
    dict(note="FedEx delivery exception: address incomplete", start=175,
         events=path("OD") + [("fedex", "DE", 163, "DEST", "Address incomplete: apartment number missing")],
         promise=0),
    # Added for the blind holdout set (evals/holdout.yaml): cases the first 20 didn't cover.
    dict(note="Moving normally with FedEx, but the promised date has already passed", start=150,
         events=path("IT") + [("fedex", "IT", 145, "Dallas, TX")], promise=-2),
    dict(note="Indian customs a little slow, but the promised date is far away", start=64,
         events=path("SB_FILED"), promise=11),
    dict(note="FedEx sends its scans out of order: an older pickup scan arrives after out for delivery", start=163,
         events=[e for e in path("OD") if e[1] not in ("PU", "IT", "OD")]
         + [("fedex", "OD", 160, "DEST"), ("fedex", "IT", 130, "Memphis, TN"), ("fedex", "PU", 112, "Jamaica, NY")],
         promise=1),
    dict(note="Delivered; the airline's tracking API is down today", start=200, events=path("DL"), promise=0,
         simulate={"airline": "timeout"}),
]

SELLERS = ["Jaipur Block Prints", "Moradabad Brassworks", "Kochi Spice Co", "Surat Silk House"]
ORIGINS = ["Jaipur", "Moradabad", "Kochi", "Surat"]
DESTINATIONS = ["Austin, TX", "Dallas, TX", "Houston, TX", "San Antonio, TX", "Plano, TX"]


def iso(at: datetime, location: str) -> str:
    tz = CITY_TZ.get(location, CT)  # Texas destinations default to Central time
    return at.astimezone(tz).isoformat(timespec="minutes")


def build(index: int, scenario: dict) -> dict:
    n = index + 1
    sid = f"XD-{10000 + n}"
    origin, destination = ORIGINS[index % 4], DESTINATIONS[index % 5]
    pickup = NOW - timedelta(hours=scenario["start"])
    refs = {"xindus": sid, "awb": None, "customs_entry": None, "fedex": None}
    feeds: dict[str, dict] = {}

    for event_no, (partner, code, offset, location, *note) in enumerate(scenario["events"], start=1):
        location = origin if location is None else destination if location == "DEST" else location
        at = pickup + timedelta(hours=offset)
        feed = feeds.setdefault(partner, {"events": []})
        feed["events"].append({
            "id": f"{partner[:2].upper()}-{n:02d}{event_no:02d}",
            "code": code,
            "time": iso(at, location),
            "location": location,
            **({"note": note[0]} if note else {}),
        })

    # References exist only once the partner is involved (a FedEx number appears with the label).
    if "airline" in feeds or any(e["code"] == "LEO_GRANTED" for e in feeds["xindus"]["events"]):
        refs["awb"] = f"176-{40000000 + n * 1237:08d}"
    if "customs_broker" in feeds:
        refs["customs_entry"] = f"ENT-{7000000 + n * 311}"
    if "fedex" in feeds or any(e["code"] == "HANDED_TO_CARRIER" for e in feeds["xindus"]["events"]):
        refs["fedex"] = f"7712{n:02d}{345600 + n * 7:06d}"

    for partner, feed in feeds.items():
        stale_hours = scenario.get("stale", {}).get(partner)
        refreshed = NOW - timedelta(hours=stale_hours) if stale_hours else NOW - timedelta(minutes=30 + n)
        feed["last_updated"] = refreshed.isoformat(timespec="minutes")

    return {
        "id": sid,
        "scenario": scenario["note"],
        "seller": SELLERS[index % 4],
        "origin": origin,
        "destination": destination,
        "promised_delivery": (NOW + timedelta(days=scenario["promise"])).date().isoformat(),
        "refs": refs,
        "feeds": feeds,
        "simulate": scenario.get("simulate", {}),
    }


def main() -> None:
    data = {"now": NOW.isoformat(), "shipments": [build(i, s) for i, s in enumerate(SCENARIOS)]}
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(data, indent=2) + "\n")
    print(f"Wrote {len(data['shipments'])} shipments to {OUT.relative_to(Path.cwd())}")


if __name__ == "__main__":
    main()
