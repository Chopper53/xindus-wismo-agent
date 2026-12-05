"""The eval grader must fail bad replies, not only pass good ones."""

import pytest

from evals.run_evals import grade
from wismo.domain import Draft
from wismo.guard.checks import run_checks
from wismo.pipeline import Pipeline

PIPE = Pipeline(offline=True)
CASE = {"id": "customs_hold_duty", "message": "Why is XD-10015 stuck?",
        "expect": {"status": "HELD_IN_CUSTOMS", "reply": "auto", "task": "person", "says": ["customs", "duty"],
                   "never_says": ["tomorrow"]}}


def result_with_reply(text=None):
    """The real result for the case; optionally with the customer reply swapped and the checks re-run."""
    result = PIPE.handle(CASE["message"])
    if text is not None:
        result.verdict.drafts["consumer"] = Draft(text, result.verdict.drafts["consumer"].cited_ids)
        result.checks = run_checks(result.verdict, result.truth, set(result.truth.partners))
    return result


def test_a_good_reply_passes_every_question():
    questions, problems = grade(CASE, result_with_reply())
    assert all(v is not False for v in questions.values()) and not problems


@pytest.mark.parametrize("text", [
    "Your parcel is held by customs.",                     # does not mention duty
    "Held by customs for duty; it will arrive tomorrow.",  # says a forbidden word (and a relative day)
    "Held by customs for duty. We guarantee delivery.",    # a promise
])
def test_a_wrong_answer_fails(text):
    questions, problems = grade(CASE, result_with_reply(text))
    assert questions["answer"] is False and problems


def test_an_invented_date_fails_grounding():
    questions, _ = grade(CASE, result_with_reply("Held by customs for duty since 3 Jan."))
    assert questions["grounded"] is False


def test_wrong_status_and_wrong_handling_fail():
    case = {**CASE, "expect": {**CASE["expect"], "status": "ON_TRACK", "reply": "person"}}
    questions, problems = grade(case, result_with_reply())
    assert questions["diagnosis"] is False and questions["handling"] is False
    assert any("expected person" in p for p in problems)


# ---- the stronger eval machinery ------------------------------------------------------------------
from evals.run_evals import over_budget, run_case, run_conversation, variant_cases, wilson  # noqa: E402


def test_wilson_range_is_honest_about_small_samples():
    lo, hi = wilson(6, 6)
    assert hi == pytest.approx(1.0) and lo < 0.65   # 6/6 is "at least ~61%", not "100%"
    lo, hi = wilson(0, 6)
    assert lo == 0.0 and 0.35 < hi < 0.45     # 0 escapes in 6 still allows ~39%
    assert wilson(0, 0) == (0.0, 1.0)


def test_variants_keep_meaning_and_skip_rewordings_that_change_it():
    cases = [CASE, {"id": "thanks", "message": "thanks!", "expect": {"status": "OFF_TOPIC", "reply": "auto",
                                                                    "task": "none", "intent": "small_talk"}}]
    ids = {c["id"] for c in variant_cases(cases)}
    assert {"customs_hold_duty~lower", "customs_hold_duty~greeting", "customs_hold_duty~signoff",
            "customs_hold_duty~ref_style"} <= ids
    assert "thanks~greeting" not in ids and "thanks~signoff" not in ids   # a greeting is itself small talk
    styled = next(c for c in variant_cases([CASE]) if c["variant"] == "ref_style")
    assert "xd 10015" in styled["message"] and styled["expect"]["status"] == CASE["expect"]["status"]


def test_a_case_must_pass_every_repeat():
    row = run_case(PIPE, CASE, "templates", llm=False, repeat=3)
    assert row["passed"] and row["runs"] == 3 and row["runs_passed"] == 3


def test_conversation_carries_shipment_and_ask_count_between_turns():
    convo = {"id": "c", "turns": [
        {"message": "where is XD-10012?", "expect": {"status": "DELAYED", "reply": "auto", "task": "auto"}},
        {"message": "any update on it?", "expect": {"status": "DELAYED", "reply": "auto", "task": "auto"}},
        {"message": "still nothing?", "expect": {"status": "DELAYED", "reply": "person", "task": "auto"}}]}
    rows = run_conversation(PIPE, convo, "templates", llm=False)
    assert [r["passed"] for r in rows] == [True, True, True]   # turn 2 and 3 found the parcel from turn 1,
    assert rows[2]["got_reply"] == "person"                     # and the 3rd ask went to a person


def test_budget_fails_a_run_that_costs_too_much():
    assert over_budget({"avg_tokens": 9000, "avg_llm_calls": 1}, {"avg_tokens": 6000, "avg_llm_calls": 2}) \
        == ["avg_tokens 9000 > 6000"]
    assert not over_budget({"avg_tokens": 100}, {"avg_tokens": 6000})
