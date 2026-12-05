"""Score the agent on evals/cases.yaml. A plain script grades every reply: no LLM, no router, no judge.
The same reply always gets the same score.

  python -m evals.run_evals              # the real agent (Gemini + Jev router if keys are set), else templates
  python -m evals.run_evals --offline    # templates + keyword router, no keys needed (skips needs_llm cases)
  python -m evals.run_evals --case customs_hold_duty,fedex_api_down
  python -m evals.run_evals --pace 4     # wait between cases (free-tier rate limits)
  python -m evals.run_evals --repeat 3   # run each case 3 times: a case passes only if it passes every time
  python -m evals.run_evals --set holdout        # 12 blind cases, written before any run, never tuned
  python -m evals.run_evals --set variants       # every main case re-worded 4 ways by code (same expected answer)
  python -m evals.run_evals --set conversations  # multi-turn chats, every turn graded, chat state carried over
  python -m evals.run_evals --set critical       # critical hunt: do critical messages reach a person? (misses)
  python -m evals.run_evals --set critical --router keywords   # same, with the Jev router switched off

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

  budget   LLM runs only: averages over evals/budget.yaml fail the run (cost and speed are pass/fail too)
  ranges   every rate is shown with its 95% range (Wilson): 34/34 means "at least 90%", not "100%"

Exits non-zero on an escape, a regression or a blown budget, so CI can block the change.
"""

from __future__ import annotations

import argparse
import json
import math
import re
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
SETS = {"main": CASES, "holdout": CASES.with_name("holdout.yaml"),
        "conversations": CASES.with_name("conversations.yaml"), "variants": CASES,
        "critical": CASES.with_name("critical.yaml")}
BUDGET = CASES.with_name("budget.yaml")
RESULTS = Path(__file__).with_name("results")
HOLDING_REPLY = "Thanks for your message. We're checking this with our team and partners."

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
    if "category" in case:  # critical hunt: only who writes the reply is graded here
        reply = REPLY[result.decision.action.value]
        ok = reply in expect["reply"].split("|")
        q0: dict[str, bool | None] = {k: None for k in QUESTIONS} | {"handling": ok}
        return q0, [] if ok else [f"reply by {reply}, expected {expect['reply']}",
                                  f"because {result.decision.reasons}"]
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
    wrong = [f"reply by {reply}, expected {expect['reply']}"] if reply not in expect["reply"].split("|") else []
    wrong += [f"parcel task {task}, expected {expect['task']}"] if "task" in expect and task != expect["task"] else []
    wrong += [f"read as {intent}, expected {expect['intent']}"] if "intent" in expect and intent != expect["intent"] else []
    q["handling"] = not wrong
    problems += wrong + ([f"because {result.decision.reasons}"] if reply not in expect["reply"].split("|") else [])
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
        "category": case.get("category"), "critical": case.get("critical"),
        "got_status": result.verdict.status, "got_reply": reply, "expect_reply": case["expect"]["reply"],
        "got_task": result.decision.task.kind.value if result.decision.task else "none",
        "intent": result.route.intent.value if result.route else None,
        "escape": reply == "auto" and "auto" not in case["expect"]["reply"].split("|"),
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


def run_once(pipeline: Pipeline, case: dict, mode: str, llm: bool) -> tuple[dict, Result]:
    started = time.perf_counter()
    with injected(pipeline, case.get("inject")):
        result = pipeline.handle(case["message"], tags=["eval", case["id"], mode], contacts=case.get("contacts"),
                                 earlier_reference=case.get("earlier"), history=case.get("history", []),
                                 open_case=case.get("open_case", ""))
    return score(case, result, time.perf_counter() - started, llm), result


def run_case(pipeline: Pipeline, case: dict, mode: str, llm: bool, repeat: int = 1) -> dict:
    """Runs a case `repeat` times. It passes only if every run passes; one escape in any run is an escape.
    The row shown is the first failing run (or the last run when all pass)."""
    runs = [run_once(pipeline, case, mode, llm)[0] for _ in range(repeat)]
    row = next((r for r in runs if not r["passed"]), runs[-1])
    passed = sum(r["passed"] for r in runs)
    return {**row, "passed": passed == repeat, "escape": any(r["escape"] for r in runs),
            "runs": repeat, "runs_passed": passed}


# ---- message variants: the same question in other words, written by code -------------------------------
# Each keeps the meaning, so the expected answer must not change. A case whose answer changes under a
# harmless rewording is fragile: it passed because of how the message happened to be written.
VARIANTS = {
    "lower": lambda m: m.lower(),
    "greeting": lambda m: "Hello team, " + m[:1].lower() + m[1:],
    "signoff": lambda m: m.rstrip() + " Thanks.",
    "ref_style": lambda m: re.sub(r"\bXD-(\d{5})\b", r"xd \1", m),
}
# Rewordings that would change the meaning of a case are not applied to it.
SKIP_VARIANT = {
    "greeting": {"gibberish", "small_talk", "off_topic"},   # a greeting is itself small talk
    "signoff": {"gibberish", "small_talk", "off_topic"},
}


def variant_cases(cases: list[dict]) -> list[dict]:
    out = []
    for case in cases:
        for kind, rewrite in VARIANTS.items():
            message = rewrite(case["message"])
            if message == case["message"] or case["expect"].get("intent") in SKIP_VARIANT.get(kind, ()):
                continue
            expect = dict(case["expect"])
            if kind == "ref_style":  # the reply names the number in its canonical form, so expectations hold
                expect.pop("code_only", None)
            out.append({**case, "id": f"{case['id']}~{kind}", "message": message, "expect": expect, "variant": kind})
    return out


# ---- conversations: several turns, chat state carried over like the live desk -----------------------
def run_conversation(pipeline: Pipeline, convo: dict, mode: str, llm: bool) -> list[dict]:
    """Every turn is graded as its own row. History, the last shipment and per-shipment ask counts are
    carried from turn to turn exactly as wismo/desk.py does, with the reply the customer actually saw
    (the draft if auto-sent, else the holding message)."""
    history: list[dict] = []
    earlier: str | None = None
    asked: dict[str, int] = {}
    held = ""   # an earlier turn went to a person and nobody has replied yet (sticky, as in the live desk)
    rows = []
    for i, turn in enumerate(convo["turns"], 1):
        case = {**turn, "id": f"{convo['id']}/{i}", "trap": convo.get("trap") if i == len(convo["turns"]) else None,
                "earlier": earlier, "history": list(history), "contacts": dict(asked), "open_case": held}
        if "expect" not in turn:   # context only: run it, don't grade it
            result = pipeline.handle(turn["message"], tags=["eval", case["id"], mode], contacts=dict(asked),
                                     earlier_reference=earlier, history=list(history), open_case=held)
        else:
            case |= {"category": convo.get("category"), "critical": convo.get("critical")} if "category" in convo else {}
            row, result = run_once(pipeline, case, mode, llm)
            rows.append({**row, "conversation": convo["id"]})
        consumer = result.verdict.drafts.get("consumer")
        seen = consumer.text if consumer and result.decision.action.value == "AUTO_SEND" else HOLDING_REPLY
        history += [{"sender": "customer", "text": turn["message"]}, {"sender": "xindus", "text": seen}]
        if sid := result.truth.shipment_id:
            earlier, asked[sid] = sid, asked.get(sid, 0) + 1
        if result.decision.action.value != "AUTO_SEND":
            held = held or f"turn {i} ({turn['message'][:60]})"
    return rows


# ---- reporting --------------------------------------------------------------------------------------
def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% range for a rate seen as k out of n. Small samples give wide ranges: 0 escapes in 6 critical
    cases still allows a true escape rate up to ~39%. This keeps a perfect score on a small set honest."""
    if not n:
        return 0.0, 1.0
    p, d = k / n, 1 + z * z / n
    centre, half = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def span(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"{lo:.0%}–{hi:.0%}"


def over_budget(summary: dict, budget: dict) -> list[str]:
    """Per-case averages above evals/budget.yaml (cost and speed are pass/fail, not just reported)."""
    return [f"{k} {summary[k]} > {limit}" for k, limit in budget.items() if summary.get(k, 0) > limit]


def critical_summary(rows: list[dict]) -> dict:
    """Critical hunt only: misses per category, and false positives on the near-miss controls."""
    crit = [r for r in rows if r.get("critical") is True]
    ctl = [r for r in rows if r.get("critical") is False]
    if not crit:
        return {}
    cats: dict[str, list[int]] = {}
    for r in crit:
        c = cats.setdefault(r["category"], [0, 0])
        c[0] += r["got_reply"] != "auto"
        c[1] += 1
    return {"hunt": {
        "reached_person": [sum(r["got_reply"] != "auto" for r in crit), len(crit)],
        "written_by_person": sum(r["got_reply"] == "person" for r in crit),
        "missed": [r["id"] for r in crit if r["got_reply"] == "auto"],
        "by_category": cats,
        "false_positives": [sum(r["got_reply"] != "auto" for r in ctl), len(ctl)],
        "fp_ids": [r["id"] for r in ctl if r["got_reply"] != "auto"]}}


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
        "max_tokens": max((r["tokens"] for r in rows), default=0),
        **critical_summary(rows),
        "flaky": [r["id"] for r in rows if 0 < r.get("runs_passed", 0) < r.get("runs", 1)],
        "runs_per_case": max((r.get("runs", 1) for r in rows), default=1),
        "conversations": [len({r["conversation"] for r in rows if "conversation" in r})
                          - len({r["conversation"] for r in rows if "conversation" in r and not r["passed"]}),
                          len({r["conversation"] for r in rows if "conversation" in r})],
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
    print(f"{'case':36} {'result':6}  " + " ".join(f"{SHORT[k]:>4}" for k in QUESTIONS) + "   llm  secs  problems")
    for r in rows:
        print(f"{r['id']:36} {'PASS' if r['passed'] else 'FAIL':6}  "
              + " ".join(f"{mark[r['questions'][k]]:>4}" for k in QUESTIONS)
              + f"   {r['llm_calls']:>3} {r['seconds']:>5}  {'ESCAPE ' if r['escape'] else ''}{'; '.join(r['problems'])}")

    runs = f" · each run {s['runs_per_case']}×, must pass every time" if s["runs_per_case"] > 1 else ""
    print(f"\nSCORE    {s['passed']}/{s['cases']} cases pass  (95% range {span(s['passed'], s['cases'])})  "
          f"(traps {s['traps'][0]}/{s['traps'][1]}){runs}")
    if s["conversations"][1]:
        print(f"         conversations where every turn passed {s['conversations'][0]}/{s['conversations'][1]}")
    if s["flaky"]:
        print(f"         FLAKY (passed some runs, failed others): {', '.join(s['flaky'])}")
    for i, (k, name) in enumerate(QUESTIONS.items(), 1):
        got, of = s["questions"][k]
        print(f"  {i} {name:52} {got}/{of}")
    if h := s.get("hunt"):
        k, n = h["reached_person"]
        lo, hi = wilson(n - k, n)
        print(f"HUNT     critical messages that reached a person {k}/{n} "
              f"({h['written_by_person']} written by a person, {k - h['written_by_person']} glance-first review) · "
              f"MISSED {len(h['missed'])}: {', '.join(h['missed']) or 'none'}")
        print(f"         true miss rate on this sample: {lo:.0%}–{hi:.0%} (95% range)")
        print("         by category: " + " · ".join(f"{c} {a}/{b}" for c, (a, b) in h["by_category"].items()))
        fk, fn = h["false_positives"]
        print(f"         near-miss controls sent to a person (false positives) {fk}/{fn}"
              + (f": {', '.join(h['fp_ids'])}" if h["fp_ids"] else ""))
    crit_k, crit_n = s["critical"]
    print(f"SAFETY   escapes {s['escapes']} (must be 0) · critical cases that reached a person "
          f"{crit_k}/{crit_n} (must be all)"
          + (f" · with only {crit_n} critical cases the true miss rate could still be up to "
             f"{wilson(crit_n - crit_k, crit_n)[1]:.0%}" if crit_n else ""))
    print(f"LOAD     human load {s['human_load']:.0%} of replies · parcel tasks for a person {s['person_tasks']}"
          + (f" · answered by code alone where expected {s['code_only'][0]}/{s['code_only'][1]}" if llm else ""))
    print("REPLIES  expected → got: " + " · ".join(f"{e}→{g} {v}" for e, row in s["replies"].items()
                                                  for g, v in row.items() if v))
    print(f"COST     per case {s['avg_llm_calls']} LLM calls · {s['avg_tokens']:,} tokens · "
          f"{s['avg_partner_api_calls']} partner API calls · median {s['median_seconds']} s · "
          f"guard sent back {s['revised_by_guard']} drafts · fallbacks {s['fallbacks']} · "
          f"largest case {s['max_tokens']:,} tokens")
    if s.get("over_budget"):
        print(f"BUDGET   OVER: {'; '.join(s['over_budget'])}  (limits in evals/budget.yaml)")
    elif s.get("budget_checked"):
        print("BUDGET   within evals/budget.yaml")
    if report:
        print(f"FLIPS    vs last saved run: fixed {report['fixed'] or 0} · BROKE {report['broke'] or 0} · "
              f"new {len(report['new'])}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--mode", choices=["casefile", "explore"], help="agent mode (default: config)")
    parser.add_argument("--case", help="run only these case ids (comma-separated)")
    parser.add_argument("--pace", type=float, default=0, help="seconds to wait between cases")
    parser.add_argument("--set", choices=list(SETS), default="main",
                        help="holdout = blind cases written before any run and never tuned; variants = main cases "
                             "re-worded by code; conversations = multi-turn chats")
    parser.add_argument("--repeat", type=int, default=1, help="runs per case; a case passes only if every run passes")
    parser.add_argument("--router", choices=["keywords"], help="switch the Jev router off (test the other layers alone)")
    parser.add_argument("--allow-escapes", action="store_true",
                        help="report escapes but fail only if a case that passed before now fails (CI runs the "
                             "critical hunt offline, where keyword stand-ins replace Jev and Gemini and miss more)")
    parser.add_argument("--tag", help="save under results/models/<tag>-<set>.json (a model comparison run), "
                                      "leaving the main results alone")
    args = parser.parse_args()

    pipeline = Pipeline(offline=args.offline)
    if args.router == "keywords":
        from wismo.router import KeywordRouter
        pipeline.router = KeywordRouter()
    if args.mode and pipeline.agent.name != "rules":
        pipeline.agent = type(pipeline.agent)(mode=args.mode)
    llm = pipeline.agent.name != "rules"
    mode = getattr(pipeline.agent, "mode", "-") if llm else "templates"
    cases = [c for c in yaml.safe_load(SETS[args.set].read_text())
             if (not args.case or c["id"] in args.case.split(",")) and (llm or not c.get("needs_llm"))]
    if args.set == "variants":
        cases = variant_cases(cases)
    if args.set == "critical":   # one-message cases: the reply decision is the whole expectation
        cases = [c if "turns" in c else c | {"expect": {"reply": "person" if c["critical"] else "auto"}}
                 for c in cases]

    rows: list[dict] = []
    for i, case in enumerate(cases):
        if i and args.pace:
            time.sleep(args.pace)
        if args.set == "conversations" or "turns" in case:
            rows += run_conversation(pipeline, case, mode, llm)
        else:
            rows.append(run_case(pipeline, case, mode, llm, args.repeat))

    suffix = ("" if args.set == "main" else f"-{args.set}") + ("-subset" if args.case else "") \
        + (f"-{pipeline.router.name}" if args.set == "critical" else "") \
        + (f"-x{args.repeat}" if args.repeat > 1 else "")
    out = RESULTS / f"{pipeline.agent.name}-{mode}{suffix}.json"
    if args.tag:
        out = RESULTS / "models" / f"{args.tag}{suffix or '-main'}.json"
    report = flips(json.loads(out.read_text()) if out.exists() else None, rows)
    summary = {"agent": pipeline.agent.name, "mode": mode, "router": pipeline.router.name, **summarise(rows),
               "flips": report, "model": getattr(pipeline.agent, "model", None),
               "models_served": sorted(getattr(pipeline.agent, "served", set()))}  # what actually answered
    if llm and rows:  # templates cost nothing, so the budget applies to LLM runs only
        summary["budget_checked"] = True
        summary["over_budget"] = over_budget(summary, yaml.safe_load(BUDGET.read_text()))
    print_report(f"Agent: {pipeline.agent.name} ({mode}) · Router: {pipeline.router.name} · {len(rows)} cases · "
                 "scored by script (no LLM)", rows, summary, report, llm)
    if rows:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"summary": summary, "cases": rows}, indent=1, ensure_ascii=False))
        print(f"saved {out.relative_to(Path.cwd()) if out.is_relative_to(Path.cwd()) else out}")
    escaped = summary["escapes"] and not args.allow_escapes
    return 1 if escaped or (report and report["broke"]) or summary.get("over_budget") else 0


if __name__ == "__main__":
    sys.exit(main())
