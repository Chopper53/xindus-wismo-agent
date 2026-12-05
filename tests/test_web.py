"""The ops desk: a case survives a restart, and a case cut off mid-way is flagged for a person."""

import time

from wismo.desk import Desk
from wismo.pipeline import Pipeline
from wismo.store import Store


def wait_for(desk, case_id, timeout=10):
    end = time.time() + timeout
    while desk.cases[case_id].state == "processing" and time.time() < end:
        time.sleep(0.05)
    with desk.lock:  # the state flips inside the lock that also saves to SQLite: wait for that save
        return desk.cases[case_id]


def test_cases_and_chats_survive_a_restart(tmp_path):
    db = tmp_path / "wismo.db"
    pipeline = Pipeline(offline=True)
    desk = Desk(pipeline, Store(db))
    case = wait_for(desk, desk.receive("s1", "where is XD-10006").id)
    assert case.state == "auto_sent"

    restarted = Desk(pipeline, Store(db))
    assert restarted.cases[case.id].state == "auto_sent"
    assert [m.sender for m in restarted.chats["s1"]] == ["customer", "xindus"]
    assert restarted.last_shipment["s1"] == "XD-10006"  # follow-ups still work after a restart


def test_case_interrupted_by_a_restart_goes_to_a_person(tmp_path):
    store = Store(tmp_path / "wismo.db")
    store.save_case({"id": "abc", "session": "s1", "message": "hi", "state": "processing",
                     "created": "2026-12-04T10:00:00+00:00", "result": None, "partner_state": "none",
                     "resolved_by": "", "source": "chat"})
    assert Desk(Pipeline(offline=True), store).cases["abc"].state == "failed"


def test_inbox_explains_a_case_in_plain_words():
    from dataclasses import asdict

    from wismo.inbox import inbox_item

    desk = Desk(Pipeline(offline=True))
    case = wait_for(desk, desk.receive("s2", "where is XD-10011? I want a refund").id)
    item = inbox_item(case, [asdict(m) for m in desk.chats["s2"]])
    assert item["needs_you"] and item["headline"] == "Running late"
    assert item["why_you"][0] == "The customer mentioned “refund”"           # customer reasons first
    assert not any(w.startswith(("flag ", "hard check", "soft check")) for w in item["why_you"])  # no codes
    assert item["reply_draft"] and item["partner"]["name"] == "FedEx"


def test_chat_history_reaches_the_pipeline():
    histories = []
    pipeline = Pipeline(offline=True)
    real_handle = pipeline.handle

    def recording_handle(*args, **kwargs):
        histories.append([m["text"] for m in kwargs["history"]])
        return real_handle(*args, **kwargs)

    pipeline.handle = recording_handle
    desk = Desk(pipeline)
    wait_for(desk, desk.receive("s3", "where is XD-10006").id)
    wait_for(desk, desk.receive("s3", "and now?").id)
    first_reply = desk.chats["s3"][1].text
    assert histories == [[], ["where is XD-10006", first_reply]]  # earlier turns only, never the message itself


def test_quick_messages_are_read_together_and_answered_once():
    desk = Desk(Pipeline(offline=True), debounce=0.3)
    first = desk.receive("s4", "hi")
    second = desk.receive("s4", "where is XD-10006")
    assert first.id == second.id  # the second message joined the waiting turn
    case = wait_for(desk, first.id)
    while "s4" in desk.workers:
        time.sleep(0.05)
    assert case.parts == 2 and case.message == "hi\nwhere is XD-10006"
    assert case.result["shipment_id"] == "XD-10006"  # not a "send me your number" reply to "hi"
    assert [m.sender for m in desk.chats["s4"]] == ["customer", "customer", "xindus"]


def test_several_shipments_in_one_turn_get_one_case_each_in_order():
    desk = Desk(Pipeline(offline=True), debounce=0.05)
    desk.receive("s5", "where are XD-10006 and XD-10011?")
    while "s5" in desk.workers:
        time.sleep(0.05)
    cases = [c for c in desk.cases.values() if c.session == "s5"]
    assert [c.focus for c in cases] == ["XD-10006", "XD-10011"]
    assert [c.result["shipment_id"] for c in cases] == ["XD-10006", "XD-10011"]
    assert [m.sender for m in desk.chats["s5"]] == ["customer", "xindus", "xindus"]  # one reply per shipment


def test_turns_in_one_chat_are_answered_in_order():
    desk = Desk(Pipeline(offline=True), debounce=0.05)
    desk.receive("s6", "where is XD-10006")
    time.sleep(0.1)  # a separate turn: the first one is already being handled
    desk.receive("s6", "and XD-10001?")
    while "s6" in desk.workers:
        time.sleep(0.05)
    senders = [m.sender for m in desk.chats["s6"]]
    assert senders.count("xindus") == 2 and len(senders) == 4


def test_a_customer_asking_a_third_time_reaches_a_person_and_tasks_can_be_closed():
    desk = Desk(Pipeline(offline=True), debounce=0.01)
    states = []
    for _ in range(3):
        case = wait_for(desk, desk.receive("s9", "any news on XD-10015?").id)
        states.append(case.state)
        time.sleep(0.05)  # separate turns, not one batched turn
    assert states == ["auto_sent", "auto_sent", "escalated"]
    first, *repeats = sorted(desk.cases.values(), key=lambda c: c.first_message)
    assert first.task_state == "open" and first.partner_state == "queued"  # customs hold: a person acts
    # asking again opens no second task and chases the broker no second time
    assert all(c.task_state == "linked" and c.partner_state == "linked" for c in repeats)
    assert desk.task_done(first.id).task_state == "done"
    time.sleep(0.05)
    fresh = wait_for(desk, desk.receive("s10", "status of XD-10015 please").id)
    assert fresh.task_state == "open"  # once the first task is closed, a new problem gets a new task
