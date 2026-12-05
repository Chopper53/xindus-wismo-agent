# External review (ChatGPT, 5 Dec 2026) and our response

ChatGPT reviewed a written summary of the submission (not the repo itself): the brief, the README, all 34 eval
cases and three live runs. Its verdict, and what we accept or dispute after checking the code.

**Scores:** judgement 8.5 · correctness/safety 7 · simplicity 6 · overall 7.4/10, "strong prototype, unproven safety".
**One line:** "The winning walkthrough is not 'look how much I built'. It is 'look how reliably I make decisions
when the shipment data cannot be trusted'."

| # | Its point | Our check | Verdict |
|---|---|---|---|
| 1 | "Grounded" only proves a cited event exists, not that it supports the claim ("now with FedEx [E17]" where E17 is a label) | True. `citations_exist` and `dates_grounded` don't compare the claimed milestone with the event. Traps catch the known phrases (`never_says`), not new ones | **Accept: fixed** (`claims_supported`) |
| 2 | Scoring changed between runs, so 32 → 31 → 34 isn't a like-for-like trend; add 15–20 blind cases and freeze the scorer | True. Every change was a synonym for the same fact, but the 34/34 is on cases we tuned against | **Accept: fixed** (12 blind cases, 9/12 first run) |
| 3 | Separate "the parcel is late" from "the data is late" | Was partly done with flags; now a separate `data_trust` field (fresh / stale / incomplete / unavailable / conflicting) shown in the inbox | **Accept: fixed** |
| 4 | Promised date underused | We disputed this (it drives two flags), then a blind case proved it right: a moving parcel past its promise was still "on track". **Fixed**: the promise now sets DELAYED | **Accept: fixed** |
| 5 | Confirmed handover then 5 days with no scan isn't covered | Wrong: XD-10012 (FedEx picked up, feed stale 5+ days); our summary to it left that out | Dispute |
| 6 | Repeated messages could create duplicate partner chases | True: only one case per shipment per chat. Now one open chase per shipment across all chats | **Accept: fixed** |
| 7 | Anyone with a number sees the full journey | True of every tracking page; drafts for the seller and partner are never shown to the customer. Needs auth before production | Accept (prod) |
| 8 | Repo not pushed | True: deliverable | **Accept: done** (private GitHub repo) |
| – | Cut the tech dashboard, Langfuse, the router | Partly disagree: the tech view is how we prove every claim traces back; the router is what keeps LLM calls at 0.7 a case. Agree not to spend walkthrough time on them | Dispute |

**Should the scorer use an LLM judge?** Both reviews agree: no. Deterministic checks gate; an LLM judge could
only be an advisory tone report.
