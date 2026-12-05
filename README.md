# Where's my shipment? — Xindus tracking agent

**In one minute.** A customer asks where their parcel is. Plain code asks four partners, rebuilds one
timeline and decides what is true (status, bottleneck, what we don't know). An LLM only *words* the answer,
for the customer, the seller and the partner. A script then checks every sentence against the timeline
before it is sent. Only critical cases go to a person. Run it with one key:

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
echo "GEMINI_API_KEY=..." > .env && python -m wismo.web      # or with no key at all: python -m wismo.web --offline
```

Everything else (the Jev router, Langfuse tracing) is optional and switches itself off without a key.

A chat agent that answers "where is my shipment?" for a cross-border parcel (India → New York → FedEx
last mile). A **router** first decides what the message is: small talk and nonsense get a fixed reply,
abuse and change requests go to a person, and shipment questions go on. Code then gathers data from four simulated partners and works out what is really going on. The
agent reads that **case file**, decides who needs a message and whether a person must take over, and
writes replies for the customer, the Indian seller and the partner holding the parcel. A guard then
**checks its answer** against the same facts, and routing decides whether it goes out automatically.

Two principles shape it: **the LLM only where code can't do the job** (wrong or missing numbers and plain
"where is it?" questions are answered by templates), and **people only for critical cases** (the customer
reply goes out on its own unless the case is critical; a parcel that needs chasing becomes an ops task
that never holds the reply back).

```
customer message + earlier chat turns
      │
      ▼
┌──────────────────┐  TypeSafe Jev: three typed questions (intent, about a parcel?, asks more than
│                  │  where/when?) → Pydantic-validated
│ 0. Router        │  small talk / off-topic / gibberish ──▶ fixed reply (no API, no LLM), done
│    ~0.5 s, $0.00002│  abuse / change request ──▶ continue, then a person takes over
└────────┬─────────┘  unsure or Jev down ──▶ continue (the careful path)
         ▼
┌──────────────────┐  each partner API called once   ┌───────────────────────────────────────┐
│ 1. Case file     │ ──────────────────────────────▶ │ Xindus · airline · US customs broker · │
│    plain code    │ ◀────────────────────────────── │ FedEx (own number, codes, time zone)   │
│                  │  rules: status, bottleneck, facts F1.., unknowns U1..                    │
└────────┬─────────┘                                  └───────────────────────────────────────┘
         ▼
┌──────────────────┐  template (no LLM) when: no such number · incomplete number · no number ·
│ 2. Writer        │  plain status with no risk flag and nothing else asked (Jev)
│  template or LLM │  otherwise the LLM agent reads the case file, decides, writes 3 drafts citing
│                  │  F/U ids (usually 1 call). Code already tidies "xd 10006" and "7712 1134 5677".
└────────┬─────────┘
         │ submit_verdict ──▶ guard review ──▶ sent back once with exact problems, if any
         ▼
┌──────────────────┐  13 checks, four plain questions:
│ 3. Guard         │  grounded? (status, citations, dates, every claimed step confirmed) · honest about
│                  │  unknowns? · no promises? · complete and clear? (drafts, plain words, length)
└────────┬─────────┘
         ▼
┌──────────────────┐  reply: AUTO_SEND unless critical → ESCALATE (a person writes it)
│ 4. Routing       │  parcel: task none · auto (routine partner chase, sent) · person (someone acts)
└──────────────────┘  policy in config/rules.yaml; the agent can ask for a person, never loosen it
```

## Run it

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python -m wismo.web                                    # chat :8765/ · ops inbox :8765/ops · technical :8765/ops/tech
python -m wismo --offline replay                       # all 24 mock shipments, one line each
python -m wismo --offline ask "where is 771211345677?" # one enquiry with evidence, checks, tool calls
python -m wismo --offline chat                         # interactive
python -m evals.run_evals --offline                    # eval suite, rule-based agent
python -m evals.run_evals --pace 3                     # eval suite, LLM agent (with cost and latency)
pytest -q                                              # unit tests
docker build -t xindus-wismo . && docker run -p 8765:8765 --env-file .env xindus-wismo
```

To use an LLM, copy `.env.example` to `.env` and set `GEMINI_API_KEY` (or `ANTHROPIC_API_KEY`), then drop
`--offline`. Set `OPENROUTER_API_KEY` to route with Jev; without it a small keyword router stands in. The provider is picked from whichever key is set, or forced with `WISMO_PROVIDER`.
`WISMO_AGENT_MODE=explore` switches to the older agent that gathers everything with tools (for comparison).
To trace runs in Langfuse, also set `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`. Both are optional:
without a key the rule-based agent runs; without Langfuse keys tracing is a no-op.

`python scripts/generate_mock_data.py` regenerates `data/shipments.json`.

## Layout

Suggested reading order for a reviewer: this README → `config/rules.yaml` → `wismo/pipeline.py` (the five
steps, one method each) → `wismo/diagnosis.py` → `wismo/guard/` → `wismo/router.py` → `wismo/agent/`.
Dependencies point one way: `domain` ← `partners` ← `diagnosis` ← `agent` ← `pipeline` ← `desk` ← `web`.

| Path | What it does |
|---|---|
| `config/rules.yaml` | Every business rule: expected hours between steps, stale-feed limits, who to chase, routing policy |
| `data/shipments.json` | 20 mock shipments (generated) |
| `wismo/router.py` | The front door: Jev decides the intent (typed, Pydantic-validated), plain code picks the path; fixed replies |
| `wismo/domain.py` | The shared types: milestones, statuses, evidence, verdict, decision, parcel task |
| `wismo/partners.py` | Simulated partner APIs + adapters (codes, time zones); tidies messy numbers; keeps unknown codes |
| `wismo/diagnosis.py` | **Plain code, no LLM.** One timeline, actual vs expected, bottleneck, stale data, citable facts/unknowns |
| `wismo/agent/prompts.py` | System prompt per mode, versioned (`PROMPT_VERSION` is sent to Langfuse) |
| `wismo/agent/tools.py` | The agent's read-only tools and their strict JSON schemas, per mode |
| `wismo/agent/gemini_agent.py` | Gemini tool-use loop (ends when the guard accepts `submit_verdict`), retries on overload |
| `wismo/agent/llm_agent.py` | Same loop on Claude |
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
| `evals/` | 34 cases (traps, fault injection, chat history), scoring, confusion matrix, flip report, saved results |
| `tests/` | Pins every scenario's diagnosis; breaks each guard rule on purpose; both agent modes; outages; restarts |
| `Dockerfile`, `.github/workflows/ci.yml` | One-command demo image; ruff + mypy + tests + offline evals (with flip report) on every push |
| `pyproject.toml`, `requirements-dev.txt` | Lint and type-check settings; the tools CI installs |

## Auditing a case

Every customer message becomes one case, and the technical portal (`/ops/tech`) shows its **full flow**:

1. **Message received**: which reference was used (from the message, or from earlier in the chat)
2. **Router**: the exact request sent to Jev, its raw answer, the validated decision (intent, confidence, probabilities, cost) and the path code picked from it
3. **Code builds the case file**: each partner API request (endpoint, reference, time zone) and its raw response
4. **Agent**: every LLM call with exactly what was sent and received and its tokens and latency; under each, the tools it asked for; every `submit_verdict` and whether the guard accepted it or sent it back
5. **Final checks**: the 12 checks
6. **Routing**: auto-send / review / escalate, and why
7. **Reply**: what the customer actually got

A fixed reply (small talk, off-topic, gibberish) skips steps 3–5: no partner API, no LLM.

**Open trace in Langfuse** links to the same run as one trace (`handle-enquiry`), the single place to
audit every Gemini call: the full input (system prompt + whole conversation) and output of each
`gemini-call-N` generation, with token usage, plus tool, guardrail and routing observations and scores
(`route`, `checks_passed`, `auto_sent`, `revised_by_guard`, `decision`, `llm_calls`). Traces are tagged with the
session, case id and agent mode; each generation carries the prompt version. The queue's header shows the
auto-send rate, LLM calls, tokens and time per case. **Scenarios** lists the 20 mock shipments with each partner's raw feed and a Run button;
**Partner APIs** shows each endpoint, its key, its time zone, and how its codes map to our milestones.

## Why an agent, and why mostly one LLM call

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

## The three screens

- **Customer chat (`/`)**: what the buyer sees. Safe replies arrive automatically. Anything held gets a fixed
  holding message, and the real answer arrives once ops approves it.
- **Ops inbox (`/ops`)**: for a support person with no technical background. *Waiting for you* first; for each
  case, in plain words: what is happening (with the parcel's progress), why it needs a person, the
  conversation, the suggested reply to edit and send, and the partner message to approve. No codes, tokens
  or model names; one link opens the same case in the technical portal.
- **Technical portal (`/ops/tech`)**: everything behind a case: the router's answer, each partner API call,
  each LLM call sent and received, the 12 checks, routing reasons and the Langfuse trace, plus Scenarios,
  Partner APIs and Evals.

## Design choices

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

**8. Fallback, not failure.** If the LLM errors, refuses or runs out of turns, the rule-based agent answers,
and the result is flagged `AGENT_FALLBACK` so a human looks at it. If Langfuse is down, tracing is skipped
and the enquiry is still answered. If the server restarts, a case cut off mid-way goes to a person.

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

**Why not an LLM judge?** The brief asks for "a script that scores the agent". Every question above is
checkable against the case file, so a judge would add cost, run-to-run noise and a second model to trust.
An LLM judge would only earn its place for tone and empathy, and then as a separate report that never gates
a release. `tests/test_evals.py` proves the grader itself fails bad replies (an invented date, a promise,
a missing key fact, wrong handling).

`--set holdout` runs the 12 blind cases instead. `--offline` runs the cases the rule agent can answer (no API keys, used in CI); `needs_llm` cases
need the router or the LLM. Each run is saved, and the next run prints a flip report (cases fixed / broken).

## Results

Gemini 2.5 Flash, case-file mode, Jev router (`evals/results/`).

| | 34 tuned cases | 12 blind cases, first run | 12 blind cases, after fixes |
|---|---|---|---|
| Cases passing all six questions | **34 / 34** | **9 / 12** | 12 / 12 |
| Every claim grounded | 34 / 34 | 12 / 12 | 12 / 12 |
| **Escapes** (auto-sent when a person should reply) | **0** | **0** | **0** |
| **Critical recall** (critical cases that reached a person) | 6 / 6 | 1 / 1 | 1 / 1 |
| Replies held for a person | 18% | 17% | 8% |
| LLM calls · tokens per message | 0.6 · 2,055 | 1.1 · 3,657 | 1.2 · 3,977 |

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
`tests/` (117 tests) pins every scenario's diagnosis, breaks each guard rule on purpose, scripts both agent
modes with a fake LLM, and simulates a Langfuse outage and a server restart.

## Scorecard (self-review)

| Area | Score | Why |
|---|---|---|
| Diagnosis (plain code, F/U evidence) | 9 | Deterministic, time-zone aware, every scenario pinned by a test; unknown partner codes are kept and flagged |
| LLM use | 8.5 | The LLM only where code can't answer (0.7 calls per case). Without Jev, every message takes the careful LLM path |
| Guard and routing | 9 | 12 checks against independent ground truth; reply and parcel decided separately; the agent can only make routing stricter |
| Evals | 8 | 34 cases, 12 traps, fault injection; six questions graded by a script; critical recall, human load, flip report; 3 live runs. Still hand-written, no hold-out set |
| Observability | 9 | One Langfuse trace per case with every call's input and output, prompt version and scores; full flow in the ops console |
| Robustness | 9 | Typed router; template fallback; partner timeouts, unknown codes, Langfuse outages and restarts handled; partner APIs are simulated |
| Ops experience | 9 | Plain-language inbox with reply and parcel-task cards; a full technical portal; one click between them |
| Code organisation | 8.5 | Five-step pipeline, one method each; desk / JSON / HTTP split; typed tasks and states; ruff + mypy clean in CI. `ops.html` is still one large file |

## What next

- **Real integrations.** Swap `PartnerNetwork` for the real Xindus, airline (Cargo-IMP/IATA), broker and
  FedEx Track APIs. The adapters and everything downstream stay the same.
- **Learn the rules from data.** Replace hand-set `typical_hours` / `max_hours` with percentiles per lane,
  airline and season from historical shipments.
- **Proactive alerts.** Run the diagnosis on every live shipment hourly and message the seller *before* the
  customer asks.
- **Close the loop with partners.** Send the approved partner drafts, parse the replies, and attach them as
  new evidence.
- **Auth on `/ops`** and a job queue in front of the agent before real traffic.
- **Grow the eval set from production.** Every human edit to a reviewed draft becomes a new eval case;
  track the auto-send rate and escape rate per release in Langfuse.
- **Multilingual replies** (Hindi for sellers), and a WhatsApp Business API front end.
