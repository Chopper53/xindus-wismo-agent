"""One message end to end, as five steps (each one method of `Pipeline`, each one stage in the flow):

  1. received   - which shipment the message is about
  2. router     - what the message is (Jev); small talk, off-topic and gibberish get a fixed reply and stop
  3. case file  - code asks every partner and diagnoses: the facts, and the guard's ground truth
  4. writer     - a template when code can answer alone, otherwise the LLM agent (reviewed by the guard)
  5. checks + routing - the final guard checks, then who sends the reply and whether the parcel needs a task

Every run records its `flow`: the ordered stages with timings and the raw data of each
(partner API requests and responses, every LLM call sent/received). The ops dashboard shows it,
and the same run is one Langfuse trace (`trace_url`).
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import tracing
from .agent.rule_agent import RuleAgent
from .agent.tools import Investigation
from .config import Rules, llm_provider
from .domain import Action, CheckResult, Decision, Diagnosis, Draft, Status, TaskKind, Verdict
from .guard.checks import consumer_concise, no_commitments, run_checks, status_matches
from .guard.routing import decide
from .partners import PartnerNetwork, extract_reference, malformed_reference
from .router import KeywordRouter, Route, build_router, quick_reply
from .router import route as route_message

log = logging.getLogger(__name__)


@dataclass
class _Run:
    """One message's run once the case file exists. Lives only for the length of `handle`."""

    message: str
    history: list[dict]
    hint: str | None          # shipment to use if the agent finds none in the message (focus, or earlier in chat)
    flow: list[dict]
    route: Route
    case_file: Investigation  # code's own investigation
    truth: Diagnosis          # the guard's ground truth (re-diagnosed if the agent resolves another number)
    notes: list[str] = field(default_factory=list)
    extra_flags: list[str] = field(default_factory=list)


@dataclass
class _Written:
    """What the writer produced: who wrote it, the investigation it used, and the verdict."""

    writer: str
    investigation: Investigation
    verdict: Verdict


@dataclass
class Result:
    message: str
    verdict: Verdict
    truth: Diagnosis
    checks: list[CheckResult]
    decision: Decision
    tool_calls: list[dict]
    notes: list[str] = field(default_factory=list)
    flow: list[dict] = field(default_factory=list)
    trace_url: str | None = None
    agent: str = ""
    route: Route | None = None


def build_agent(provider: str | None):
    """The LLM SDKs are imported only when used, so each one is optional."""
    if provider == "gemini":
        from .agent.gemini_agent import GeminiAgent
        return GeminiAgent()
    if provider == "claude":
        from .agent.claude_agent import ClaudeAgent
        return ClaudeAgent()
    return RuleAgent()


class _Stage:
    """Times one stage of the flow and appends it to the list."""

    def __init__(self, flow: list[dict], key: str, title: str, actor: str):
        self.flow = flow
        self.entry: dict[str, Any] = {"key": key, "title": title, "actor": actor}

    def __enter__(self):
        self.started = time.perf_counter()
        return self.entry

    def __exit__(self, *_):
        self.entry["ms"] = round((time.perf_counter() - self.started) * 1000, 1)
        self.flow.append(self.entry)


class Pipeline:
    def __init__(self, offline: bool = False, network: PartnerNetwork | None = None,
                 rules: Rules | None = None):
        self.network = network or PartnerNetwork()
        self.rules = rules or Rules.load()
        self.agent = build_agent(None if offline else llm_provider())
        self.router = KeywordRouter() if offline else build_router()

    def handle(self, message: str, session_id: str | None = None, tags: Sequence[str] = (),
               earlier_reference: str | None = None, metadata: dict | None = None,
               history: Sequence[dict] = (), focus: str | None = None,
               contacts: Mapping[str, int] | None = None, open_case: str = "") -> Result:
        """`earlier_reference`: shipment number from earlier in the same chat, used if this message has none.
        `history`: earlier chat turns ({"sender", "text"}), for the router and the agent to understand follow-ups.
        `focus`: when one message names several shipments, the one this run is about (one case per shipment).
        `contacts`: earlier turns in this chat per shipment id (a 3rd ask about the same parcel goes to a person).
        `open_case`: why an earlier case in this chat is still with a person ("" = none); this one joins it."""
        with tracing.trace_attributes(session_id=session_id or uuid.uuid4().hex[:12],
                                      tags=[self.agent.name, *tags], trace_name="wheres-my-shipment",
                                      metadata={k: str(v) for k, v in (metadata or {}).items()}):
            with tracing.observation("handle-enquiry", input={"message": message,
                                                              "earlier_reference": earlier_reference}) as root:
                result = self._handle(message, earlier_reference, list(history), focus, dict(contacts or {}),
                                      open_case)
                root.update(output={"status": result.verdict.status, "action": result.decision.action.value,
                                    "reasons": result.decision.reasons})
                result.trace_url = tracing.trace_url()
        tracing.flush()
        return result

    def _handle(self, message: str, earlier_reference: str | None, history: list[dict],
                focus: str | None, contacts: dict[str, int], open_case: str = "") -> Result:
        flow: list[dict] = []
        hint, reference = self._received(flow, message, earlier_reference, focus)
        route = self._route(flow, message, history)
        if route.path == "quick_reply":
            return self._quick(flow, message, route, earlier_reference)
        case_file, truth = self._build_case_file(flow, reference)
        run = _Run(message, history, hint, flow, route, case_file, truth)
        written = self._write(run)
        checks = self._final_checks(run, written)
        decision = self._routing(run, written, checks, contacts, open_case)
        return Result(message, written.verdict, run.truth, checks, decision, written.investigation.calls, run.notes,
                      flow=flow, agent=written.writer, route=route)

    # ---- 1. which shipment ----------------------------------------------------------------------
    def _received(self, flow: list[dict], message: str, earlier_reference: str | None,
                  focus: str | None) -> tuple[str | None, str | None]:
        """Returns (hint, reference): the shipment from context, and the one code will look up."""
        in_message = extract_reference(message)
        hint = focus or (None if in_message else earlier_reference)
        reference = focus or in_message or hint
        with _Stage(flow, "received", "Message received", "customer") as stage:
            stage.update(message=message, reference=reference, messages=message.count("\n") + 1,
                         reference_source="one of several in the message" if focus else
                         "message" if in_message else ("earlier in chat" if hint else "none"))
        return hint, reference

    # ---- 2. what the message is -----------------------------------------------------------------
    def _route(self, flow: list[dict], message: str, history: list[dict]) -> Route:
        recent = {"message": message, "history": history[-6:]}
        with _Stage(flow, "router", "Router decides the path", self.router.name) as stage, \
                tracing.observation("router", as_type="generation", model=self.router.name, input=recent) as obs:
            route = route_message(self.router, message, history)
            obs.update(input=route.request or recent, output=route.model_dump(mode="json"),
                       cost_details={"total": route.cost_usd})
            stage.update(**route.model_dump(mode="json"))
        tracing.score("route", route.intent.value)
        return route

    def _quick(self, flow: list[dict], message: str, route: Route, earlier_reference: str | None) -> Result:
        """Small talk, off-topic, gibberish: a fixed reply written by code. No partner API, no agent."""
        truth = Diagnosis(None, Status.OFF_TOPIC)
        verdict = Verdict(None, Status.OFF_TOPIC.value, [], [], "", author="router",
                          drafts={"consumer": Draft(quick_reply(route.intent, earlier_reference))})
        checks = [check(verdict, truth, set()) for check in (status_matches, no_commitments, consumer_concise)]
        with _Stage(flow, "routing", "Routing decides", "plain code") as stage:
            decision = decide(truth, checks, message, self.rules)
            if decision.action is Action.AUTO_SEND:
                decision.reasons = [f"router: {route.intent.value.replace('_', ' ')} ({route.source}, confidence "
                                    f"{route.confidence:.2f}): fixed reply, no shipment lookup"]
            stage.update(action=decision.action.value, reasons=decision.reasons)
        tracing.score("auto_sent", float(decision.action is Action.AUTO_SEND))
        tracing.score("llm_calls", 0.0)
        return Result(message, verdict, truth, checks, decision, [], [], flow=flow, agent="router", route=route)

    # ---- 3. the case file (code; the guard's ground truth) ---------------------------------------
    def _build_case_file(self, flow: list[dict], reference: str | None) -> tuple[Investigation, Diagnosis]:
        """Every partner asked once and diagnosed by rules. The guard never trusts the agent's reading."""
        with _Stage(flow, "guard_diagnosis", "Code builds the case file", "plain code") as stage, \
                tracing.observation("guard-diagnosis", as_type="chain", input={"reference": reference}) as obs:
            case_file = Investigation(self.network, self.rules)
            truth = case_file.run_all(reference)
            obs.update(output=truth.to_dict())
            stage.update(calls=case_file.calls, diagnosis=truth.to_dict())
        return case_file, truth

    def _fresh_investigation(self, run: _Run, mode: str) -> Investigation:
        """Case-file mode starts from code's data (no partner call repeated); explore mode starts empty."""
        fresh = Investigation(self.network, self.rules)
        return fresh.adopt(run.case_file) if mode == "casefile" else fresh

    # ---- 4. the writer: template or LLM agent ----------------------------------------------------
    def template_reason(self, truth: Diagnosis, route: Route, message: str) -> str:
        """When code can write the reply as well as a model: say why ("" = the LLM agent is needed).

        Wrong or missing numbers always get a fixed reply. A plain status question (no risk flag, nothing
        else asked, per Jev) gets a template. Hand-overs, sensitive words and anything unclear get the LLM."""
        if self.agent.name == "rules" or route.handover or self.rules.sensitive_words_in(message):
            return ""
        if truth.status is Status.NOT_FOUND:
            return "the number is well formed but no shipment has it: fixed reply"
        if truth.status is Status.NO_REFERENCE and malformed_reference(message):
            return "the number is not a valid shipment number: fixed reply naming it, never a guess at a match"
        if truth.status is Status.NO_REFERENCE and sum(ch.isdigit() for ch in message) < 5:
            return "no shipment number in the message: fixed reply asking for it"
        # (a NO_REFERENCE message with many digits may hold a number written oddly: the LLM tries to read it)
        plain = truth.status in (Status.ON_TRACK, Status.DELIVERED) and not truth.flags
        if plain and route.source == "jev" and route.asks_more < 0.5:
            return f"plain status, nothing else asked (Jev: {route.asks_more:.2f} that it asks more)"
        return ""

    def _write(self, run: _Run) -> _Written:
        template = self.template_reason(run.truth, run.route, run.message)
        mode = "template" if template else getattr(self.agent, "mode", "explore")
        title = ("Template writes the reply, no LLM needed" if template else f"{self.agent.name.title()} agent "
                 + ("reads the case file and decides" if mode == "casefile" else "investigates and drafts"))
        with _Stage(run.flow, "agent", title, "template" if template else self.agent.name) as stage:
            if template:
                investigation = self._fresh_investigation(run, "casefile")
                written = _Written("template", investigation,
                                   RuleAgent().run(run.message, investigation, reference=run.hint))
                stage.update(template_reason=template)
            else:
                written = self._run_agent(run, mode, stage)
            self._sync_truth(run, written.investigation)
            calls = written.investigation.calls
            stage.update(agent=written.writer, mode=mode, calls=calls,
                         llm_calls=sum(c["kind"] == "llm" for c in calls),
                         tokens={k: sum(c.get("tokens", {}).get(k, 0) for c in calls) for k in ("input", "output")},
                         partner_api_calls=sum(c["tool"] == "query_partner" for c in calls),
                         escalate_reason=written.verdict.escalate_reason)
        sent_back = [c["outcome"] for c in written.investigation.calls if c["outcome"].startswith("rejected by guard")]
        run.notes += [f"Guard sent a draft back to the agent ({o.split(': ', 1)[1]})" for o in sent_back]
        return written

    def _run_agent(self, run: _Run, mode: str, stage: dict) -> _Written:
        """The LLM agent, reviewed by the guard (see agent/base.py). Any failure falls back to templates."""
        investigation = self._fresh_investigation(run, mode)
        try:
            verdict = self.agent.run(run.message, investigation, reference=run.hint, history=run.history,
                                     review=lambda v: self._review(run, investigation, v))
            return _Written(self.agent.name, investigation, verdict)
        except Exception as exc:  # any agent failure (API, refusal, bug) must still produce a safe answer
            log.warning("Agent failed, falling back to rules: %r", exc)
            run.notes.append(f"{self.agent.name} agent failed ({exc!r}); used the rule-based fallback.")
            run.extra_flags.append("AGENT_FALLBACK")
            stage.update(failed_calls=investigation.calls, error=repr(exc))
            fallback = self._fresh_investigation(run, "casefile")
            return _Written("rules", fallback, RuleAgent().run(run.message, fallback, reference=run.hint))

    def _review(self, run: _Run, investigation: Investigation, verdict: Verdict) -> list[str]:
        """The guard, handed to the agent. Every problem goes back once (soft ones too: they no longer hold
        a reply back, so this is the one chance to fix them)."""
        self._sync_truth(run, investigation)
        return [f"{c.name}: {c.detail}" for c in run_checks(verdict, run.truth, investigation.queried_partners())
                if not c.passed]

    def _sync_truth(self, run: _Run, investigation: Investigation) -> None:
        """If the agent resolved a number our parser missed, the guard re-diagnoses that shipment itself."""
        found = investigation.shipment
        if found and found.id != run.truth.shipment_id:
            run.truth = Investigation(self.network, self.rules).run_all(found.id)
            run.notes.append(f"Agent resolved the message to {found.id}; the guard re-diagnosed it independently.")

    # ---- 5. final checks, then routing ----------------------------------------------------------
    def _final_checks(self, run: _Run, written: _Written) -> list[CheckResult]:
        with _Stage(run.flow, "final_checks", "Guard runs the final checks", "plain code") as stage, \
                tracing.observation("final-checks", as_type="guardrail") as obs:
            checks = run_checks(written.verdict, run.truth, written.investigation.queried_partners())
            failed = [c.name for c in checks if not c.passed]
            obs.update(output={"passed": len(checks) - len(failed), "total": len(checks), "failed": failed})
            stage.update(passed=len(checks) - len(failed), total=len(checks), failed=failed)
        return checks

    def _routing(self, run: _Run, written: _Written, checks: list[CheckResult],
                 contacts: dict[str, int], open_case: str = "") -> Decision:
        truth = run.truth
        count = contacts.get(truth.shipment_id, 0) + 1 if truth.shipment_id else 1
        with _Stage(run.flow, "routing", "Routing decides", "plain code") as stage, \
                tracing.observation("routing") as obs:
            decision = decide(truth, checks, run.message, self.rules, run.extra_flags,
                              written.verdict.escalate_reason, run.route.handover, contact_count=count,
                              open_case=open_case)
            task = decision.task and decision.task.to_dict()
            obs.update(output={"action": decision.action.value, "reasons": decision.reasons, "task": task})
            stage.update(action=decision.action.value, reasons=decision.reasons, task=task,
                         notes=decision.notes, contact_count=count)
        calls = written.investigation.calls
        tracing.score("checks_passed", sum(c.passed for c in checks) / len(checks))
        tracing.score("auto_sent", float(decision.action is Action.AUTO_SEND))
        tracing.score("person_task", float(bool(decision.task and decision.task.kind is TaskKind.PERSON)))
        tracing.score("revised_by_guard", float(any(c["outcome"].startswith("rejected by guard") for c in calls)))
        tracing.score("decision", decision.action.value)
        tracing.score("llm_calls", float(sum(c["kind"] == "llm" for c in calls)))
        return decision
