"""The support desk: chats, cases and their states. No HTTP here (that is web.py).

A chat turn becomes a case: the pipeline runs in the background, then the reply is sent (auto) or held for
a person, and the parcel may get a task. Each chat has one worker, so its turns are handled in order and
replies never cross. Messages sent in quick succession join the same waiting turn; a turn that names
several shipments becomes one case per shipment.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from .domain import TaskKind
from .partners import extract_references
from .pipeline import Pipeline
from .router import HISTORY_TURNS
from .serialize import result_to_json
from .store import Store


class CaseState(StrEnum):
    """The customer reply."""
    PROCESSING = "processing"
    AUTO_SENT = "auto_sent"
    AWAITING_REVIEW = "awaiting_review"  # a person glances first (degraded system)
    ESCALATED = "escalated"              # critical: a person writes it
    HUMAN_SENT = "human_sent"
    FAILED = "failed"                    # the pipeline crashed or the server restarted mid-way


NEEDS_PERSON = {CaseState.AWAITING_REVIEW, CaseState.ESCALATED, CaseState.FAILED}


class PartnerState(StrEnum):
    NONE = "none"
    QUEUED = "queued"      # a person approves it
    SENT = "sent"          # routine: sent automatically
    APPROVED = "approved"  # a person approved it, sent
    LINKED = "linked"      # not sent: an earlier case already chased this partner about this shipment


class TaskState(StrEnum):
    """The parcel task."""
    NONE = "none"
    OPEN = "open"  # a person must act
    AUTO = "auto"  # routine chase, sent
    DONE = "done"
    LINKED = "linked"  # the same parcel task is already open in an earlier case


HOLDING_REPLY = ("Thanks for your message. We're checking this with our team and partners, "
                 "and someone will reply here shortly.")
CASE_STATE = {"AUTO_SEND": CaseState.AUTO_SENT, "HUMAN_REVIEW": CaseState.AWAITING_REVIEW,
              "ESCALATE": CaseState.ESCALATED}
PARTNER_STATE = {"NONE": PartnerState.NONE, "SEND": PartnerState.SENT, "QUEUE_FOR_APPROVAL": PartnerState.QUEUED}
# Customers often send a thought in several messages ("hi" / "where is XD-10006" / "it's late"). Messages that
# arrive within this many seconds of each other are read together as one turn.
DEBOUNCE_SECONDS = float(os.getenv("WISMO_DEBOUNCE", "1.5"))



def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class Message:
    sender: str  # "customer" or "xindus"
    text: str
    at: str = field(default_factory=now)


@dataclass
class Case:
    id: str
    session: str
    message: str
    state: CaseState = CaseState.PROCESSING
    created: str = field(default_factory=now)
    result: dict | None = None
    partner_state: PartnerState = PartnerState.NONE
    task_state: TaskState = TaskState.NONE
    resolved_by: str = ""
    source: str = "chat"  # chat | scenario
    first_message: int = 0  # index in the chat where this turn's messages start (earlier ones are history)
    parts: int = 1  # customer messages read together in this turn
    focus: str = ""  # when the turn names several shipments: the one this case covers

    def __post_init__(self):  # restored from SQLite as plain strings
        self.state, self.partner_state = CaseState(self.state), PartnerState(self.partner_state)
        self.task_state = TaskState(self.task_state)

    def summary(self) -> dict:
        r = self.result or {}
        agent: dict = next((st for st in r.get("flow", []) if st["key"] == "agent"), {})
        router: dict = next((st for st in r.get("flow", []) if st["key"] == "router"), {})
        return {"id": self.id, "session": self.session, "message": self.message, "state": self.state,
                "created": self.created, "shipment_id": r.get("shipment_id"), "status": r.get("status"),
                "action": (r.get("decision") or {}).get("action"), "agent": r.get("agent"),
                "source": self.source, "trace_url": r.get("trace_url"),
                "ms": sum(st.get("ms", 0) for st in r.get("flow", [])),
                "llm_calls": agent.get("llm_calls"), "tokens": sum((agent.get("tokens") or {}).values()) or 0,
                "mode": agent.get("mode"), "intent": router.get("intent"), "path": router.get("path"),
                "parts": self.parts, "focus": self.focus}


class Desk:
    """In-memory conversations and cases, saved to SQLite. One lock: tiny, and safe with the threaded server."""

    def __init__(self, pipeline: Pipeline, store: Store | None = None, debounce: float = DEBOUNCE_SECONDS):
        self.pipeline, self.store, self.debounce = pipeline, store, debounce
        self.lock = threading.Lock()
        self.waiting: dict[str, Case] = {}  # session -> turn still collecting messages
        self.last_input: dict[str, float] = {}  # session -> when its last message arrived
        self.workers: set[str] = set()  # sessions with a worker running
        self.chats: dict[str, list[Message]] = {}
        self.typing: set[str] = set()
        self.cases: dict[str, Case] = {}
        self.last_shipment: dict[str, str] = {}  # session -> shipment discussed, for follow-ups
        if store:
            self._restore(*store.load())

    def _restore(self, chats: dict[str, list[dict]], cases: list[dict]) -> None:
        self.chats = {session: [Message(**m) for m in messages] for session, messages in chats.items()}
        for data in cases:
            case = Case(**data)
            if case.state is CaseState.PROCESSING:  # the server stopped mid-way: a person must pick it up
                case.state = CaseState.FAILED
            self.cases[case.id] = case
            if case.result and case.result.get("shipment_id"):
                self.last_shipment[case.session] = case.result["shipment_id"]

    def _save(self, case: Case, message: Message | None = None) -> None:
        if self.store:
            self.store.save_case(asdict(case))
            if message:
                self.store.add_message(case.session, asdict(message))

    def receive(self, session: str, text: str, source: str = "chat") -> Case:
        message = Message("customer", text)
        with self.lock:
            chat = self.chats.setdefault(session, [])
            chat.append(message)
            case = self.waiting.get(session)
            if case:  # the turn has not started yet: this message joins it
                case.message, case.parts = f"{case.message}\n{text}", case.parts + 1
            else:
                case = Case(id=uuid.uuid4().hex[:8], session=session, message=text, source=source,
                            first_message=len(chat) - 1)
                self.waiting[session] = self.cases[case.id] = case
            self.last_input[session] = time.monotonic()
            self.typing.add(session)
            self._save(case, message)
            start = session not in self.workers
            self.workers.add(session)
        if start:
            threading.Thread(target=self._worker, args=(session,), daemon=True).start()
        return case

    def _worker(self, session: str) -> None:
        """Handles one chat's turns in order, each once its messages have stopped arriving."""
        while True:
            with self.lock:
                wait = self.debounce - (time.monotonic() - self.last_input.get(session, 0))
                case = None if wait > 0 else self.waiting.pop(session, None)
                if wait <= 0 and case is None:  # nothing left: stop, and the customer stops seeing "typing"
                    self.workers.discard(session)
                    self.typing.discard(session)
                    return
            if case is None:
                time.sleep(wait)
                continue
            self._process(case)

    def _process(self, case: Case) -> None:
        """One turn. Several shipments named -> one case each, answered in the order written."""
        with self.lock:
            history = [asdict(m) for m in self.chats.get(case.session, [])][:case.first_message][-HISTORY_TURNS:]
            refs = extract_references(case.message)
            turn = [case]
            for ref in refs[1:]:
                sibling = Case(id=uuid.uuid4().hex[:8], session=case.session, message=case.message,
                               source=case.source, first_message=case.first_message, parts=case.parts, focus=ref)
                self.cases[sibling.id] = sibling
                turn.append(sibling)
            if len(refs) > 1:
                case.focus = refs[0]
            for c in turn:
                self._save(c)
        for c in turn:
            self._run(c, history)

    def _run(self, case: Case, history: list[dict]) -> None:
        """The background process for one case: router -> agent -> guard -> routing, then reply or hold."""
        try:
            with self.lock:
                contacts = Counter(sid for c in self.cases.values()
                                   if c.session == case.session and c.first_message < case.first_message
                                   and (sid := (c.result or {}).get("shipment_id")))
                # Sticky: a case in this chat still waiting for a person keeps the chat with that person.
                held = next((c for c in self.cases.values() if c.session == case.session and c is not case
                             and c.first_message < case.first_message and c.state in NEEDS_PERSON), None)
                open_case = f"case {held.id} ({held.message[:60]})" if held else ""
            result = self.pipeline.handle(case.message, session_id=case.session, tags=["web", case.source],
                                          history=history, focus=case.focus or None, contacts=contacts,
                                          earlier_reference=self.last_shipment.get(case.session),
                                          metadata={"case_id": case.id}, open_case=open_case)
            if result.truth.shipment_id:
                self.last_shipment[case.session] = result.truth.shipment_id
            data = result_to_json(result, self.pipeline)
            action = data["decision"]["action"]
            holding = f"About {case.focus}: {HOLDING_REPLY[0].lower()}{HOLDING_REPLY[1:]}" if case.focus else HOLDING_REPLY
            reply = data["drafts"].get("consumer", {}).get("text") if action == "AUTO_SEND" else holding
            data["flow"].append({"key": "reply", "title": "Reply to customer", "actor": "system", "ms": 0,
                                 "sent": action == "AUTO_SEND", "text": reply,
                                 "held_for": None if action == "AUTO_SEND" else action})
            state, partner = CASE_STATE[action], PARTNER_STATE[result.decision.partner_draft.value]
            task = result.decision.task
            task_state = TaskState.NONE if not task else TaskState.OPEN if task.kind is TaskKind.PERSON else TaskState.AUTO
        except Exception as exc:  # never leave the customer without an answer
            data, reply, state = {"error": repr(exc)}, HOLDING_REPLY, CaseState.FAILED
            partner, task_state = PartnerState.NONE, TaskState.NONE
        with self.lock:
            if task_state is not TaskState.NONE and (earlier := self._open_task(case, data.get("shipment_id"))):
                # One open chase per shipment: a customer asking again (in any chat) must not chase FedEx twice.
                partner, task_state = PartnerState.LINKED, TaskState.LINKED
                data["decision"]["notes"].append(f"parcel task already open in case {earlier.id}: not chased again")
            case.result, case.state, case.partner_state, case.task_state = data, state, partner, task_state
            message = Message("xindus", reply or HOLDING_REPLY)
            self.chats[case.session].append(message)
            self._save(case, message)

    def _open_task(self, case: Case, shipment_id: str | None) -> Case | None:
        """An earlier case whose parcel task for this shipment is still open (call with the lock held)."""
        return next((c for c in self.cases.values() if shipment_id and c is not case
                     and (c.result or {}).get("shipment_id") == shipment_id
                     and c.task_state in (TaskState.OPEN, TaskState.AUTO)), None)

    def approve(self, case_id: str, text: str) -> Case:
        with self.lock:
            case = self.cases[case_id]
            if case.state in NEEDS_PERSON and text.strip():
                message = Message("xindus", text.strip())
                self.chats.setdefault(case.session, []).append(message)
                case.state, case.resolved_by = CaseState.HUMAN_SENT, "ops"
                self._save(case, message)
            return case

    def task_done(self, case_id: str) -> Case:
        with self.lock:
            case = self.cases[case_id]
            if case.task_state in (TaskState.OPEN, TaskState.AUTO):
                case.task_state = TaskState.DONE
                self._save(case)
            return case

    def approve_partner(self, case_id: str) -> Case:
        with self.lock:
            case = self.cases[case_id]
            if case.partner_state is PartnerState.QUEUED:
                case.partner_state = PartnerState.APPROVED
                self._save(case)
            return case
