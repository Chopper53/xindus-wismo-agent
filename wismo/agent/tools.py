"""The agent's tools. All read-only: they look things up and never change anything.

An `Investigation` holds the state of one enquiry (which shipment, what each partner said),
so the same object serves the LLM agents, the offline agent and the guard.

Two tool sets (see config.AGENT_MODE):
  casefile - lookup_shipment + submit_verdict. The agent starts from the case file code already built.
  explore  - find_shipment, query_partner, diagnose_shipment, submit_verdict: it gathers everything itself.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from .. import tracing
from ..config import Rules
from ..diagnosis import diagnose, no_reference, not_found
from ..domain import Diagnosis, Status
from ..partners import PARTNER_API, PARTNER_REF, PARTNERS, PartnerNetwork, PartnerResponse, PartnerUnavailable, Shipment


class Investigation:
    def __init__(self, network: PartnerNetwork, rules: Rules):
        self.network, self.rules = network, rules
        self.shipment: Shipment | None = None
        self.results: dict[str, PartnerResponse | Exception] = {}
        self.diagnosis: Diagnosis | None = None
        self.calls: list[dict] = []  # audit log: every tool run, LLM call and submitted verdict
        self._llm_call: int | None = None  # which LLM call the running tool belongs to

    def adopt(self, other: Investigation) -> Investigation:
        """Start from what another investigation already fetched (no API calls are repeated)."""
        self.shipment, self.results, self.diagnosis = other.shipment, dict(other.results), other.diagnosis
        return self

    # ---- tools ------------------------------------------------------------------------------
    def find_shipment(self, reference: str) -> dict:
        reference = (reference or "").strip().upper()
        self.shipment, self.results = None, {}
        if not reference:
            self.diagnosis = no_reference()
            return {"found": False, "status": Status.NO_REFERENCE.value}
        self.shipment = self.network.find(reference)
        if self.shipment is None:
            self.diagnosis = not_found(reference)
            return {"found": False, "status": Status.NOT_FOUND.value, "reference": reference}
        self.diagnosis = None
        return {
            "found": True,
            "shipment_id": self.shipment.id,
            "route": f"{self.shipment.origin} -> {self.shipment.destination}",
            "partners_to_query": {p: ref for p in PARTNERS if (ref := self.shipment.refs.get(PARTNER_REF[p]))},
        }

    def query_partner(self, partner: str) -> dict:
        if self.shipment is None:
            return {"error": "Call find_shipment first."}
        if partner not in PARTNERS:
            return {"error": f"Unknown partner '{partner}'. Use one of: {', '.join(PARTNERS)}."}
        reference = self.shipment.refs.get(PARTNER_REF[partner])
        if not reference:
            return {"error": f"{partner} is not involved with this shipment yet."}
        self.diagnosis = None  # new data invalidates any earlier diagnosis
        try:
            response = self.network.fetch(partner, reference)
        except PartnerUnavailable as exc:
            self.results[partner] = exc
            return {"partner": partner, "available": False, "error": str(exc)}
        self.results[partner] = response
        return {"partner": partner, "available": True, **response.raw}  # the partner's raw answer

    def diagnose(self) -> dict:
        return self.ensure_diagnosis().to_dict()

    def lookup_shipment(self, reference: str) -> dict:
        """Case-file mode: resolve a number, ask every partner involved, diagnose. Returns the new case file."""
        found = self.find_shipment(reference)
        for partner in found.get("partners_to_query", {}):
            self.dispatch("query_partner", {"partner": partner}, self._llm_call)
        return {"found": found["found"], "case_file": self.diagnose()}

    # ---- plumbing ---------------------------------------------------------------------------
    def ensure_diagnosis(self) -> Diagnosis:
        if self.diagnosis is None:
            self.diagnosis = (diagnose(self.shipment, self.results, self.rules, self.network.now)
                              if self.shipment else no_reference())
        return self.diagnosis

    def dispatch(self, name: str, args: dict, llm_call: int | None = None) -> dict:
        """Run one tool. `llm_call` is which LLM response asked for it (None when plain code calls it)."""
        handlers: dict[str, Callable[..., dict]] = {"find_shipment": self.find_shipment, "query_partner": self.query_partner,
                    "diagnose_shipment": self.diagnose, "lookup_shipment": self.lookup_shipment}
        handler = handlers.get(name)
        self._llm_call = llm_call
        request = self.describe_request(name, args)
        started = time.perf_counter()
        with tracing.observation(name, as_type="tool", input={"args": args, "request": request}) as obs:
            result = handler(**args) if handler else {"error": f"Unknown tool {name}"}
            obs.update(output=result)
        self.log("tool", name, args, summarize(name, result), llm_call,
                 request=request, response=result, ms=(time.perf_counter() - started) * 1000)
        return result

    def describe_request(self, name: str, args: dict) -> dict | None:
        """Which partner API a query_partner call hits, with which reference."""
        partner = args.get("partner")
        if name != "query_partner" or partner not in PARTNER_API or self.shipment is None:
            return None
        reference = self.shipment.refs.get(PARTNER_REF[partner])
        if not reference:  # partner not involved yet: no API call is made
            return None
        api = PARTNER_API[partner]
        return {"api": api["name"], "endpoint": api["endpoint"].replace("{ref}", str(reference)),
                "reference": reference, "keyed_by": api["keyed_by"], "timezone": api["timezone"]}

    def log(self, kind: str, name: str, args: dict, outcome: str, llm_call: int | None = None, **detail) -> None:
        """kind: "tool" (a tool ran), "llm" (one LLM call) or "submit" (a verdict was submitted)."""
        self.calls.append({"kind": kind, "tool": name, "args": args, "outcome": outcome, "llm_call": llm_call,
                           **detail})

    def queried_partners(self) -> set[str]:
        return set(self.results)

    def run_all(self, reference: str | None) -> Diagnosis:
        """The full investigation in plain code: find, query every partner, diagnose."""
        found = self.dispatch("find_shipment", {"reference": reference or ""})
        for partner in found.get("partners_to_query", {}):
            self.dispatch("query_partner", {"partner": partner})
        self.dispatch("diagnose_shipment", {})
        return self.ensure_diagnosis()


def summarize(name: str, result: dict) -> str:
    """One readable line per tool result, for the ops trace."""
    if "error" in result:
        return f"error: {result['error']}"
    if name == "find_shipment":
        if not result["found"]:
            return result["status"].replace("_", " ").lower()
        return f"found {result['shipment_id']}; partners to ask: {', '.join(result['partners_to_query'])}"
    if name == "query_partner":
        if not result["available"]:
            return f"unavailable ({result['error']})"
        codes = [e["code"] for e in result["events"]]
        return f"{len(codes)} events [{', '.join(codes)}], last updated {result['last_updated'][:16]}"
    if name == "lookup_shipment":
        case = result["case_file"]
        return (f"found {case['shipment_id']}, new case file: {case['status']}" if result["found"]
                else f"no match: {case['status']}")
    if name == "diagnose_shipment":
        return (f"status {result['status']}, {len(result['facts'])} facts, {len(result['unknowns'])} unknowns"
                + (f", flags {', '.join(result['flags'])}" if result["flags"] else ""))
    return "ok"


# JSON schemas the LLM agents see. strict=True makes the Claude API enforce them.
_DRAFT = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "cited_ids": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["text", "cited_ids"],
    "additionalProperties": False,
}

TOOL_SCHEMAS = [
    {
        "name": "find_shipment",
        "description": "Resolve any number the customer gives (Xindus XD-number, FedEx tracking number, air "
                       "waybill or US customs entry) to the shipment, and list the partners to query. "
                       "Pass an empty string if the message contains no number.",
        "strict": True,
        "input_schema": {"type": "object", "properties": {"reference": {"type": "string"}},
                         "required": ["reference"], "additionalProperties": False},
    },
    {
        "name": "query_partner",
        "description": "Fetch one partner's raw tracking feed for the current shipment, keyed by that partner's "
                       "own reference. The partner may be unavailable.",
        "strict": True,
        "input_schema": {"type": "object",
                         "properties": {"partner": {"type": "string", "enum": list(PARTNERS)}},
                         "required": ["partner"], "additionalProperties": False},
    },
    {
        "name": "diagnose_shipment",
        "description": "Run the rule-based diagnosis over everything gathered so far. Returns the status, "
                       "bottleneck, flags, and the facts (F…) and unknowns (U…) you may cite.",
        "strict": True,
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "submit_verdict",
        "description": "Submit the final verdict and the three reply drafts. Call exactly once, last.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "shipment_id": {"type": "string", "description": "Empty string if no shipment was found."},
                "status": {"type": "string", "enum": [s.value for s in Status]},
                "fact_ids": {"type": "array", "items": {"type": "string"}},
                "unknown_ids": {"type": "array", "items": {"type": "string"}},
                "next_action": {"type": "string"},
                "consumer": _DRAFT,
                "seller": _DRAFT,
                "partner": _DRAFT,
                "escalate_reason": {"type": "string", "description":
                                    "Empty string normally. Fill in only if a person must take over: the customer "
                                    "is angry or threatening (bank dispute, bad reviews, legal), asks for something "
                                    "other than shipment status, or the case does not fit the facts."},
            },
            "required": ["shipment_id", "status", "fact_ids", "unknown_ids", "next_action",
                         "consumer", "seller", "partner", "escalate_reason"],
            "additionalProperties": False,
        },
    },
]

LOOKUP_SCHEMA = {
    "name": "lookup_shipment",
    "description": "Only when the case file has no shipment (NO_REFERENCE or NOT_FOUND) but the message holds "
                   "a shipment number written differently. Pass it normalised: XD-12345 (Xindus), 12 digits "
                   "(FedEx), 176-12345678 (air waybill) or ENT-1234567 (US entry). Our systems then ask every "
                   "partner and return a fresh case file.",
    "strict": True,
    "input_schema": {"type": "object", "properties": {"reference": {"type": "string"}},
                     "required": ["reference"], "additionalProperties": False},
}


def tool_schemas(mode: str) -> list[dict]:
    """The tools the agent may call in this mode."""
    submit = TOOL_SCHEMAS[-1]
    return [LOOKUP_SCHEMA, submit] if mode == "casefile" else TOOL_SCHEMAS
