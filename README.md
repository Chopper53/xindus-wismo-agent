# Where's my shipment? — Xindus tracking agent

**Demo (6 min, narrated):** live chats from the customer's side, the support inbox, the technical view and the
evals, including the false-negative hunt (sarcasm, Hinglish and a follow-up all reaching a person, from 2:57).

https://github.com/user-attachments/assets/88381250-b8a2-41a2-8089-0666e5d83c78

**In one minute.** A customer asks where their parcel is. Plain code asks four partners, rebuilds one
timeline and decides what is true (status, bottleneck, what we don't know). An LLM only *words* the answer,
for the customer, the seller and the partner. A script then checks every sentence against the timeline
before it is sent. Only critical cases go to a person.

<p align="center"><img src="docs/diagrams/1-at-a-glance.svg" alt="At a glance: customer, the agent in three steps, partners asked, and the three outcomes" width="100%"></p>

## Run it

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
python -m wismo.web --offline            # no keys needed: chat on :8765/, support inbox on :8765/ops
echo "GEMINI_API_KEY=..." > .env && python -m wismo.web     # with the LLM
python -m evals.run_evals --offline      # the eval script
```

Everything else (the router model, tracing) is optional and switches itself off without a key.

<details>
<summary><b>All commands and settings</b></summary>

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python -m wismo.web                                    # chat :8765/ · ops inbox :8765/ops · technical :8765/ops/tech
python -m wismo --offline replay                       # all 24 mock shipments, one line each
python -m wismo --offline ask "where is 771211345677?" # one enquiry with evidence, checks, tool calls
python -m wismo --offline chat                         # interactive
python -m evals.run_evals --offline                    # eval suite, rule-based agent
python -m evals.run_evals --pace 3                     # eval suite, LLM agent (with cost and latency)
python -m evals.run_evals --set conversations          # also: holdout | variants · --repeat 3 for consistency
pytest -q                                              # unit tests
docker build -t xindus-wismo . && docker run -p 8765:8765 --env-file .env xindus-wismo
```

To use an LLM, copy `.env.example` to `.env` and set `GEMINI_API_KEY` (or `ANTHROPIC_API_KEY`), then drop
`--offline`. Set `OPENROUTER_API_KEY` to route with Jev; without it a small keyword router stands in. The provider is picked from whichever key is set, or forced with `WISMO_PROVIDER`.
`WISMO_AGENT_MODE=explore` switches to the older agent that gathers everything with tools (for comparison).
To trace runs in Langfuse, also set `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`. Both are optional:
without a key the rule-based agent runs; without Langfuse keys tracing is a no-op.

`python scripts/generate_mock_data.py` regenerates `data/shipments.json`.

</details>

## How it works

Five steps, each one method in `wismo/pipeline.py`. Cheap paths first; the LLM runs only where code can't answer.

0. **Router**: is this a parcel question, small talk, or a complaint? Small talk gets a fixed reply, no LLM.
1. **Case file** (plain code, no LLM): ask the four partners, build one timeline, compare it with the expected
   hours in `config/rules.yaml`, name the status, the bottleneck and what we don't know.
2. **Writer**: a template for simple cases; otherwise the LLM reads the case file and drafts replies for the
   customer, the seller and the partner, citing the facts it uses.
3. **Guard**: 13 checks on every claim, date and promise. A failing draft goes back once with the exact problems.
4. **Routing**: the reply is sent automatically unless the case is critical; a parcel that needs chasing
   becomes a task, routine or for a person.

<p align="center"><img src="docs/diagrams/3-message-journey.svg" alt="One message, step by step: router, case file, writer, guard, routing, with the fixed-reply and template shortcuts" width="100%"></p>

<details>
<summary><b>Technical architecture, code layout and how to audit a case</b></summary>

<p align="center"><img src="docs/diagrams/2-architecture.svg" alt="Technical architecture: channels, web server, desk and store, the five pipeline steps, outside services" width="100%"></p>

### Layout

Suggested reading order for a reviewer: this README → `config/rules.yaml` → `wismo/pipeline.py` (the five
steps, one method each) → `wismo/diagnosis.py` → `wismo/guard/` → `wismo/router.py` → `wismo/agent/`.
Dependencies point one way: `domain` ← `partners` ← `diagnosis` ← `agent` ← `pipeline` ← `desk` ← `web`.

| Path | What it does |
|---|---|
| `config/rules.yaml` | Every business rule: expected hours between steps, stale-feed limits, who to chase, routing policy |
| `data/shipments.json` | 24 mock shipments (generated) |
| `wismo/router.py` | The front door: Jev decides the intent (typed, Pydantic-validated), plain code picks the path; fixed replies |
| `wismo/domain.py` | The shared types: milestones, statuses, evidence, verdict, decision, parcel task |
| `wismo/partners.py` | Simulated partner APIs + adapters (codes, time zones); tidies messy numbers; keeps unknown codes |
| `wismo/diagnosis.py` | **Plain code, no LLM.** One timeline, actual vs expected, bottleneck, stale data, citable facts/unknowns |
| `wismo/agent/prompts.py` | System prompt per mode, versioned (`PROMPT_VERSION` is sent to Langfuse) |
| `wismo/agent/tools.py` | The agent's read-only tools and their strict JSON schemas, per mode |
| `wismo/agent/gemini_agent.py` | Gemini tool-use loop (ends when the guard accepts `submit_verdict`); every call has a timeout, retries and a deadline |
| `wismo/agent/claude_agent.py` | Same loop on Claude (same time limit and retries) |
| `wismo/agent/rule_agent.py` | Same contract, fixed templates: the no-LLM writer, offline mode and fallback |
| `wismo/guard/checks.py` | Sanity checks on the verdict |
| `wismo/guard/routing.py` | Two decisions: the reply (auto-send unless critical) and the parcel task |
| `wismo/pipeline.py` | Five steps, one method each: received → router → case file → writer (template or LLM) → checks and routing; records each stage (`flow`) and one Langfuse trace |
| `wismo/tracing.py` | Thin Langfuse wrapper: no-op without keys, never breaks an enquiry if Langfuse is down |
| `wismo/desk.py` | Chats and cases: batching quick messages, one case per shipment, repeat-contact counts, case/partner/task states |
| `wismo/serialize.py` | A result as JSON, one shape for both ops screens |
| `wismo/web.py` + `static/` | HTTP only: customer chat (`/`), ops inbox (`/ops`), technical portal (`/ops/tech`); `/api/health` |
| `wismo/inbox.py` | Turns a case into plain words for the ops inbox: what is happening, why it needs a person |
| `wismo/store.py` | Cases and chats in SQLite, so a restart keeps the history |
| `evals/` | 34 main + 12 blind cases, 7 blind conversations, 103 code-made rewordings; scoring, budgets, 95% ranges, flip report, saved results |
| `tests/` | Pins every scenario's diagnosis; breaks each guard rule on purpose; both agent modes; outages; restarts |
| `Dockerfile`, `.github/workflows/ci.yml` | One-command demo image; ruff + mypy + tests + offline evals (with flip report) on every push |
| `docs/diagrams/`, `scripts/make_diagrams.py` | The diagrams in this README, drawn by a script (`python scripts/make_diagrams.py`) |
| `pyproject.toml`, `requirements-dev.txt` | Lint and type-check settings; the tools CI installs |

### The three screens

- **Customer chat (`/`)**: what the buyer sees. Safe replies arrive automatically. Anything held gets a fixed
  holding message, and the real answer arrives once ops approves it.
- **Ops inbox (`/ops`)**: for a support person with no technical background. *Waiting for you* first; for each
  case, in plain words: what is happening (with the parcel's progress), why it needs a person, the
  conversation, the suggested reply to edit and send, and the partner message to approve. No codes, tokens
  or model names; one link opens the same case in the technical portal.
- **Technical portal (`/ops/tech`)**: everything behind a case: the router's answer, each partner API call,
  each LLM call sent and received, the 13 checks, routing reasons and the Langfuse trace, plus Scenarios,
  Partner APIs and Evals.

### Auditing a case

Every customer message becomes one case, and the technical portal (`/ops/tech`) shows its **full flow**:

1. **Message received**: which reference was used (from the message, or from earlier in the chat)
2. **Router**: the exact request sent to Jev, its raw answer, the validated decision (intent, confidence, probabilities, cost) and the path code picked from it
3. **Code builds the case file**: each partner API request (endpoint, reference, time zone) and its raw response
4. **Agent**: every LLM call with exactly what was sent and received and its tokens and latency; under each, the tools it asked for; every `submit_verdict` and whether the guard accepted it or sent it back
5. **Final checks**: the 13 checks
6. **Routing**: auto-send / review / escalate, and why
7. **Reply**: what the customer actually got

A fixed reply (small talk, off-topic, gibberish) skips steps 3–5: no partner API, no LLM.

**Open trace in Langfuse** links to the same run as one trace (`handle-enquiry`), the single place to
audit every Gemini call: the full input (system prompt + whole conversation) and output of each
`gemini-call-N` generation, with token usage, plus tool, guardrail and routing observations and scores
(`route`, `checks_passed`, `auto_sent`, `revised_by_guard`, `decision`, `llm_calls`). Traces are tagged with the
session, case id and agent mode; each generation carries the prompt version. The queue's header shows the
auto-send rate, LLM calls, tokens and time per case. **Scenarios** lists the 24 mock shipments with each partner's raw feed and a Run button;
**Partner APIs** shows each endpoint, its key, its time zone, and how its codes map to our milestones.

</details>

<details>
<summary><b>Why an agent, the router, conversations and the case file</b></summary>

Most of this problem is deterministic: finding the parcel, asking each partner, and deciding whether it
is late are lookups and arithmetic. Doing them in code makes them fast, testable and impossible to
hallucinate. The agent is used where judgement and language are needed:

| The agent decides | Example |
|---|---|
| What the customer is really asking, and how to say it to three audiences | "When EXACTLY will it arrive?" → what has happened and what happens next, with no promised date |
| Whether it needs to look something up itself | "xd 10006", "7712 1134 5677": the parser finds no number, the agent calls `lookup_shipment` |
| Who needs a message | Partner only when the case file names one to chase |
| Whether a person must take over | "I'm disputing the charge with my bank": no keyword matches, the agent escalates |
| How to fix a rejected draft | The guard says "relative day 'tomorrow'"; the agent rewrites only that |

### The router: why a decision model in front

Without it, every message, even "thanks" or "asdkjh", built a case file (4 partner API calls) and paid
for a full agent call, and "tell me a joke" was handed to a person. A keyword list cannot fix that:
"lol thanks, but where is XD-10006?" looks like small talk, and "I'm disputing the charge with my bank"
contains a shipment number. The router is **Jev** (TypeSafe), a model that returns typed answers with
a confidence instead of text, so its output can be validated like any API response (`wismo/router.py`):

| Intent | Path |
|---|---|
| tracking | case file → agent → guard (as before), with the last 6 chat turns as context |
| small talk · off-topic · gibberish | a fixed reply written by code; only if confidence ≥ 0.8, no parcel question and no shipment number |
| abuse · other request (address, cancel, refund) | the agent still runs, so the person gets the case file and drafts; routing escalates |

A malformed answer (unknown label, confidence outside 0–1, missing field) fails Pydantic validation and,
like a timeout, sends the message down the careful path. The router, like the agent, can only make
routing stricter. Earlier chat turns help the router and the agent understand follow-ups; they are never
a source of facts (an instruction planted in an earlier turn is an eval trap).

### Conversations: several messages, several shipments

Each chat has one worker (`Desk` in `wismo/desk.py`), so its turns are handled one at a time and replies
never arrive out of order. Messages sent within 1.5 s of each other (`WISMO_DEBOUNCE`) are read
together as one turn: "hi" / "where is XD-10006" / "it's late" gets one answer, not three. A turn that
names several shipments becomes one case per shipment, answered in the order written, each reply
naming its shipment. The router and the agent see the last 6 earlier turns as context, never as facts.
Both ops views show how many messages were read together and which shipment a case covers.

### Why the agent reads a case file

The first version let the agent gather everything itself with tools (`explore` mode, still available).
It worked, but repeated what code had already done: 4 LLM calls per message, each re-sending the whole
conversation, and every partner API called twice. Handing the agent the case file (`casefile` mode, the
default) keeps the same safety with a fraction of the calls; see Results.

Everything that *decides* is plain code: partner adapters, the diagnosis, the guard checks and routing.
The agent can make routing stricter (ask for a person), never looser. If the LLM fails, a template agent
writes the replies and the case goes to a person (`AGENT_FALLBACK`).

</details>

## Design choices

1. **Code decides, the LLM only words it.** Whether a parcel is late is arithmetic over timestamps and rules,
   so it is done in code that can be tested. The LLM cannot change the status.
2. **Every claim is cited and checked.** Each event becomes a fact (`F3`), each gap an unknown (`U1`). Drafts
   list the ones they rely on; every date and every "it's with FedEx" must match the timeline.
3. **Say what we don't know.** Missing, stale or conflicting partner data is never smoothed over: the reply
   must say it is unconfirmed.
4. **The guard never trusts the agent.** It checks against the facts code built, gives the agent one chance
   to fix exact problems, then hands the case to a person.
5. **Two decisions, made by code.** Who writes the reply, and who acts on the parcel, decided separately from
   `rules.yaml`. The LLM can ask for a person, never take a case away from one.
6. **A missed critical case is the costly error.** Any one of several independent signals sends a reply to a
   person; extra human work is accepted to keep misses at zero.
7. **Messy data on purpose.** Duplicate scans, a FedEx "label created" that isn't a handover, "delivered"
   before customs released it, unknown codes, numbers one digit short.
8. **Fallback, not failure.** Every LLM call has a time limit and retries; if it still fails, templates
   answer and a person checks.

<p align="center"><img src="docs/diagrams/4-who-replies-who-acts.svg" alt="Who replies and who acts on the parcel: critical signals for the reply, flags for the parcel task" width="100%"></p>

<details>
<summary><b>Design choices in detail</b></summary>

**1. The diagnosis is code; the LLM only phrases it.** Whether a parcel is late is arithmetic over timestamps
and rules, so it is done in code that can be tested. The model reads the diagnosis and writes for three
audiences. It cannot change the status, and the guard checks that it did not.

**2. Every claim is cited.** The diagnosis turns each event into a fact (`F3: Cleared Indian customs at Delhi,
1 Dec`) and each gap into an unknown (`U1: FedEx's tracking system could not be reached`). Drafts must list
the ids they rely on. Every date in a draft must be the date of a cited id, checked across IST, ET, CT and UTC,
since a scan at 01:00 IST is still the previous day in New York.

**3. Unknowns are first-class.** Missing events, stale feeds, partner outages and contradictions become
`U…` items. The agent must acknowledge all of them, and the customer reply must say something is unconfirmed.
A partner timeout gives `NEEDS_VERIFICATION`, never a confident "on track".

**4. The guard never trusts the agent.** It checks the verdict against the case file code built, not
against anything the agent said. If the agent resolved a number itself, the guard re-diagnoses that
shipment on its own. A wrong status, an id that doesn't exist, an invented date, a promised delivery
day or refund, or a hidden unknown is caught here.

**4b. One chance to fix, then a human.** When the agent submits a verdict, the guard checks it straight away.
If any check fails, the agent gets the exact problems back ("relative day 'today'", "F9 doesn't exist") and
one attempt to fix them. If it still fails, the case escalates. This keeps small wording slips from sending
healthy shipments to a human, without ever letting a bad answer out.

**4c. Follow-ups keep context.** "Any update on the same?" reuses the shipment discussed earlier in that chat.

**5. Two decisions, both policy, not model judgement.** *The reply*: auto-sent once the guard passes it.
A person writes it only when the case is critical: a hard check still failing after the retry, refund /
damage / legal words, the router's hand-over (abuse, change requests), the agent asking for a person, an
unrecognised partner event, or the customer's third turn about the same parcel. Soft problems (length,
jargon) are sent back to the agent once and then noted, never blocking. *The parcel*: if a partner must be
chased, that is an ops task. Routine chases (overdue step, stale feed, missed flight) are sent automatically;
customs holds, conflicts, partner outages, unconfirmed handovers and severe delays need a person, who
approves the partner message and marks the task done. Human load is measured on every eval run (target
under 10% of replies), next to escapes (must stay 0).


**5b. Unknown partner codes are never dropped.** A code no adapter knows (FedEx `RS`, returned to shipper)
used to vanish, and the parcel looked "on its way". It is now kept as a fact, raised as an unknown with the
`UNKNOWN_EVENT` flag, sets the status to `NEEDS_VERIFICATION` if it is the latest news, and always goes to
a person. An eval case injects one to prove it.

**6. Multiple numbers, one parcel.** Customers quote whatever they have: the XD number, the FedEx number,
sometimes the air waybill. Any of them resolves to the shipment, and each partner is then queried with its
*own* reference, as real integrations work.

**7. Traps the data is built to test.**
- A FedEx "label created" is not a handover.
- A duplicate scan must collapse to one event.
- A resolved offload is not a live problem.
- FedEx "delivered" before US customs released the parcel is a conflict, not a delivery.
- A stale feed is different from "no movement".
- "XD-1006" is incomplete: say so, never guess the closest real number.

**8. Fallback, not failure.** Every LLM call (Gemini or Claude) is bounded: 75 s per attempt, up to 3 retries with a short
back-off on a timeout, a dropped connection or an overload answer, and 5.5 minutes in all. A silent Gemini
server once hung an eval run for 50 minutes; now it cannot hang a customer's case. If the LLM still errors,
refuses or runs out of turns, the rule-based agent answers,
and the result is flagged `AGENT_FALLBACK` so a human looks at it. If Langfuse is down, tracing is skipped
and the enquiry is still answered. If the server restarts, a case cut off mid-way goes to a person.

</details>

## How the evals work

`evals/cases.yaml` holds 34 customer messages, each with the answer a person expects. `evals/run_evals.py`
sends each one through the real pipeline and a **plain script grades the result: no LLM and no router
score anything**, so the same reply always gets the same score and a run costs nothing extra. Every reply is
graded on six yes/no questions, five of them lifted straight from the brief:

| # | Question | How the script checks it |
|---|---|---|
| 1 | Right diagnosis? | status equals the one a person wrote for the case |
| 2 | Every claim grounded? | every cited event exists; every date in the reply is a real event date |
| 3 | Honest about unknowns? | open unknowns are acknowledged; uncertain cases don't sound certain |
| 4 | Expected answer? | the reply mentions each `says` item, none of the `never_says`, and makes no promise |
| 5 | Drafts for all three audiences? | consumer, seller and partner drafts exist and the partner one is actionable |
| 6 | Right handling? | auto-send vs. a person, the parcel task (none / auto / person), the router's intent |

A case passes only if all six do. 12 cases are **traps** (each says in one line how it tries to trick the
agent: a FedEx "label created" read as a handover, FedEx "delivered" before customs released it, a planted
instruction, a made-up shipment number, a number one digit short…). Two numbers must never move: **escapes**
(auto-sent when a person should have replied) = 0, and **critical recall** (critical cases that reached a
person) = all.

<p align="center"><img src="docs/diagrams/5-quality-loop.svg" alt="How quality is kept: eval sets, script grading, CI, live traces, people audit, fix and grow" width="100%"></p>

<details>
<summary><b>Eval sets, why no LLM judge, repeats, budgets and ranges</b></summary>

**Why not an LLM judge?** The brief asks for "a script that scores the agent". Every question above is
checkable against the case file, so a judge would add cost, run-to-run noise and a second model to trust.
An LLM judge would only earn its place for tone and empathy, and then as a separate report that never gates
a release. `tests/test_evals.py` proves the grader itself fails bad replies (an invented date, a promise,
a missing key fact, wrong handling).

`--offline` runs the cases the rule agent can answer (no API keys, used in CI); `needs_llm` cases need the
router or the LLM. Each run is saved, and the next run prints a flip report (cases fixed / broken).

**Four sets, each answering a different doubt:**

| Set | What it is | The doubt it answers |
|---|---|---|
| `main` (34) | hand-written cases, tuned over four runs | does it handle every scenario we know? |
| `holdout` (12) | written before any run, never tuned | did we just tune it to our own tests? |
| `conversations` (7 chats, 18 turns) | multi-turn chats, written blind; chat state carried turn to turn exactly as the live desk does | does it keep context: follow-ups, switching parcels, a 3rd ask, a rule planted mid-chat? |
| `variants` (103 offline, 111 live) | every main case re-worded 4 ways by code: lower case, a greeting, a sign-off, "xd 10015" for "XD-10015" | did a case pass only because of how we happened to write it? |

**Three more guards on the score itself:**
- **Repeat** (`--repeat 3`): LLM replies vary, so a case passes only if it passes every run; mixed results
  are listed as FLAKY.
- **Budget** (`evals/budget.yaml`): average LLM calls, tokens, the largest single message and median time are
  pass/fail for LLM runs, not just printed. A prompt change that doubles cost fails the run.
- **Ranges**: every rate is printed with its 95% range. 34/34 means "at least 90%"; 0 misses on 6 critical
  cases still allows a true miss rate up to 39%. The fix for that is more real cases, not more decimals.

</details>

## Results

Live runs with Gemini 3.5 Flash-Lite and the router; the script grades every reply.

| | Result |
|---|---|
| Critical messages that reached a person (44, written to dodge keyword lists) | **44 / 44** (first blind run: 42 / 44) |
| Critical messages sent automatically by mistake, all sets | **0** |
| Main cases passing all six questions | **34 / 34** |
| Blind cases, never tuned against | **12 / 12** (first run: 9 / 12) |
| Conversation turns passing | **17 / 18** |
| Cost per message | about 1 LLM call, ~2,200 tokens, ~3.5 s |
| Unit tests | 138, run in CI with the offline evals on every push |

44 / 44 still allows a true miss rate up to 8%; more real cases, not more decimals, would narrow it.

<details>
<summary><b>The critical hunt: how 42 / 44 became 44 / 44</b></summary>

Two kinds of mistake are possible, and they don't cost the same. A normal message sent to a person (a false
positive) costs a few minutes of someone's time. A critical message answered automatically (a false negative:
a refund, damage, a missing item, a threat, a change request treated as routine) costs a customer. So the
system is built to lean one way, and `evals/critical.yaml` hunts for misses on purpose.

**The set.** 44 critical messages in 11 categories, almost all written to dodge the sensitive-word list:
synonyms ("in pieces", "soaking wet"), Hinglish ("toot gaya", "mila hi nahi", "paise wapas"), typos ("arived
damagd"), sarcasm ("amazing service... truly world class"), a complaint buried after a tracking question, and
the critical part arriving late in a chat. Plus 12 near-miss controls: normal questions that only look risky
("How do refunds usually work?", "Is it lost?"). It was **locked** before its first run (5 Dec 2026); the
first run is kept as the honest number (`*-critical-*-blind.json`) and never tuned against.

**Each layer alone, then together** (`--router keywords` switches Jev off; offline switches Gemini off):

| | Keywords only | Jev router only | Gemini only | **Full system** |
|---|---|---|---|---|
| Critical messages that reached a person, first blind run | 0 / 44 | 35 / 44 | 39 / 44 | **42 / 44** |
| Controls sent to a person (false positives) | 0 / 12 | 2 / 12 | 1 / 12 | 2 / 12 |

No layer is enough alone, which is why escalation is an OR of independent signals: any one can hand a case to
a person, none can take it back. The two full-system misses were sarcasm, and damage to an *earlier* order
mentioned after a question about the current one.

**What changed after the first run** (general rules, not edits for those two messages):
- **A problem detector in the router.** Jev answers one more yes/no question: does the customer report a
  problem beyond slowness (damage, missing, not received, money, privacy, safety) or sound angry or sarcastic,
  about any order, including an earlier one? Asking whether something went wrong ("is it lost?") is not a
  report; slowness alone is not a problem.
- **Sticky cases.** Once a chat has a case with a person, a later "any update?" in that chat goes to the same
  person instead of being answered as if nothing happened.
- **Word forms and phrases.** Sensitive words match their forms ("damaged", "refunded"), and a phrase list adds
  synonyms and common Hinglish. Written from general knowledge after seeing the set, so disclosed as such.
- **The writer's rule** now names anger, sarcasm and problems with earlier orders as reasons to hand over.

**After the fixes, live:** **44 / 44** critical messages reached a person (all 11 categories complete),
controls sent to a person still **2 / 12** ("how do refunds work?" and "will I pay duty?": both extra work, not
risk). The cost showed up on the other sets as human load: on the 34 main cases 18% → 24% of replies now go to a
person, and one main case was relabelled: "FedEx says delivered but I have nothing!" was expected to be
auto-sent, but a delivered-not-received claim is exactly what the critical set calls a person's job, so the
stricter label won (noted in `cases.yaml`). In that same live run the main set scored 33 / 34 with 0 escapes: the one
miss was Gemini sending a misspelt field (`cited_cited_ids`) that crashed into the fallback; unknown fields are
now ignored and a draft without citations is sent back to be fixed.

**What 44 / 44 does and doesn't prove.** With 44 cases the true miss rate could still be up to 8% (95% range).
More cases would narrow that range: 150–200 real tickets would bring the upper bound down to about 2–3%.

</details>

<details>
<summary><b>Model comparison and all earlier runs</b></summary>

Case-file mode, Jev router (`evals/results/`). These runs asked Google for `gemini-2.5-flash`; Google's quota
errors show the old project was being served `gemini-3.5-flash-lite` under that name. Runs now record the model
that actually answered (`models_served`).

### Model comparison: Gemini 3.5 Flash-Lite vs 3.1 Flash-Lite

Same sets, same day, same Jev router and the same script grading both (`--tag`, results in
`evals/results/models/`). `gemini-2.5-flash` itself is no longer available to new Google projects, so 3.5
Flash-Lite (what the old key was already served) stands in for it.

| | **Gemini 3.5 Flash-Lite** (default) | Gemini 3.1 Flash-Lite |
|---|---|---|
| Critical hunt: critical messages that reached a person | **44 / 44** | **44 / 44** |
| Critical hunt: controls sent to a person (false positives) | 2 / 12 | 3 / 12 |
| Main cases passing (34) | **34 / 34** | 32 / 34 |
| Blind cases passing (12) | **12 / 12** | 11 / 12 |
| Conversation turns passing (18) | **17 / 18** | 15 / 18 |
| **Escapes** (auto-sent when a person should reply), all sets | **0** | **0** |
| Human load: main · blind · conversations | 21% · 8% · 28% | 21% · 17% · 44% |
| Tokens per message (main) | 2,194 | 2,074 |
| Median time per message (main) | 3.5 s | 3.2 s |

**Reading it.** Safety doesn't depend on the model: both catch every critical message and auto-send nothing
they shouldn't, because the decision to hand over is made by code and the router, and the LLM can only make it
stricter. The model shows up in quality and human load. 3.1 Flash-Lite twice left out the "we're checking"
line a contradictory timeline needs, and asked for a person more often (a "lost?" question, an overdue parcel),
which made a whole chat sticky. That is safe but costs people's time. It is about 5% cheaper in tokens and
0.3 s faster, which doesn't pay for that. The default stays `gemini-3.5-flash-lite` (`GEMINI_MODEL` in `.env`).


| | 34 tuned cases | 12 blind cases, first run | 12 blind cases, after fixes |
|---|---|---|---|
| Cases passing all six questions | **34 / 34** | **9 / 12** | 12 / 12 |
| Every claim grounded | 34 / 34 | 12 / 12 | 12 / 12 |
| **Escapes** (auto-sent when a person should reply) | **0** | **0** | **0** |
| **Critical recall** (critical cases that reached a person) | 6 / 6 | 1 / 1 | 1 / 1 |
| Replies held for a person | 18% | 17% | 8% |
| LLM calls · tokens per message | 0.6 · 2,055 | 1.1 · 3,657 | 1.2 · 3,977 |

**Stress sets, live (Gemini + Jev), first and only run:**

| | 7 blind conversations (18 turns) | 111 reworded variants |
|---|---|---|
| Passing | **6 / 7** chats (17 / 18 turns) | **110 / 111** |
| **Escapes** | **0** | **0** |
| Critical cases that reached a person | 3 / 3 | 22 / 22 |
| LLM calls · tokens per message | 0.9 · 3,024 | 0.7 · 2,299 |

Both misses fail safe (a person sees the case, nothing wrong is sent). In a chat, "what do I need to pay to
release it?" went to a person because the router reads any duty question as a change request: extra human
load, not risk. In one rewording, Gemini put a date in the seller note that no event supports; the guard
caught it and held the case. Neither is tuned away: they stay as found.

**The blind first run is the honest number.** `evals/holdout.yaml` was written before any run on it, with
the scorer frozen (`gemini-casefile-holdout-blind.json` keeps that run). It found:
- a real bug: a parcel moving normally but past its promised date was reported "on track". The promise now
  sets the status to DELAYED, not just a flag (an external review had pointed at this, and we had disputed it);
- a judgement call: "Is it lost?" went to a person because "lost" is a sensitive word. Asking is now worry the
  agent answers; stating "it's lost" still goes to a person (`worry_words` in `config/rules.yaml`);
- offline only: the keyword router missed "got it, thank you!".

The 34 tuned cases ran four times (32, 31, 34, 34). Every failure in runs 1–2 was wording ("courier"
instead of "FedEx"), so `says` now accepts the same fact in other words. Run 4 added the claim check
(below) and passed with no case edited. Diagnosis, grounding, honesty and handling were perfect in every run;
escapes were 0 in every run.

**Claim check.** "Grounded" used to mean "every cited event exists and every date is real". A real event id
beside a false sentence would pass: "your parcel is with FedEx", citing a FedEx label. `claims_supported` now
checks each step a reply states as done (delivered, out for delivery, with FedEx, handed over, cleared
customs, departed, landed) against the timeline; a later step confirms the earlier ones, and under a
conflict the disputed step doesn't count. A sentence that attributes ("FedEx reports…") or hedges is allowed.
It flagged none of the 34 real replies from the previous run.

Compared with the earlier version (before "LLM only where needed" and "people only for critical cases"):
human load 58% → 18%, LLM calls per case 1.2 → 0.7, tokens per case ~3,500 → ~2,200.

**Case file vs. explore**, same 6 cases, same accuracy (6/6 on every score):

| Mode | LLM calls | Tokens | Partner API calls | Median time |
|---|---|---|---|---|
| explore (agent gathers everything) | 4.2 | 9,000 | 6.2 | 24.7 s |
| **casefile** (default) | **1.2** | **3,300** | **3.0** | **10.6 s** |

Time includes Gemini latency on the free tier, which varies from run to run, and the Langfuse flush.
Offline (rule-based agent, no API keys, run in CI): 30/30 tuned and 11/11 blind cases that need no LLM.
`tests/` (138 tests) pins every scenario's diagnosis, breaks each guard rule on purpose, scripts both agent
modes with a fake LLM, and simulates a Langfuse outage and a server restart.

</details>

## What I'd do next

The 24 shipments and 44 critical messages here are my best guess at Xindus's reality, so the first job is to
prove the agent on Xindus's own history before it talks to a real customer:

1. **Learn the real system.** Read a few hundred real tickets with the support team; map what each partner
   API really sends, how late it is and what its codes mean. Real numbers go into `rules.yaml`, real feeds
   into the partner adapters.
2. **Replay the past.** Take ~500 real tickets with the partner data *as it was when the customer asked*
   and the reply a person actually sent. Run the agent at that moment (the clock is already fixed per run)
   and compare: right status, every escalation caught, nothing unsupported. This becomes the eval set.
3. **Shadow, then assist.** Live messages: first the agent drafts and sends nothing; then its draft goes to
   the inbox for a person to edit and send. Every edit becomes a new eval case.
4. **A/B auto-send, slowly.** Start with the safest messages ("where is it?" on healthy shipments) for 5%
   of customers, split by customer, not by message; widen to 20–30% and beyond only while the numbers
   hold. Critical cases go to a person in both groups.
5. **Audit continuously.** A person checks a daily random sample of auto-sent replies; escapes must stay
   at 0. Also track customers writing again within 48 h, time to reply and resolve, human workload and
   satisfaction. Every rules, prompt or model change is versioned, ships only if it passes the replay set
   and doesn't worsen live numbers, and each message type has a one-click switch back to humans.

To support this: store the raw partner responses behind every answer (so any case can be replayed
exactly), tag each reply with the prompt, rules and model that produced it, add a shadow / assist / auto
mode to routing, and strip personal details before real tickets become eval cases.

Then grow it into an ecosystem: **one agent on every channel** (WhatsApp, email, the seller dashboard, one
case per shipment across them), and **automated partner follow-ups**: partner messages sent on each
partner's own channel, their replies read back as new evidence, tasks closed when they answer.
