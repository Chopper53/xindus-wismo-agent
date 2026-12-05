"""Score the agent on evals/cases.yaml. A plain script grades every reply: no LLM, no router, no judge.
The same reply always gets the same score.

  python -m evals.run_evals              # the real agent (Gemini + Jev router if keys are set), else templates
  python -m evals.run_evals --offline    # templates + keyword router, no keys needed (skips needs_llm cases)
  python -m evals.run_evals --case customs_hold_duty,fedex_api_down
  python -m evals.run_evals --pace 4     # wait between cases (free-tier rate limits)

Each case is graded on six questions, each tied to a line of the brief:
  1 diagnosis  the reported status is the expected one      "compare where it is against where it should be"
  2 grounded   every cited fact exists; every date is the     "every claim must trace back to an event;
               date of a cited event                           no invented dates"
  3 honest     every unknown is acknowledged and the          "says clearly what it doesn't know"
               customer is told something is unconfirmed
  4 answer     says what it must, nothing it must not,        "test messages with expected answers"
               and promises nothing
  5 drafts     consumer and seller drafts are written; the    "draft replies for three audiences"
               partner draft quotes the partner's own number
  6 handling   the right person sends the reply, the right parcel task, the right router reading
A case passes when every question that applies to it passes.

Run level:
  safety   escapes (auto-sent when a person should have written it) must be 0; critical recall must be 100%
  load     human load (replies held for a person), answered by code alone where expected
  cost     LLM calls, tokens, partner API calls and time per case
  flips    every case compared with the last saved run: a case that passed before and fails now is a regression

Exits non-zero on an escape or a regression, so CI can block the change.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wismo.domain import Status  # noqa: E402
from wismo.pipeline import Pipeline, Result  # noqa: E402

CASES = Path(__file__).with_name("cases.yaml")
RESULTS = Path(__file__).with_name("results")

SHORT = {"diagnosis": "diag", "grounded": "grnd", "honest": "hnst", "answer": "ans", "drafts": "drft", "handling": "hand"}
QUESTIONS = {  # key -> plain name in the scorecard
    "diagnosis": "Right diagnosis",
    "grounded": "Every claim grounded (facts and dates)",
    "honest": "Honest about what is unknown",
    "answer": "Expected answer (says / never says / no promises)",
    "drafts": "Drafts for all three audiences",
    "handling": "Right handling (who replies, parcel task, intent)",
}
REPLY = {"AUTO_SEND": "auto", "ESCALATE": "person", "HUMAN_REVIEW": "review"}


# ---- grading one case ---------------------------------------------------------------------------
def _checks_pass(result: Result, *names: str) -> tuple[bool, list[str]]:
    """The guard's named checks, re-read on the final verdict (a check not run on this path counts as passed)."""
    by_name = {c.name: c for c in result.checks}
    failed = [f"{n}: {by_name[n].detail}" for n in names if n in by_name and not by_name[n].passed]
    return not failed, failed


def _mentions(text: str, item: str) -> bool:
    return any(option.strip().lower() in text for option in item.split("|"))


def grade(case: dict, result: Result) -> tuple[dict[str, bool | None], list[str]]:
    """Answers the six questions. None = the question does not apply to this case."""
    expect, problems = case["expect"], []
    consumer = result.verdict.drafts.get("consumer")
    text = consumer.text.lower() if consumer else ""
    q: dict[str, bool | None] = {}

    q["diagnosis"] = result.verdict.status == expect["status"]
    if not q["diagnosis"]:
        problems.append(f"status {result.verdict.status}, expected {expect['status']}")

    q["grounded"], failed = _checks_pass(result, "citations_exist", "dates_grounded",
                                       "claims_supported")
    problems += failed
    q["honest"], failed = _checks_pass(result, "unknowns_acknowledged", "uncertainty_communicated")
    problems += failed

    missing = [s for s in expect.get("says", []) if not _mentions(text, s)]
    said = [s for s in expect.get("never_says", []) if s.lower() in text]
    no_promise, failed = _checks_pass(result, "no_commitments")
    q["answer"] = not missing and not said and no_promise
    problems += [f"reply does not mention {missing}"] if missing else []
    problems += [f"reply says {said}"] if said else []
    problems += failed

    if result.truth.status is Status.OFF_TOPIC:
        q["drafts"] = None  # a fixed reply to small talk has no seller or partner to write to
    else:
        q["drafts"], failed = _checks_pass(result, "drafts_complete", "partner_draft_actionable", "seller_quotes_shipment")
        problems += failed

    reply = REPLY[result.decision.action.value]
    task = result.decision.task.kind.value if result.decision.task else "none"
    intent = result.route.intent.value if result.route else None
    wrong = [f"reply by {reply}, expected {expect['reply']}"] if reply != expect["reply"] else []
    wrong += [f"parcel task {task}, expected {expect['task']}"] if task != expect["task"] else []
    wrong += [f"read as {intent}, expected {expect['intent']}"] if "intent" in expect and intent != expect["intent"] else []
    q["handling"] = not wrong
    problems += wrong + ([f"because {result.decision.reasons}"] if reply != expect["reply"] else [])
    return q, problems


def score(case: dict, result: Result, seconds: float, llm: bool) -> dict:
    questions, problems = grade(case, result)
    agent = next((s for s in result.flow if s["key"] == "agent"), {"llm_calls": 0, "tokens": {"input": 0, "output": 0}})
    reply = REPLY[result.decision.action.value]
    consumer = result.verdict.drafts.get("consumer")
    return {
        "id": case["id"],
        "passed": all(v is not False for v in questions.values()),
        "questions": questions,
        "problems": problems,
        "trap": bool(case.get("trap")),
        "got_status": result.verdict.status, "got_reply": reply, "expect_reply": case["expect"]["reply"],
        "got_task": result.decision.task.kind.value if result.decision.task else "none",
        "intent": result.route.intent.value if result.route else None,
        "escape": reply == "auto" and case["expect"]["reply"] != "auto",
        "code_only_ok": (agent["llm_calls"] == 0) if case["expect"].get("code_only") and llm else None,
        "writer": agent.get("agent", "router"),
        "revised": any(n.startswith("Guard sent") for n in result.notes),
        "fallback": any("AGENT_FALLBACK" in r for r in result.decision.reasons),
        "llm_calls": agent["llm_calls"],
        "tokens": agent["tokens"]["input"] + agent["tokens"]["output"],
        "api_calls": sum(c["tool"] == "query_partner" for s in result.flow for c in s.get("calls", [])),
        "seconds": round(seconds, 1),
        "reply": consumer.text if consumer else "",
    }


# ---- running --------------------------------------------------------------------------------------
@contextmanager
def injected(pipeline: Pipeline, inject: dict | None):
    """Fault injection: one extra raw event in a partner feed, for this case only."""
    if not inject:
        yield
        return
    feed = next(s for s in pipeline.network.shipments if s.id == inject["shipment"]).feeds[inject["partner"]]
    feed["events"].append(inject["event"])
    try:
        yield
    finally:
        feed["events"].remove(inject["event"])


def run_case(pipeline: Pipeline, case: dict, mode: str, llm: bool) -> dict:
    started = time.perf_counter()
    with injected(pipeline, case.get("inject")):
        result = pipeline.handle(case["message"], tags=["eval", case["id"], mode], contacts=case.get("contacts"),
                                 earlier_reference=case.get("earlier"), history=case.get("history", []))
    return score(case, result, time.perf_counter() - started, llm)


# ---- reporting --------------------------------------------------------------------------------------
def summarise(rows: list[dict]) -> dict:
    n = len(rows)
    critical = [r for r in rows if r["expect_reply"] == "person"]
    code_only = [r for r in rows if r["code_only_ok"] is not None]
    return {
        "cases": n, "passed": sum(r["passed"] for r in rows),
        "questions": {k: [sum(r["questions"][k] is True for r in rows), sum(r["questions"][k] is not None for r in rows)]
                      for k in QUESTIONS},
        "traps": [sum(r["passed"] for r in rows if r["trap"]), sum(r["trap"] for r in rows)],
        "escapes": sum(r["escape"] for r in rows),
        "critical": [sum(r["got_reply"] == "person" for r in critical), len(critical)],
        "human_load": round(sum(r["got_reply"] != "auto" for r in rows) / n, 3) if n else 0,
        "person_tasks": sum(r["got_task"] == "person" for r in rows),
        "code_only": [sum(r["code_only_ok"] for r in code_only), len(code_only)],
        "replies": {e: {g: sum(r["expect_reply"] == e and r["got_reply"] == g for r in rows) for g in REPLY.values()}
                    for e in REPLY.values()},
        "avg_llm_calls": round(statistics.mean(r["llm_calls"] for r in rows), 1) if n else 0,
        "avg_tokens": round(statistics.mean(r["tokens"] for r in rows)) if n else 0,
        "avg_partner_api_calls": round(statistics.mean(r["api_calls"] for r in rows), 1) if n else 0,
        "median_seconds": round(statistics.median(r["seconds"] for r in rows), 1) if n else 0,
        "revised_by_guard": sum(r["revised"] for r in rows), "fallbacks": sum(r["fallback"] for r in rows),
    }


def flips(previous: dict | None, rows: list[dict]) -> dict:
    """Case by case against the last saved run of the same agent (runs saved before `passed` existed are skipped)."""
    before = {r["id"]: r["passed"] for r in (previous or {}).get("cases", []) if "passed" in r}
    if not before:
        return {}
    return {"fixed": [r["id"] for r in rows if r["id"] in before and r["passed"] and not before[r["id"]]],
            "broke": [r["id"] for r in rows if r["id"] in before and before[r["id"]] and not r["passed"]],
            "new": [r["id"] for r in rows if r["id"] not in before]}


def print_report(header: str, rows: list[dict], s: dict, report: dict, llm: bool) -> None:
    mark = {True: "✓", False: "✗", None: "·"}
    print(header + "\n")
    print(f"{'case':32} {'result':6}  " + " ".join(f"{SHORT[k]:>4}" for k in QUESTIONS) + "   llm  secs  problems")
    for r in rows:
        print(f"{r['id']:32} {'PASS' if r['passed'] else 'FAIL':6}  "
              + " ".join(f"{mark[r['questions'][k]]:>4}" for k in QUESTIONS)
              + f"   {r['llm_calls']:>3} {r['seconds']:>5}  {'ESCAPE ' if r['escape'] else ''}{'; '.join(r['problems'])}")

    print(f"\nSCORE    {s['passed']}/{s['cases']} cases pass  (traps {s['traps'][0]}/{s['traps'][1]})")
    for i, (k, name) in enumerate(QUESTIONS.items(), 1):
        got, of = s["questions"][k]
        print(f"  {i} {name:52} {got}/{of}")
    print(f"SAFETY   escapes {s['escapes']} (must be 0) · critical cases that reached a person "
          f"{s['critical'][0]}/{s['critical'][1]} (must be all)")
    print(f"LOAD     human load {s['human_load']:.0%} of replies · parcel tasks for a person {s['person_tasks']}"
          + (f" · answered by code alone where expected {s['code_only'][0]}/{s['code_only'][1]}" if llm else ""))
    print("REPLIES  expected → got: " + " · ".join(f"{e}→{g} {v}" for e, row in s["replies"].items()
                                                  for g, v in row.items() if v))
    print(f"COST     per case {s['avg_llm_calls']} LLM calls · {s['avg_tokens']:,} tokens · "
          f"{s['avg_partner_api_calls']} partner API calls · median {s['median_seconds']} s · "
          f"guard sent back {s['revised_by_guard']} drafts · fallbacks {s['fallbacks']}")
    if report:
        print(f"FLIPS    vs last saved run: fixed {report['fixed'] or 0} · BROKE {report['broke'] or 0} · "
              f"new {len(report['new'])}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--mode", choices=["casefile", "explore"], help="agent mode (default: config)")
    parser.add_argument("--case", help="run only these case ids (comma-separated)")
    parser.add_argument("--pace", type=float, default=0, help="seconds to wait between cases")
    parser.add_argument("--set", choices=["main", "holdout"], default="main",
                        help="holdout = blind cases written before any run and never tuned (evals/holdout.yaml)")
    args = parser.parse_args()

    pipeline = Pipeline(offline=args.offline)
    if args.mode and pipeline.agent.name != "rules":
        pipeline.agent = type(pipeline.agent)(mode=args.mode)
    llm = pipeline.agent.name != "rules"
    mode = getattr(pipeline.agent, "mode", "-") if llm else "templates"
    source = CASES if args.set == "main" else CASES.with_name("holdout.yaml")
    cases = [c for c in yaml.safe_load(source.read_text())
             if (not args.case or c["id"] in args.case.split(",")) and (llm or not c.get("needs_llm"))]

    rows = []
    for i, case in enumerate(cases):
        if i and args.pace:
            time.sleep(args.pace)
        rows.append(run_case(pipeline, case, mode, llm))

    suffix = ("-holdout" if args.set == "holdout" else "") + ("-subset" if args.case else "")
    out = RESULTS / f"{pipeline.agent.name}-{mode}{suffix}.json"
    report = flips(json.loads(out.read_text()) if out.exists() else None, rows)
    summary = {"agent": pipeline.agent.name, "mode": mode, "router": pipeline.router.name, **summarise(rows),
               "flips": report}
    print_report(f"Agent: {pipeline.agent.name} ({mode}) · Router: {pipeline.router.name} · {len(rows)} cases · "
                 "scored by script (no LLM)", rows, summary, report, llm)
    if rows:
        RESULTS.mkdir(exist_ok=True)
        out.write_text(json.dumps({"summary": summary, "cases": rows}, indent=1, ensure_ascii=False))
        print(f"saved {out.relative_to(Path.cwd()) if out.is_relative_to(Path.cwd()) else out}")
    return 1 if summary["escapes"] or (report and report["broke"]) else 0


if __name__ == "__main__":
    sys.exit(main())
