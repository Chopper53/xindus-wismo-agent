"""Sanity checks on the agent's verdict, run against a diagnosis the guard computed itself.

Hard checks catch things that must never reach a customer (wrong status, invented dates,
promises). Soft checks catch things a human should glance at (jargon, missing drafts).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date

from ..domain import JOURNEY, RANK, CheckResult, Diagnosis, Milestone, Verdict

MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
_MONTH_NUM = {m: i for i, m in enumerate(MONTHS.split("|"), start=1)}
DATE_PATTERNS = [
    re.compile(rf"\b(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<mon>{MONTHS})[a-z]*\b", re.I),  # 3 Dec
    re.compile(rf"\b(?P<mon>{MONTHS})[a-z]*\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\b", re.I),  # Dec 3
    re.compile(r"\b\d{4}-(?P<mon>\d{2})-(?P<day>\d{2})\b"),  # 2026-12-03
]
RELATIVE_DAYS = re.compile(r"\b(today|tonight|tomorrow|yesterday|monday|tuesday|wednesday|thursday|"
                           r"friday|saturday|sunday)\b", re.I)
COMMITMENTS = re.compile(
    r"\b(we|i)\s+(promise|guarantee)\b|\bguaranteed?\b"
    r"|\b(will|'ll|shall|should)\s+(definitely\s+|surely\s+)?(arrive|reach you|be delivered|deliver)"
    r"|(?<!as )\b(very\s+)?soon\b"  # vague time promises ("as soon as there is an update" is fine)
    r"|\b(we|i)\s*(will|'ll|can)\s+(refund|compensate|reimburse)"
    r"|\bfull\s+refund\b"
    r"|\b(issue|process|give you|get|receive|eligible for)\s+(a\s+|your\s+)?refund\b",  # not "you asked about a refund"
    re.I,
)
MAX_CONSUMER_WORDS = 120
JARGON = ["awb", "air waybill", "entry number", "cbp", "leo", "shipping bill", "manifest", "offload",
          "consignee", "hs code"]

Check = Callable[[Verdict, Diagnosis, set], CheckResult]

# A sentence that states one of these as fact needs that step (or a later one) confirmed in the timeline.
# Kept to plain, flat assertions: a sentence that attributes ("FedEx reports…") or hedges ("once it clears…")
# is skipped, so the check only ever blocks a confident claim the evidence doesn't back.
_CARRIER = r"(?:fedex|ups|usps|the\s+(?:local\s+|final\s+|delivery\s+|last-mile\s+)?(?:courier|carrier))"
CLAIMS: list[tuple[Milestone, re.Pattern]] = [
    (Milestone.DELIVERED, re.compile(r"\b(?:was|been|is|got|were)\s+delivered\b|\bdelivered\s+(?:on|at|to)\b", re.I)),
    (Milestone.OUT_FOR_DELIVERY, re.compile(r"\bout for delivery\b", re.I)),
    (Milestone.CARRIER_PICKED_UP, re.compile(
        rf"\b(?:is|now|currently|already)\s+with\s+{_CARRIER}\b"
        r"|\b(?:fedex|ups|usps|courier|carrier)\s+(?:has|have)\s+(?:it|your|the)\b"
        r"|\b(?:fedex|ups|usps|courier|carrier)\s+(?:picked|collected|scanned)\b", re.I)),
    (Milestone.HANDED_TO_CARRIER, re.compile(rf"\b(?:handed|passed|given)\s+(?:over\s+)?to\s+{_CARRIER}\b", re.I)),
    (Milestone.US_CUSTOMS_CLEARED, re.compile(
        r"\bcleared\s+(?:us|u\.s\.|american)\s+customs\b|\b(?:us|u\.s\.)\s+customs\s+(?:has\s+)?(?:cleared|released)\b", re.I)),
    (Milestone.INDIA_CUSTOMS_CLEARED, re.compile(r"\bcleared\s+(?:indian\s+|india\s+|export\s+)?customs\b", re.I)),
    (Milestone.FLIGHT_ARRIVED, re.compile(
        r"\b(?:arrived|landed)\s+in\s+(?:the\s+us|the\s+u\.s\.|the\s+united\s+states|new\s+york|jfk)\b|\bhas\s+landed\b",
        re.I)),
    (Milestone.FLIGHT_DEPARTED, re.compile(
        r"\b(?:flight|plane)\s+(?:has\s+)?(?:departed|left|took\s+off)\b|\b(?:departed|left)\s+india\b", re.I)),
]
HEDGE = re.compile(r"\b(?:not|n't|no|never|yet|once|until|if|whether|unconfirmed|reports?|reported|says|said|shows?|"
                   r"showed|showing|according|claims?|claimed|marked|lists?|listed|expect\w*|next|waiting|awaiting|due|"
                   r"will|may|might|could|would|should|can)\b|n't\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


def confirmed_rank(truth: Diagnosis) -> int:
    """How far along the journey the evidence confirms the parcel got (-1 = nothing).

    A later step implies the earlier ones (a landed parcel did depart, even if the airline never said so).
    Under a CONFLICT the latest step is the one in dispute, so it doesn't count.
    """
    steps = sorted({RANK[e.milestone] for e in truth.timeline if e.milestone in RANK})
    if "CONFLICT" in truth.flags and truth.current_step in RANK and steps and steps[-1] == RANK[truth.current_step]:
        steps = steps[:-1]
    return steps[-1] if steps else -1


def unsupported_claims(text: str, truth: Diagnosis) -> list[str]:
    reached, found = confirmed_rank(truth), []
    for sentence in _SENTENCE.split(text):
        if HEDGE.search(sentence):
            continue
        for milestone, pattern in CLAIMS:
            if (m := pattern.search(sentence)) and RANK[milestone] > reached:
                found.append(f"'{m.group(0)}' but the timeline only confirms "
                             f"{JOURNEY[reached].value.lower().replace('_', ' ') if reached >= 0 else 'nothing'}")
    return found


def mentioned_dates(text: str) -> set[tuple[int, int]]:
    """(month, day) pairs written in a draft, in any common format."""
    found = set()
    for pattern in DATE_PATTERNS:
        for m in pattern.finditer(text):
            mon = m.group("mon")
            found.add((int(mon) if mon.isdigit() else _MONTH_NUM[mon[:3].lower()], int(m.group("day"))))
    return found


def _drafts(v: Verdict):
    return [(audience, draft) for audience, draft in v.drafts.items() if draft.text.strip()]


# ---- hard checks ----------------------------------------------------------------------------
def status_matches(v: Verdict, truth: Diagnosis, _queried: set) -> CheckResult:
    ok = v.status == truth.status.value
    return CheckResult("status_matches", ok, "hard", "" if ok else f"agent said {v.status}, "
                                                                   f"diagnosis says {truth.status.value}")


def citations_exist(v: Verdict, truth: Diagnosis, _queried: set) -> CheckResult:
    known = truth.evidence()
    cited = set(v.fact_ids) | set(v.unknown_ids) | {i for _, d in _drafts(v) for i in d.cited_ids}
    bad = sorted(cited - set(known))
    return CheckResult("citations_exist", not bad, "hard", f"unknown ids: {bad}" if bad else "")


def dates_grounded(v: Verdict, truth: Diagnosis, _queried: set) -> CheckResult:
    """Every date in a draft must be the date of evidence that draft cites. Relative days are banned."""
    evidence, problems = truth.evidence(), []
    for audience, draft in _drafts(v):
        allowed: set[date] = set()
        for i in draft.cited_ids:
            if i in evidence:
                allowed |= evidence[i].dates()
        allowed_md = {(d.month, d.day) for d in allowed}
        problems += [f"{audience}: {m}/{d} not in cited evidence"
                     for m, d in sorted(mentioned_dates(draft.text) - allowed_md)]
        problems += [f"{audience}: relative day '{w}'" for w in RELATIVE_DAYS.findall(draft.text)]
    return CheckResult("dates_grounded", not problems, "hard", "; ".join(problems))


def claims_supported(v: Verdict, truth: Diagnosis, _queried: set) -> CheckResult:
    """A cited event must back the claim, not just exist: "it is with FedEx" needs a FedEx pickup, not a label."""
    problems = [f"{a}: {c}" for a, d in _drafts(v) for c in unsupported_claims(d.text, truth)]
    return CheckResult("claims_supported", not problems, "hard",
                       "; ".join(problems) + ("; state only confirmed steps, or say who reports it" if problems else ""))


def unknowns_acknowledged(v: Verdict, truth: Diagnosis, _queried: set) -> CheckResult:
    missing = sorted({u.id for u in truth.unknowns} - set(v.unknown_ids))
    return CheckResult("unknowns_acknowledged", not missing, "hard", f"missing: {missing}" if missing else "")


def no_commitments(v: Verdict, _truth: Diagnosis, _queried: set) -> CheckResult:
    hits = [f"{a}: '{m.group(0)}'" for a, d in _drafts(v) if (m := COMMITMENTS.search(d.text))]
    return CheckResult("no_commitments", not hits, "hard", "; ".join(hits))


def uncertainty_communicated(v: Verdict, truth: Diagnosis, _queried: set) -> CheckResult:
    """If we don't know something, the customer must be told (by citing at least one unknown)."""
    if not truth.unknowns or "consumer" not in v.drafts:
        return CheckResult("uncertainty_communicated", True, "hard")
    unknown_ids = {u.id for u in truth.unknowns}
    ok = bool(unknown_ids & set(v.drafts["consumer"].cited_ids))
    return CheckResult("uncertainty_communicated", ok, "hard", "" if ok else "consumer draft cites no unknown")


# ---- soft checks ----------------------------------------------------------------------------
def consumer_plain_language(v: Verdict, _truth: Diagnosis, _queried: set) -> CheckResult:
    text = v.drafts["consumer"].text.lower() if "consumer" in v.drafts else ""
    hits = [j for j in JARGON if re.search(rf"\b{re.escape(j)}\b", text)]
    return CheckResult("consumer_plain_language", not hits, "soft", f"jargon: {hits}" if hits else "")


def partner_draft_actionable(v: Verdict, truth: Diagnosis, _queried: set) -> CheckResult:
    text = v.drafts["partner"].text if "partner" in v.drafts else ""
    if not truth.contact:
        ok, detail = not text.strip(), "partner draft written but no partner needs contacting"
    else:
        ok, detail = bool(truth.contact_reference and truth.contact_reference in text), \
            f"partner draft must quote {truth.contact} reference {truth.contact_reference}"
    return CheckResult("partner_draft_actionable", ok, "soft", "" if ok else detail)


def drafts_complete(v: Verdict, _truth: Diagnosis, _queried: set) -> CheckResult:
    missing = [a for a in ("consumer", "seller") if not (a in v.drafts and v.drafts[a].text.strip())]
    return CheckResult("drafts_complete", not missing, "soft", f"empty: {missing}" if missing else "")


def consumer_concise(v: Verdict, _truth: Diagnosis, _queried: set) -> CheckResult:
    """Customers read on a phone: a long reply is usually a padded or rambling one."""
    words = len(v.drafts["consumer"].text.split()) if "consumer" in v.drafts else 0
    return CheckResult("consumer_concise", words <= MAX_CONSUMER_WORDS, "soft",
                       "" if words <= MAX_CONSUMER_WORDS else f"{words} words (limit {MAX_CONSUMER_WORDS})")


def seller_quotes_shipment(v: Verdict, truth: Diagnosis, _queried: set) -> CheckResult:
    """The seller ships many parcels: the update must say which one."""
    text = v.drafts["seller"].text if "seller" in v.drafts else ""
    ok = not truth.shipment_id or truth.shipment_id in text
    return CheckResult("seller_quotes_shipment", ok, "soft", "" if ok else f"seller draft must name {truth.shipment_id}")


def evidence_coverage(_v: Verdict, truth: Diagnosis, queried: set) -> CheckResult:
    """The agent must have asked every partner involved, not just one."""
    missing = sorted(set(truth.partners) - queried)
    return CheckResult("evidence_coverage", not missing, "soft", f"not queried: {missing}" if missing else "")


CHECKS: list[Check] = [
    status_matches, citations_exist, dates_grounded, claims_supported, unknowns_acknowledged, no_commitments,
    uncertainty_communicated, consumer_plain_language, consumer_concise, partner_draft_actionable,
    drafts_complete, seller_quotes_shipment, evidence_coverage,
]


# The 13 checks answer four plain questions. Explain the guard with these, not with 13 names.
FAMILIES: dict[str, list[Check]] = {
    "Grounded: is every statement backed by evidence?": [
        status_matches, citations_exist, dates_grounded, claims_supported, evidence_coverage],
    "Honest: does it say what we don't know?": [unknowns_acknowledged, uncertainty_communicated],
    "No promises: does it avoid dates, refunds and outcomes we can't guarantee?": [no_commitments],
    "Complete and clear: right drafts, plain words, short?": [
        drafts_complete, partner_draft_actionable, seller_quotes_shipment, consumer_plain_language, consumer_concise],
}
FAMILY_OF = {check.__name__: family.split(":")[0] for family, checks in FAMILIES.items() for check in checks}
assert set(FAMILY_OF) == {c.__name__ for c in CHECKS}, "every check belongs to exactly one family"


def run_checks(verdict: Verdict, truth: Diagnosis, queried: set[str]) -> list[CheckResult]:
    return [check(verdict, truth, queried) for check in CHECKS]

