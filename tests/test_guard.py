"""The guard must catch a misbehaving agent. Each test breaks one rule on purpose."""

from dataclasses import replace

from wismo.agent.rule_agent import RuleAgent
from wismo.agent.tools import Investigation
from wismo.config import Rules
from wismo.domain import Action, Draft
from wismo.guard.checks import mentioned_dates, run_checks
from wismo.guard.routing import decide
from wismo.partners import PARTNERS, PartnerNetwork

NETWORK, RULES = PartnerNetwork(), Rules.load()


def good(reference: str):
    """A correct verdict from the rule agent, plus the guard's own diagnosis."""
    inv = Investigation(NETWORK, RULES)
    verdict = RuleAgent().run(reference, inv)
    truth = Investigation(NETWORK, RULES).run_all(reference)
    return verdict, truth


def failed(verdict, truth, queried=frozenset(PARTNERS)):
    return {c.name for c in run_checks(verdict, truth, set(queried)) if not c.passed}


def with_consumer(verdict, text, cited=None):
    consumer = Draft(text, cited if cited is not None else verdict.drafts["consumer"].cited_ids)
    return replace(verdict, drafts={**verdict.drafts, "consumer": consumer})


def test_correct_verdict_passes_everything():
    verdict, truth = good("XD-10006")
    assert failed(verdict, truth) == set()


def test_wrong_status_is_caught():
    verdict, truth = good("XD-10017")
    assert "status_matches" in failed(replace(verdict, status="DELIVERED"), truth)


def test_invented_date_is_caught():
    verdict, truth = good("XD-10005")
    bad = with_consumer(verdict, "Your parcel will reach New York on 28 Dec.")
    assert "dates_grounded" in failed(bad, truth)


def test_date_in_any_format_is_checked():
    assert mentioned_dates("on Dec 28, or 2026-12-28, or 28th December") == {(12, 28)}


def test_relative_day_is_caught():
    verdict, truth = good("XD-10005")
    assert "dates_grounded" in failed(with_consumer(verdict, "It should land tomorrow."), truth)


def test_made_up_citation_is_caught():
    verdict, truth = good("XD-10005")
    assert "citations_exist" in failed(with_consumer(verdict, "On its way.", ["F99"]), truth)


def test_promise_is_caught():
    verdict, truth = good("XD-10010")
    bad = with_consumer(verdict, "Don't worry, it will be delivered soon. We guarantee it.")
    assert "no_commitments" in failed(bad, truth)


def test_vague_promise_is_caught():
    verdict, truth = good("XD-10006")
    bad = with_consumer(verdict, "Your parcel is out for delivery. It should reach you very soon.")
    assert "no_commitments" in failed(bad, truth)


def test_hiding_unknowns_is_caught():
    verdict, truth = good("XD-10019")
    bad = with_consumer(replace(verdict, unknown_ids=[]), "Your parcel is with FedEx.", [])
    assert {"unknowns_acknowledged", "uncertainty_communicated"} <= failed(bad, truth)


def test_jargon_is_soft_flagged():
    verdict, truth = good("XD-10005")
    bad = with_consumer(verdict, "Your AWB shows the flight left.")
    assert "consumer_plain_language" in failed(bad, truth)


def test_skipped_partner_is_soft_flagged():
    verdict, truth = good("XD-10006")
    assert "evidence_coverage" in failed(verdict, truth, queried={"fedex"})


def test_hard_failure_escalates_even_on_a_healthy_shipment():
    verdict, truth = good("XD-10006")
    bad = with_consumer(verdict, "It will be delivered tomorrow.")
    decision = decide(truth, run_checks(bad, truth, set(PARTNERS)), "where is XD-10006", RULES)
    assert decision.action is Action.ESCALATE


def test_healthy_shipment_auto_sends():
    verdict, truth = good("XD-10006")
    decision = decide(truth, run_checks(verdict, truth, set(PARTNERS)), "where is XD-10006", RULES)
    assert decision.action is Action.AUTO_SEND


def test_sensitive_words_escalate():
    verdict, truth = good("XD-10001")
    decision = decide(truth, run_checks(verdict, truth, set(PARTNERS)), "XD-10001 arrived broken", RULES)
    assert decision.action is Action.ESCALATE


def test_rambling_consumer_reply_needs_a_look():
    verdict, truth = good("XD-10006")
    long = verdict.drafts["consumer"].text + " Thank you so much for your patience." * 20
    assert "consumer_concise" in failed(with_consumer(verdict, long), truth)


def test_seller_update_must_name_the_shipment():
    verdict, truth = good("XD-10006")
    vague = replace(verdict, drafts={**verdict.drafts, "seller": Draft("Your parcel is moving.", [])})
    assert "seller_quotes_shipment" in failed(vague, truth)


def test_agent_escalation_only_makes_routing_stricter():
    verdict, truth = good("XD-10006")
    checks = run_checks(verdict, truth, set(PARTNERS))
    assert decide(truth, checks, "where is it", RULES).action is Action.AUTO_SEND
    assert decide(truth, checks, "where is it", RULES, agent_escalation="angry").action is Action.ESCALATE


def test_refund_promises_are_caught_but_restating_the_request_is_fine():
    verdict, truth = good("XD-10001")
    for promise in ["We will refund you.", "You will receive a full refund.", "We can issue a refund today.",
                    "You are eligible for a refund."]:
        assert "no_commitments" in failed(with_consumer(verdict, promise), truth), promise
    fine = "Since you asked about a refund, a colleague will look into your request."
    assert "no_commitments" not in failed(with_consumer(verdict, fine), truth)


# ---- routing: the reply and the parcel are two separate decisions -----------------------------------
import pytest  # noqa: E402

from wismo.pipeline import Pipeline  # noqa: E402

PIPE = Pipeline(offline=True)


@pytest.mark.parametrize("shipment, task, partner_draft", [
    ("XD-10006", None, "NONE"),                       # nothing wrong: no task
    ("XD-10010", "auto", "SEND"),                     # routine chase: partner message sent automatically
    ("XD-10015", "person", "QUEUE_FOR_APPROVAL"),     # customs hold: a person must act
    ("XD-10011", "person", "QUEUE_FOR_APPROVAL"),     # possible loss after handover: a person must act
])
def test_parcel_problems_become_tasks_and_do_not_hold_the_reply(shipment, task, partner_draft):
    d = PIPE.handle(f"where is {shipment}?").decision
    assert d.action.value == "AUTO_SEND"
    assert (d.task and d.task.kind.value) == task and d.partner_draft.value == partner_draft


def test_the_third_ask_about_the_same_shipment_goes_to_a_person():
    assert PIPE.handle("any news on XD-10006?", contacts={"XD-10006": 1}).decision.action.value == "AUTO_SEND"
    d = PIPE.handle("any news on XD-10006?", contacts={"XD-10006": 2}).decision
    assert d.action.value == "ESCALATE" and any("repeat contact" in r for r in d.reasons)


def test_soft_problems_are_noted_but_never_hold_a_reply():
    from wismo.domain import Action, CheckResult, Diagnosis, Status
    from wismo.guard.routing import decide
    checks = [CheckResult("consumer_concise", False, "soft", "130 words")]
    d = decide(Diagnosis("XD-10006", Status.ON_TRACK), checks, "where is it", PIPE.rules)
    assert d.action is Action.AUTO_SEND and d.notes == ["soft check: consumer_concise (130 words)"]


def test_a_real_citation_beside_a_false_claim_is_caught():
    # XD-10011: Xindus handed it over, FedEx only made a label. Citing the handover doesn't make "with FedEx" true.
    verdict, truth = good("XD-10011")
    assert "claims_supported" in failed(with_consumer(verdict, "Your parcel is now with FedEx."), truth)
    assert "claims_supported" not in failed(with_consumer(verdict, "It was handed over to the courier on 4 Dec, "
                                                                   "but FedEx has not scanned it yet."), truth)


def test_disputed_delivery_can_be_reported_but_not_confirmed():
    verdict, truth = good("XD-10017")  # FedEx says delivered before customs released it
    assert "claims_supported" in failed(with_consumer(verdict, "Your parcel was delivered on 9 Dec."), truth)
    assert "claims_supported" not in failed(with_consumer(verdict, "FedEx reports it was delivered on 9 Dec, "
                                                                   "which we are checking."), truth)


def test_a_customs_hold_is_not_a_clearance():
    verdict, truth = good("XD-10015")
    assert "claims_supported" in failed(with_consumer(verdict, "Good news: it cleared US customs."), truth)


def test_a_later_step_confirms_the_earlier_ones():
    verdict, truth = good("XD-10018")  # the airline never sent the departure, but the parcel landed
    assert "claims_supported" not in failed(with_consumer(verdict, "The flight departed India and has landed."), truth)


def test_asking_if_a_parcel_is_lost_is_not_a_claim_that_it_is():
    assert RULES.sensitive_words_in("Is XD-10012 lost? Tracking hasn't changed.") == []
    assert RULES.sensitive_words_in("My parcel is lost.") == ["lost"]
    assert RULES.sensitive_words_in("Is it lost? I want a refund.") == ["refund"]


def test_sticky_open_case_keeps_the_chat_with_a_person():
    from wismo.pipeline import Pipeline
    pipe = Pipeline(offline=True)
    assert pipe.handle("any update on XD-10006?").decision.action.value == "AUTO_SEND"
    held = pipe.handle("any update on XD-10006?", open_case="case abc (XD-10006 came smashed)")
    assert held.decision.action.value == "ESCALATE"
    assert any("already has a case with a person" in r for r in held.decision.reasons)


def test_sensitive_words_match_word_forms_but_not_inside_other_words():
    from wismo.config import Rules
    rules = Rules.load()
    assert rules.sensitive_words_in("How do refunds work?") == ["refund"]
    assert "sue" not in rules.sensitive_words_in("I love the suede jacket")
    assert rules.sensitive_words_in("Is it lost?") == []           # worry asked, not stated
    assert "paise wapas" in rules.sensitive_words_in("XD-10005 ke paise wapas kar do")


def test_jev_problem_detector_hands_over():
    from wismo.router import Intent, Route, decide_path
    r = decide_path(Route(intent=Intent.TRACKING, confidence=0.9, about_parcel=1, problem=0.8, source="jev"), "x")
    assert r.handover.startswith("customer reports a problem")
    calm = decide_path(Route(intent=Intent.TRACKING, confidence=0.9, about_parcel=1, problem=0.1, source="jev"), "x")
    assert not calm.handover
