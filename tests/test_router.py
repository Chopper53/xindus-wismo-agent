"""The router: Jev's typed answer is validated, a bad or missing answer takes the careful path,
cheap answers never touch a partner API, and a hand-over always reaches a person."""

import io
import json
import urllib.request

import pytest

from wismo.domain import Action
from wismo.pipeline import Pipeline
from wismo.router import Intent, JevRouter, KeywordRouter, Route, decide_path, route


def jev_reply(intent="tracking", confidence=1.0, about_parcel=0.9, asks_more=0.1, problem=0.05):
    return {"model": "typesafe/jev-1.14", "answers": {
        "intent": {"type": "choice", "choice": intent, "confidence": confidence, "probabilities": {intent: confidence}},
        "about_parcel": {"type": "noul", "noul": about_parcel},
        "asks_more": {"type": "noul", "noul": asks_more},
        "problem": {"type": "noul", "noul": problem}}, "usage": {"cost": 0.00002}}


@pytest.fixture
def jev(monkeypatch):
    """Fake OpenRouter: returns whatever the test puts in `answer` (dict, or an exception to raise)."""
    state = {"answer": jev_reply(), "sent": []}

    def fake_urlopen(request, timeout):
        state["sent"].append(json.loads(request.data))
        if isinstance(state["answer"], Exception):
            raise state["answer"]
        return io.BytesIO(json.dumps(state["answer"]).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return state


def test_jev_answer_is_parsed_into_a_typed_route(jev):
    jev["answer"] = jev_reply("small_talk", 0.97, 0.02)
    r = route(JevRouter("key"), "thanks!", [{"sender": "customer", "text": "where is XD-10006"}])
    assert (r.intent, r.path, r.source) == (Intent.SMALL_TALK, "quick_reply", "jev")
    assert r.cost_usd == 0.00002
    assert "where is XD-10006" in jev["sent"][0]["state"]  # the router sees earlier turns


@pytest.mark.parametrize("answer", [
    jev_reply("refund_maybe"),                       # a label outside the schema
    jev_reply("small_talk", confidence=1.7),         # an impossible confidence
    {"answers": {}},                                 # missing fields
    OSError("network down"),                         # outage / timeout
])
def test_bad_or_missing_router_answer_takes_the_careful_path(jev, answer):
    jev["answer"] = answer
    r = route(JevRouter("key"), "hi", [])
    assert (r.path, r.source) == ("agent", "fallback")


@pytest.mark.parametrize("intent, confidence, about_parcel, message, path", [
    (Intent.SMALL_TALK, 0.95, 0.0, "hi", "quick_reply"),
    (Intent.SMALL_TALK, 0.60, 0.0, "hi", "agent"),                       # not sure enough
    (Intent.OFF_TOPIC, 0.95, 0.7, "joke pls, also my parcel?", "agent"),  # asks about a parcel too
    (Intent.GIBBERISH, 0.99, 0.0, "zz XD-10006", "agent"),               # has a shipment number
    (Intent.ABUSE, 0.99, 0.1, "you idiots", "agent"),
])
def test_only_confident_parcel_free_messages_get_a_fixed_reply(intent, confidence, about_parcel, message, path):
    r = decide_path(Route(intent=intent, confidence=confidence, about_parcel=about_parcel, source="jev"), message)
    assert r.path == path


def test_abuse_and_change_requests_always_hand_over():
    for intent in (Intent.ABUSE, Intent.OTHER_REQUEST):
        r = decide_path(Route(intent=intent, confidence=0.5, about_parcel=1, source="jev"), "x")
        assert r.handover and r.path == "agent"


def test_keyword_router_offline():
    k = KeywordRouter()
    assert k.classify("thanks a lot!", []).intent is Intent.SMALL_TALK
    assert k.classify("zzz qwrt ???", []).intent is Intent.GIBBERISH
    assert k.classify("you useless idiots", []).intent is Intent.ABUSE
    assert k.classify("where is my parcel", []).intent is Intent.TRACKING


class FixedRouter:
    name = "fixed"

    def __init__(self, intent, confidence=1.0, about_parcel=0.0):
        self.answer = dict(intent=intent, confidence=confidence, about_parcel=about_parcel)

    def classify(self, message, history):
        return Route(**self.answer, source="jev")


def test_quick_reply_calls_no_partner_and_no_agent():
    pipeline = Pipeline(offline=True)
    pipeline.router = FixedRouter(Intent.GIBBERISH)
    result = pipeline.handle("asdkjh qwe", earlier_reference="XD-10006")
    assert result.decision.action is Action.AUTO_SEND
    assert result.tool_calls == [] and [s["key"] for s in result.flow] == ["received", "router", "routing"]
    assert "XD-10006" in result.verdict.drafts["consumer"].text  # steers back to the shipment in this chat


def test_abuse_runs_the_agent_for_context_then_hands_over():
    pipeline = Pipeline(offline=True)
    pipeline.router = FixedRouter(Intent.ABUSE, about_parcel=0.3)
    result = pipeline.handle("This is the third time about XD-10006. Disputing with my bank.")
    assert result.decision.action is Action.ESCALATE
    assert any(r.startswith("router: abusive") for r in result.decision.reasons)
    assert result.truth.shipment_id == "XD-10006" and result.verdict.drafts["consumer"].text  # a person gets drafts


def test_agent_receives_the_chat_history():
    seen = {}

    class Spy:
        name, mode = "spy", "casefile"

        def run(self, message, investigation, reference=None, review=None, history=()):
            seen["history"] = history
            from wismo.agent.rule_agent import RuleAgent
            return RuleAgent().run(message, investigation, reference=reference)

    pipeline = Pipeline(offline=True)
    pipeline.agent = Spy()
    history = [{"sender": "customer", "text": "where is XD-10006"}, {"sender": "xindus", "text": "Out for delivery."}]
    pipeline.handle("and the other one?", earlier_reference="XD-10006", history=history)
    assert seen["history"] == history


def test_jev_request_and_raw_answer_are_kept_for_the_technical_view(jev):
    jev["answer"] = jev_reply("tracking", 0.99, 0.95)
    r = route(JevRouter("key"), "where is my parcel", [])
    assert r.request["questions"]["intent"]["type"] == "choice" and r.response["answers"]["intent"]["choice"] == "tracking"


def test_a_rejected_jev_answer_is_still_visible(jev):
    jev["answer"] = jev_reply("refund_maybe")
    r = route(JevRouter("key"), "hi", [])
    assert r.source == "fallback" and r.response["answers"]["intent"]["choice"] == "refund_maybe"


class CountingAgent:
    """Stands in for the LLM agent and counts how often it is called."""
    name, mode = "llm", "casefile"

    def __init__(self):
        self.calls = 0

    def run(self, message, investigation, reference=None, review=None, history=()):
        from wismo.agent.rule_agent import RuleAgent
        self.calls += 1
        return RuleAgent().run(message, investigation, reference=reference)


@pytest.mark.parametrize("message, asks_more, llm_calls", [
    ("where is xd 10006", 0.1, 0),                     # plain status, messy number tidied by code
    ("where is XD-99999", 0.1, 0),                     # no such shipment: fixed reply
    ("where is XD-1006", 0.9, 0),                      # incomplete number: fixed reply, never a guess
    ("where is my parcel", 0.1, 0),                    # no number: fixed reply
    ("why is XD-10006 taking so long, and can you call me?", 0.9, 1),  # asks more: the LLM
    ("where is XD-10011", 0.1, 1),                     # a risk flag: the LLM
    ("XD-10006 never mind, I want a refund", 0.1, 1),  # sensitive word: the LLM writes it for the person
])
def test_llm_only_where_needed(message, asks_more, llm_calls):
    pipeline = Pipeline(offline=True)
    pipeline.agent = CountingAgent()
    pipeline.router = FixedRouter(Intent.TRACKING, about_parcel=1.0)
    pipeline.router.answer["asks_more"] = asks_more
    result = pipeline.handle(message)
    assert pipeline.agent.calls == llm_calls
    if not llm_calls:
        stage = next(s for s in result.flow if s["key"] == "agent")
        assert stage["agent"] == "template" and stage["template_reason"]


def test_incomplete_number_gets_a_fixed_reply_not_the_closest_match():
    pipeline = Pipeline(offline=True)
    text = pipeline.handle("where is XD-1006?").verdict.drafts["consumer"].text
    assert "XD-1006 doesn't look complete" in text and "XD-10006" not in text


def test_without_jev_a_plain_status_still_goes_to_the_llm():
    pipeline = Pipeline(offline=True)
    pipeline.agent = CountingAgent()  # keyword router: no asks_more answer, so the careful path
    pipeline.handle("where is XD-10006")
    assert pipeline.agent.calls == 1


def test_keyword_rules_read_polite_closings_as_small_talk():
    from wismo.router import KeywordRouter
    for text in ["got it, thank you!", "thanks a lot, got it!", "ok cool bye", "Thank you very much"]:
        assert KeywordRouter().classify(text, []).intent == "small_talk", text
    assert KeywordRouter().classify("thanks, but where is it?", []).intent == "tracking"


def test_a_bare_number_is_tracking_not_gibberish():
    from wismo.router import KeywordRouter
    assert KeywordRouter().classify("10011", []).intent.value == "tracking"
