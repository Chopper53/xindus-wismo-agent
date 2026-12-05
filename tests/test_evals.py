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
