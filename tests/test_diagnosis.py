"""The diagnosis is ground truth, so every mock scenario is pinned here."""

import pytest

from wismo.agent.tools import Investigation
from wismo.config import Rules
from wismo.partners import PartnerNetwork

NETWORK, RULES = PartnerNetwork(), Rules.load()

EXPECTED = {
    "XD-10001": ("DELIVERED", set()),
    "XD-10002": ("DELIVERED", set()),
    "XD-10003": ("ON_TRACK", set()),
    "XD-10004": ("ON_TRACK", set()),
    "XD-10005": ("ON_TRACK", set()),
    "XD-10006": ("ON_TRACK", set()),
    "XD-10007": ("ON_TRACK", set()),
    "XD-10008": ("ON_TRACK", set()),
    "XD-10009": ("DELAYED", {"OVERDUE", "SEVERELY_OVERDUE", "PROMISE_AT_RISK"}),
    "XD-10010": ("DELAYED", {"OVERDUE"}),
    "XD-10011": ("DELAYED", {"OVERDUE", "SEVERELY_OVERDUE", "HANDOVER_UNCONFIRMED", "PROMISE_AT_RISK"}),
    "XD-10012": ("DELAYED", {"STALE_DATA", "OVERDUE", "PROMISE_AT_RISK"}),
    "XD-10013": ("MISSED_CONNECTION", {"MISSED_CONNECTION", "OVERDUE"}),
    "XD-10014": ("ON_TRACK", set()),
    "XD-10015": ("HELD_IN_CUSTOMS", {"CUSTOMS_HOLD", "PROMISE_AT_RISK"}),
    "XD-10016": ("HELD_IN_CUSTOMS", {"CUSTOMS_HOLD", "PROMISE_AT_RISK"}),
    "XD-10017": ("NEEDS_VERIFICATION", {"CONFLICT"}),
    "XD-10018": ("ON_TRACK", {"DATA_GAP"}),
    "XD-10019": ("NEEDS_VERIFICATION", {"PARTNER_UNAVAILABLE"}),
    "XD-10020": ("DELIVERY_EXCEPTION", {"DELIVERY_EXCEPTION"}),
    "XD-10021": ("DELAYED", {"PROMISE_AT_RISK"}),     # moving normally, but past the promise
    "XD-10022": ("DELAYED", {"OVERDUE"}),             # one step late, promise far away
    "XD-10023": ("ON_TRACK", set()),                  # FedEx scans arrive out of order
    "XD-10024": ("DELIVERED", {"DATA_GAP"}),          # airline API down after delivery
}


def run(reference):
    return Investigation(NETWORK, RULES).run_all(reference)


@pytest.mark.parametrize("shipment_id", EXPECTED)
def test_status_and_flags(shipment_id):
    status, flags = EXPECTED[shipment_id]
    d = run(shipment_id)
    assert d.status.value == status
    assert set(d.flags) == flags


def test_any_partner_number_finds_the_same_shipment():
    shipment = NETWORK.find("XD-10011")
    for reference in shipment.refs.values():
        assert run(reference).shipment_id == "XD-10011"


def test_duplicate_scan_is_collapsed():
    d = run("XD-10003")
    transit = [e for e in d.timeline if e.milestone.value == "CARRIER_IN_TRANSIT"]
    assert len(transit) == 1


def test_label_created_is_not_a_handover():
    d = run("XD-10007")
    assert d.current_step.value == "US_CUSTOMS_CLEARED"


def test_unreachable_partner_is_an_unknown_not_a_guess():
    d = run("XD-10019")
    assert any("could not be reached" in u.text for u in d.unknowns)


def test_unknown_and_missing_numbers():
    assert run("XD-99999").status.value == "NOT_FOUND"
    assert run(None).status.value == "NO_REFERENCE"


def test_skipping_a_partner_is_flagged():
    inv = Investigation(NETWORK, RULES)
    inv.find_shipment("XD-10006")
    inv.query_partner("fedex")  # agent only asked FedEx
    d = inv.ensure_diagnosis()
    assert "DATA_GAP" in d.flags


def network_with_event(shipment_id, partner, raw):
    """A fresh copy of the mock network with one extra raw event in a partner's feed."""
    network = PartnerNetwork()
    shipment = next(s for s in network.shipments if s.id == shipment_id)
    shipment.feeds[partner]["events"].append(raw)
    return network


RETURNED = {"id": "FX-RS1", "code": "RS", "time": "2026-12-10T09:00-06:00", "location": "Austin, TX",
            "note": "Returned to shipper: refused by recipient"}


def test_an_unrecognised_partner_code_is_never_silently_dropped():
    from wismo.pipeline import Pipeline
    network = network_with_event("XD-10006", "fedex", RETURNED)
    d = Investigation(network, RULES).run_all("XD-10006")
    assert d.status.value == "NEEDS_VERIFICATION" and "UNKNOWN_EVENT" in d.flags
    assert any("code RS" in f.text and "Returned to shipper" in f.text for f in d.facts)
    assert d.contact == "fedex" and "do not recognise" in d.partner_ask

    result = Pipeline(offline=True, network=network).handle("where is XD-10006?")
    assert result.decision.action.value == "ESCALATE"  # never auto-sent as "on its way"
    assert "on its way" not in result.verdict.drafts["consumer"].text


def test_an_old_unrecognised_code_is_flagged_but_does_not_change_the_status():
    old = {**RETURNED, "id": "FX-XX1", "code": "ZZ", "time": "2026-11-20T09:00-06:00", "note": ""}
    d = Investigation(network_with_event("XD-10001", "fedex", old), RULES).run_all("XD-10001")
    assert d.status.value == "DELIVERED" and "UNKNOWN_EVENT" in d.flags


@pytest.mark.parametrize("shipment_id, trust", [
    ("XD-10006", "fresh"), ("XD-10009", "fresh"),       # late parcel, trustworthy data
    ("XD-10012", "stale"), ("XD-10018", "incomplete"),  # the data is the problem
    ("XD-10017", "conflicting"), ("XD-10019", "unavailable"),
])
def test_late_parcel_and_late_data_are_told_apart(shipment_id, trust):
    assert run(shipment_id).data_trust == trust


def test_bare_numbers_are_named_in_the_reply_never_resolved():
    from wismo.pipeline import Pipeline
    pipe = Pipeline(offline=True)
    five = pipe.handle("my number is 10011").verdict.drafts["consumer"].text
    assert "Did you mean XD-10011?" in five
    short = pipe.handle("so my xindus number is 5033")
    assert short.truth.status.value == "NO_REFERENCE" and "5033" in short.verdict.drafts["consumer"].text
