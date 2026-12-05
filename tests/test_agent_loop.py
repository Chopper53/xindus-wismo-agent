"""The agent loop with a scripted fake client: no API key or network needed.

Covers both modes: explore (the agent gathers everything) and casefile (the default: the agent starts
from the case file code built, so a normal enquiry is one LLM call).
"""

from types import SimpleNamespace as NS

from wismo.agent.claude_agent import ClaudeAgent
from wismo.agent.rule_agent import RuleAgent
from wismo.agent.tools import Investigation
from wismo.config import Rules
from wismo.domain import Action
from wismo.partners import PartnerNetwork
from wismo.pipeline import Pipeline

NETWORK, RULES = PartnerNetwork(), Rules.load()


def tool(name, args):
    return NS(type="tool_use", id=f"id-{name}", name=name, input=args)


class FakeClaude:
    """Plays back one list of content blocks per API call."""

    def __init__(self, turns):
        self.turns = iter(turns)
        self.beta = NS(messages=NS(create=self.create))

    def create(self, **_):
        return NS(content=next(self.turns), stop_reason="tool_use", model="fake",
                  usage=NS(input_tokens=0, output_tokens=0))


def pipeline_with(turns, mode="explore"):
    pipeline = Pipeline(offline=True)
    pipeline.agent = ClaudeAgent(client=FakeClaude(turns), mode=mode)
    return pipeline


def verdict_for(reference: str, **changes) -> dict:
    """A correct submit_verdict payload for a shipment (built by the rule agent), with optional changes."""
    good = RuleAgent().run(reference, Investigation(NETWORK, RULES))
    return {"shipment_id": good.shipment_id, "status": good.status, "fact_ids": good.fact_ids,
            "unknown_ids": good.unknown_ids, "next_action": good.next_action, "escalate_reason": "",
            **{a: {"text": d.text, "cited_ids": d.cited_ids} for a, d in good.drafts.items()}, **changes}


def llm_calls(result) -> int:
    return sum(c["kind"] == "llm" for c in result.tool_calls)


BAD_VERDICT = {
    "shipment_id": "XD-10019", "status": "ON_TRACK", "fact_ids": ["F1"], "unknown_ids": [],
    "next_action": "none",
    "consumer": {"text": "Your parcel is with FedEx and will be delivered tomorrow.", "cited_ids": ["F1"]},
    "seller": {"text": "All fine.", "cited_ids": []},
    "partner": {"text": "", "cited_ids": []},
}
INVESTIGATE = [
    [tool("find_shipment", {"reference": "XD-10019"})],
    [tool("query_partner", {"partner": p}) for p in ("xindus", "airline", "customs_broker")],  # skips FedEx
    [tool("diagnose_shipment", {})],
]


def test_agent_that_repeats_its_mistake_is_escalated():
    """Skips FedEx (which is down), claims ON_TRACK, promises tomorrow, and ignores the guard's feedback."""
    turns = [*INVESTIGATE, [tool("submit_verdict", BAD_VERDICT)], [tool("submit_verdict", BAD_VERDICT)]]
    result = pipeline_with(turns).handle("where is XD-10019")
    failed = {c.name for c in result.checks if not c.passed}
    assert result.decision.action is Action.ESCALATE
    assert {"status_matches", "no_commitments", "unknowns_acknowledged", "evidence_coverage"} <= failed
    assert any(n.startswith("Guard sent") for n in result.notes)
    submits = [c["outcome"] for c in result.tool_calls if c["tool"] == "submit_verdict"]
    assert submits[0].startswith("rejected by guard") and submits[1].startswith("still failing")


def test_agent_that_fixes_its_draft_is_accepted():
    """First draft says 'today'; the guard sends it back; the corrected draft goes out automatically."""
    good = RuleAgent().run("XD-10006", Investigation(NETWORK, RULES))
    fixed = {"shipment_id": good.shipment_id, "status": good.status, "fact_ids": good.fact_ids,
             "unknown_ids": good.unknown_ids, "next_action": good.next_action,
             **{a: {"text": d.text, "cited_ids": d.cited_ids} for a, d in good.drafts.items()}}
    first = {**fixed, "consumer": {"text": "Out for delivery today!", "cited_ids": fixed["consumer"]["cited_ids"]}}
    turns = [[tool("find_shipment", {"reference": "XD-10006"})],
             [tool("query_partner", {"partner": p}) for p in ("xindus", "airline", "customs_broker", "fedex")],
             [tool("diagnose_shipment", {})],
             [tool("submit_verdict", first)], [tool("submit_verdict", fixed)]]
    result = pipeline_with(turns).handle("where is XD-10006")
    assert result.decision.action is Action.AUTO_SEND
    assert "today" not in result.verdict.drafts["consumer"].text


def test_follow_up_without_number_uses_the_chat_history():
    result = Pipeline(offline=True).handle("any update on the same?", earlier_reference="XD-10006")
    assert result.truth.shipment_id == "XD-10006"


def test_agent_failure_falls_back_to_rules_and_needs_review():
    result = pipeline_with([]).handle("where is XD-10006")  # fake client runs dry -> error
    assert result.verdict.author == "rules"
    assert result.decision.action is Action.HUMAN_REVIEW
    assert "flag AGENT_FALLBACK" in result.decision.reasons


# ---- case-file mode (the default) ------------------------------------------------------------
def test_casefile_answers_in_one_llm_call_without_repeating_api_calls():
    result = pipeline_with([[tool("submit_verdict", verdict_for("XD-10006"))]], mode="casefile") \
        .handle("where is XD-10006")
    assert result.decision.action is Action.AUTO_SEND
    assert llm_calls(result) == 1
    assert not [c for c in result.tool_calls if c["tool"] == "query_partner"]  # reused the case file
    assert all(c.passed for c in result.checks)


def test_casefile_agent_resolves_a_number_the_parser_missed():
    """'x d 1 0 0 0 6' is beyond the code's tidying: the agent looks it up, the guard re-checks it."""
    turns = [[tool("lookup_shipment", {"reference": "XD-10006"})],
             [tool("submit_verdict", verdict_for("XD-10006"))]]
    result = pipeline_with(turns, mode="casefile").handle("hey where's my parcel x d 1 0 0 0 6??")
    assert result.truth.shipment_id == "XD-10006"
    assert result.decision.action is Action.AUTO_SEND
    assert any("re-diagnosed" in n for n in result.notes)
    assert llm_calls(result) == 2


def test_casefile_agent_can_escalate_on_its_own_judgement():
    """No sensitive keyword, but the agent reads the threat and hands over; routing can only get stricter."""
    payload = verdict_for("XD-10003", escalate_reason="Customer threatens a bank dispute.")
    result = pipeline_with([[tool("submit_verdict", payload)]], mode="casefile") \
        .handle("Third time asking about XD-10003. I'm disputing this with my bank.")
    assert result.decision.action is Action.ESCALATE
    assert any("agent asked for a person" in r for r in result.decision.reasons)


def test_casefile_agent_that_invents_a_date_is_sent_back_once():
    bad = verdict_for("XD-10006")
    bad["consumer"] = {**bad["consumer"], "text": bad["consumer"]["text"] + " It will arrive tomorrow."}
    turns = [[tool("submit_verdict", bad)], [tool("submit_verdict", verdict_for("XD-10006"))]]
    result = pipeline_with(turns, mode="casefile").handle("where is XD-10006")
    assert result.decision.action is Action.AUTO_SEND
    assert llm_calls(result) == 2
