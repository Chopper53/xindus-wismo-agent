"""The front door: one typed decision about every message, before any partner API or agent runs.

  tracking       -> the shipment agent (case file, Gemini, guard)
  small_talk     -> a fixed reply, no API call, no agent          ("hi", "thanks")
  off_topic      -> a fixed reply that steers back to shipments   ("tell me a joke")
  gibberish      -> a fixed reply asking what they meant          ("asdkjh ???")
  abuse          -> the shipment agent runs for context, then a person takes over
  other_request  -> same: address change, cancel, refund, duty -> a person

The router is TypeSafe's Jev (a decision model: it returns typed answers with a confidence, not text),
called through OpenRouter. Its answer is validated with Pydantic, so a malformed answer is rejected,
never guessed at. If Jev is unreachable or unsure, the message takes the careful path: the full agent.
Without a key, a small keyword router stands in (offline tests and evals).
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.request
from enum import StrEnum

from pydantic import BaseModel, Field, ValidationError

from .partners import extract_reference, malformed_reference

log = logging.getLogger(__name__)

JEV_URL = "https://openrouter.ai/api/alpha/decisions"
JEV_MODEL = os.getenv("JEV_MODEL", "~typesafe/jev-latest")
MIN_CONFIDENCE = 0.8  # below this, a cheap path is not trusted: the message goes to the full agent
HISTORY_TURNS = 6


class Intent(StrEnum):
    TRACKING = "tracking"
    SMALL_TALK = "small_talk"
    OFF_TOPIC = "off_topic"
    GIBBERISH = "gibberish"
    ABUSE = "abuse"
    OTHER_REQUEST = "other_request"


INTENT_CRITERIA = {
    Intent.TRACKING: "Asks where a parcel is, when it arrives, why it is late, or follows up on that.",
    Intent.SMALL_TALK: "Greeting, thanks, goodbye or chit-chat with no request.",
    Intent.OFF_TOPIC: "A request unrelated to shipping, such as a joke, homework or general questions.",
    Intent.GIBBERISH: "Random characters or text with no meaning.",
    Intent.ABUSE: "Insults, threats, bank or card disputes, legal threats, threats to post bad reviews.",
    Intent.OTHER_REQUEST: "Wants something changed or paid: address change, cancellation, refund, duty, claim.",
}
CHEAP = {Intent.SMALL_TALK, Intent.OFF_TOPIC, Intent.GIBBERISH}       # answered with a fixed reply
HANDOVER_REASON = {Intent.ABUSE: "abusive or threatening message",
                   Intent.OTHER_REQUEST: "customer wants something changed (address, cancel, refund, duty)"}
HANDOVER = set(HANDOVER_REASON)
                                        # a person takes over
PROBLEM_HANDOVER = 0.5  # Jev's problem detector at or above this hands the reply to a person


class Route(BaseModel):
    """The router's decision. Every field is checked; nothing outside these values gets through."""

    intent: Intent
    confidence: float = Field(ge=0, le=1)
    about_parcel: float = Field(ge=0, le=1, description="probability the message asks about a parcel")
    asks_more: float = Field(default=1.0, ge=0, le=1, description="probability it asks more than where/when "
                             "(1.0 when unknown, so the careful path)")
    problem: float = Field(default=0.0, ge=0, le=1, description="probability the customer reports a problem or "
                           "is upset (high-recall detector for critical cases; >= PROBLEM_HANDOVER hands over)")
    path: str = ""          # "agent" | "quick_reply" (filled in by `decide_path`)
    handover: str = ""      # why a person must take over ("" = no)
    source: str             # "jev" | "keywords" | "fallback"
    note: str = ""
    probabilities: dict[str, float] = {}
    cost_usd: float = 0
    ms: float = 0
    request: dict = {}      # exactly what was sent to Jev (shown in the technical view)
    response: dict = {}     # Jev's raw answer, before validation


# --- Jev's answer, validated before use ----------------------------------------------------------
class _Choice(BaseModel):
    type: str
    choice: Intent
    confidence: float = Field(ge=0, le=1)
    probabilities: dict[str, float] = {}


class _YesNo(BaseModel):
    type: str
    noul: float = Field(ge=0, le=1)


class _Answers(BaseModel):
    intent: _Choice
    about_parcel: _YesNo
    asks_more: _YesNo
    problem: _YesNo


class _JevResponse(BaseModel):
    answers: _Answers
    usage: dict = {}


def _state(message: str, history: list[dict]) -> str:
    turns = "\n".join(f"{m['sender']}: {m['text']}" for m in history[-HISTORY_TURNS:])
    return (f"Chat between a customer and an international shipping company.\n"
            f"Earlier messages:\n{turns or '(none)'}\n\nLatest customer message:\n{message}")


class JevAnswerRejected(ValueError):
    """Jev answered, but not in the agreed shape. Keeps what was sent and received for the trace."""

    def __init__(self, sent: dict, got: object, error: ValidationError):
        super().__init__(f"Jev answer rejected: {error.error_count()} problem(s)")
        self.sent, self.got = sent, got


class JevRouter:
    name = "jev"

    def __init__(self, api_key: str, timeout: float = 8):
        self.api_key, self.timeout = api_key, timeout

    def classify(self, message: str, history: list[dict]) -> Route:
        body = {"model": JEV_MODEL, "state": _state(message, history), "questions": {
            "intent": {"type": "choice", "instructions": "What is the customer trying to do with their latest message?",
                       "criteria": {i.value: text for i, text in INTENT_CRITERIA.items()}},
            "about_parcel": {"type": "noul", "instructions": "Does the latest message ask anything about a parcel "
                                                             "or shipment, even in passing?"},
            "asks_more": {"type": "noul", "instructions": "Does the latest message ask or want anything beyond "
                                                          "where the parcel is and when it will arrive (for example "
                                                          "a why question, a complaint, a request, or several "
                                                          "questions)?"},
            # High-recall detector for critical cases: a separate yes/no, so a complaint that the intent choice
            # reads as "tracking" (sarcasm, a problem with an earlier order, buried after a question) still
            # reaches a person. Slowness alone is excluded: delays are answered, not escalated.
            "problem": {"type": "noul", "instructions": "Does the latest message report a problem beyond the "
                        "parcel being slow: damage, missing or wrong items, not received although delivered, "
                        "a payment or charge problem, a privacy or safety worry, or does it show the customer is "
                        "angry, sarcastic or asking for a manager? Count problems with any order, including an "
                        "earlier one. Impatience or asking for a date alone is not a problem, and neither is "
                        "asking whether something went wrong (\"is it lost?\", \"did delivery fail?\"): the "
                        "customer must say it happened."}}}
        request = urllib.request.Request(JEV_URL, data=json.dumps(body).encode(), headers={
            "Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            raw = json.loads(response.read())
        try:
            data = _JevResponse.model_validate(raw)
        except ValidationError as exc:  # keep both for the trace, even though the answer is rejected
            raise JevAnswerRejected(body, raw, exc) from exc
        a = data.answers
        return Route(intent=a.intent.choice, confidence=a.intent.confidence, about_parcel=a.about_parcel.noul,
                     asks_more=a.asks_more.noul, problem=a.problem.noul,
                     probabilities=a.intent.probabilities, source="jev",
                     cost_usd=float(data.usage.get("cost") or 0), request=body, response=raw)


class KeywordRouter:
    """Offline stand-in: catches only the obvious, sends everything else to the agent."""

    name = "keywords"
    # Any run of polite words and nothing else: "thanks a lot, got it!", "got it, thank you!", "ok cool bye"
    GREETING = re.compile(r"^\W*(?:(?:hi+|hello|hey|thanks?|thank you|ty|ok(?:ay)?|cool|great|perfect|got it|noted|"
                          r"bye|good (?:morning|evening|night)|a lot|so much|very much)\W*)+$", re.I)
    ABUSE = re.compile(r"\b(idiots?|stupid|useless|scam|fraud|disput\w*|sue|lawyer|bank)\b", re.I)

    def classify(self, message: str, history: list[dict]) -> Route:
        text = message.strip()
        words = re.findall(r"[a-z]{2,}", text.lower())
        if self.ABUSE.search(text):  # before the number check: "I'll sue you over XD-10005" is still a threat
            intent = Intent.ABUSE
        elif extract_reference(text) or malformed_reference(text) or not text:  # a bare number is a number
            intent = Intent.TRACKING
        elif self.GREETING.match(text):
            intent = Intent.SMALL_TALK
        elif words and not any(re.search(r"[aeiou]", w) for w in words) or not words:
            intent = Intent.GIBBERISH
        else:
            intent = Intent.TRACKING
        return Route(intent=intent, confidence=1.0 if intent is not Intent.TRACKING else 0.5,
                     about_parcel=1.0 if intent is Intent.TRACKING else 0.0, source="keywords")


def build_router():
    key = os.getenv("OPENROUTER_API_KEY")
    return JevRouter(key) if key else KeywordRouter()


def decide_path(route: Route, message: str) -> Route:
    """Plain-code policy over the typed answer. Only the cheap path needs confidence; when in doubt, the agent."""
    if route.intent in HANDOVER:
        route.path = "agent"  # still runs, so the person taking over gets the case file and drafts
        route.handover = HANDOVER_REASON[route.intent]
    elif route.problem >= PROBLEM_HANDOVER:
        route.path = "agent"
        route.handover = f"customer reports a problem or is upset (Jev: {route.problem:.2f})"
    elif (route.intent in CHEAP and route.confidence >= MIN_CONFIDENCE and route.about_parcel < 0.5
          and not extract_reference(message)):
        route.path = "quick_reply"
    else:
        route.path = "agent"
        if route.intent in CHEAP:
            route.note = "not sure enough for a fixed reply, so the full agent handles it"
    return route


def route(router, message: str, history: list[dict]) -> Route:
    started = time.perf_counter()
    try:
        result = router.classify(message, history)
    except (OSError, ValueError, ValidationError, KeyError) as exc:  # network, HTTP, JSON, schema
        log.warning("Router failed, sending to the agent: %r", exc)
        sent, got = (exc.sent, exc.got) if isinstance(exc, JevAnswerRejected) else ({}, {})
        result = Route(intent=Intent.TRACKING, confidence=0, about_parcel=1, source="fallback",
                       note=f"router answer rejected or unavailable ({type(exc).__name__}); careful path",
                       request=sent, response=got if isinstance(got, dict) else {"raw": got})
    result.ms = round((time.perf_counter() - started) * 1000, 1)
    return decide_path(result, message)


# --- fixed replies for the cheap path (code-owned: no model writes them) -------------------------
def quick_reply(intent: Intent, earlier_reference: str | None) -> str:
    offer = (f"If you have a question about shipment {earlier_reference}, just ask."
             if earlier_reference else "Send me your Xindus number (XD-…) or FedEx tracking number and I'll check it.")
    return {
        Intent.SMALL_TALK: f"Happy to help. {offer}",
        Intent.OFF_TOPIC: f"I can only help with tracking Xindus shipments. {offer}",
        Intent.GIBBERISH: f"Sorry, I didn't catch that. {offer}",
    }[intent]
