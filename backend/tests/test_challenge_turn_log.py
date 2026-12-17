"""The turn log records what each worker pass read, decided and wrote (turn_log.py)."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from test_challenge_replay_reader import TOMAS_SHORT, decide, graph_turn

from app.challenge.store import ChatStore
from app.challenge.turn_log import FAILED, HELD, PUBLISHED, RETRY, runtime_info, turn_record
from app.challenge.workflow import process_one


def follow_up(text):
    opened = decide(TOMAS_SHORT)
    transcript = [
        {"id": 1, "role": "brand", "text": TOMAS_SHORT},
        {"id": 2, "role": "agent", "text": opened["reply"]},
        {"id": 3, "role": "brand", "text": text},
    ]
    return transcript, opened["sheet"]


def flagged_turn(text, quote):
    """A turn the judge flags, so the reader is asked once more with the judge's note."""
    transcript, sheet = follow_up(text)

    async def reader(context):
        if context.get("hint"):
            return {
                "act": "change",
                "package": {
                    "items": [{"format": "youtube_short", "quantity": 3, "quote": quote}],
                    "quote": quote,
                },
            }
        return {"act": "other"}

    async def judge(_):
        return {"coherent": False, "issue": "ignored_change", "explanation": "3 Shorts asked."}

    reader.mode, judge.mode = "always", "block"
    return graph_turn(transcript, sheet, reader=reader, judge=judge)


def test_trace_keeps_the_model_reading_and_the_judge_verdict():
    state = flagged_turn("Sorry, we need 3 shorts, not 1.", "we need 3 shorts")
    trace = state["trace"]

    assert trace["reader"]["mode"] == "always"
    assert trace["reader"]["called"]
    assert trace["reader"]["raw"] == {"act": "other"}
    assert trace["reader"]["accepted"]["act"] == "other"
    assert trace["judge"]["mode"] == "block"
    assert trace["judge"]["called"]
    assert trace["judge"]["coherent"] is False
    assert trace["judge"]["issue"] == "ignored_change"
    assert trace["judge"]["explanation"] == "3 Shorts asked."
    assert trace["judge"]["reread"]
    assert trace["judge"]["reread_accepted"]["deliverables"] == [
        {"code": "youtube_short", "quantity": 3}
    ]
    # The grammar had already read "3 shorts": the second reading agreed and replaced nothing.
    assert trace["grammar"]["status"] == "quoted"
    assert state["negotiation"]["sheet"]["quote"]["total"] == "2700.00"
    assert trace["judge"]["replaced"] is False
    assert [call["step"] for call in trace["model_calls"]] == ["read", "judge", "reread"]
    assert all(call["ok"] for call in trace["model_calls"])
    assert trace["template"]


def test_trace_shows_what_the_check_dropped_from_a_model_reading():
    # The model's quote does not carry the quantity it reports, so code drops the package: the
    # log is where that shows, since the reply alone only looks like the change was ignored.
    state = flagged_turn("Make it a trio of shorts, please.", "a trio of shorts")
    judge = state["trace"]["judge"]

    assert judge["reread"]
    assert judge["reread_accepted"]["dropped"] == ["package"]
    assert "deliverables" not in judge["reread_accepted"]
    assert judge["replaced"] is False
    assert state["negotiation"]["sheet"]["quote"]["total"] == "900.00"


def test_trace_names_a_model_read_that_failed():
    transcript, sheet = follow_up("Sorry, we need 3 shorts, not 1.")

    async def reader(_):
        raise httpx.ReadTimeout("slow")

    reader.mode = "always"
    state = graph_turn(transcript, sheet, reader=reader)
    trace = state["trace"]

    assert trace["reader"]["called"]
    assert trace["reader"]["error"] == "ReadTimeout"
    assert trace["reader"]["accepted"] is None
    assert not trace["reader"]["changed_outcome"]
    assert trace["model_calls"] == [
        {"step": "read", "ms": trace["model_calls"][0]["ms"], "ok": False, "error": "ReadTimeout"}
    ]
    # The turn still answers: code read it alone.
    assert state["negotiation"]["reply"]


def test_trace_without_a_reader_says_so():
    transcript, sheet = follow_up("Can you do 800?")
    trace = graph_turn(transcript, sheet)["trace"]
    assert trace["reader"] == {"mode": "off", "called": False}
    assert trace["judge"] == {"mode": "off", "called": False}
    assert trace["interpretation"]["source"] == "grammar"


def test_record_summarizes_the_decision_without_the_reply():
    transcript, sheet = follow_up("Can you do 800?")
    state = graph_turn(transcript, sheet)
    record = turn_record(
        {"attempts": 1, "queue_ms": 12},
        state,
        result=PUBLISHED,
        processing_ms=41.26,
        runtime=runtime_info("claude", "claude-test", prompt_hash="abc"),
    )

    assert record["result"] == PUBLISHED
    assert record["attempt"] == 1
    assert record["queue_ms"] == 12.0
    assert record["processing_ms"] == 41.3
    assert record["runtime"]["provider"] == "claude"
    assert record["runtime"]["reader_mode"] == "off"
    assert record["runtime"]["prompt_hash"] == "abc"
    decision = record["decision"]
    assert decision["status"] == "quoted"
    assert decision["total"] == state["negotiation"]["sheet"]["quote"]["total"]
    assert decision["stage"] == state["negotiation"]["sheet"]["stage"]
    assert decision["terms"]["deliverables"]
    assert "reply" not in decision
    assert record["template"]
    assert "error" not in record


class FakeStore:
    """A queue of one action that records what the workflow asked of the store."""

    def __init__(self, attempts=1, log_fails=False):
        self.action = {
            "id": "job-1",
            "conversation_id": "chat-1",
            "attempts": attempts,
            "queue_ms": 3,
            "creator_id": "tomas",
            "brand_name": "Brand",
            "transcript": [],
        }
        self.failed = []
        self.holdings = []
        self.records = []
        self.log_fails = log_fails

    async def claim(self):
        action, self.action = self.action, None
        return action

    async def fail(self, action, *, terminal=False, holding=None):
        self.failed.append(terminal)
        self.holdings.append(holding)

    async def record_turn(self, action, record):
        if self.log_fails:
            raise RuntimeError("log table unavailable")
        self.records.append(record)


def failing_graph(error):
    async def astream(*_, **__):
        raise error
        yield  # an async generator, as the compiled graph's astream

    return SimpleNamespace(checkpointer=None, astream=astream)


def test_a_terminal_failure_is_logged_with_its_cause():
    store = FakeStore()
    assert asyncio.run(process_one(store, failing_graph(ValueError("bad sheet")), {"provider": "x"}))
    assert store.failed == [True]
    [record] = store.records
    assert record["result"] == FAILED
    assert record["error"] == {
        "type": "ValueError",
        "status": None,
        "terminal": True,
        "message": "bad sheet",
    }
    assert record["runtime"] == {"provider": "x"}
    assert record["decision"] is None


def test_a_transient_failure_is_logged_as_a_retry_until_attempts_run_out():
    store = FakeStore(attempts=1)
    asyncio.run(process_one(store, failing_graph(httpx.ConnectError("down"))))
    assert store.failed == [False]
    assert store.records[0]["result"] == RETRY

    store = FakeStore(attempts=3)
    asyncio.run(process_one(store, failing_graph(httpx.ConnectError("down"))))
    assert store.records[0]["result"] == FAILED

    store = FakeStore(attempts=4)
    asyncio.run(process_one(store, failing_graph(httpx.ConnectError("down"))))
    assert store.failed == [True]
    assert store.records[0]["error"]["type"] == "AttemptsExhausted"


def test_a_log_write_that_fails_never_fails_the_turn():
    store = FakeStore(log_fails=True)
    assert asyncio.run(process_one(store, failing_graph(ValueError("bad sheet"))))
    assert store.failed == [True]


def test_worker_writes_one_row_per_pass(approval_chat):
    from test_challenge_approval import run
    from test_challenge_close import headers, open_offer, snapshot

    client, _, worker, url = approval_chat
    chat = open_offer(client, worker)
    response = client.post(
        f"/conversations/{chat}/messages",
        json={"message": "Can you do 1,000?"},
        headers=headers(),
    )
    assert response.status_code == 202
    run(worker)

    rows = asyncio.run(ChatStore(url).turn_log(chat))
    assert [row["result"] for row in rows] == [PUBLISHED, PUBLISHED]
    assert [row["attempt"] for row in rows] == [1, 1]
    opening, counter = (row["record"] for row in rows)
    assert opening["decision"]["status"] == "quoted"
    assert opening["decision"]["total"] == "1200.00"
    assert opening["decision"]["terms"]["deliverables"] == [{"code": "instagram_reel", "quantity": 1}]
    assert counter["grammar"]["status"] == "quoted"
    assert counter["template"]
    assert str(rows[1]["job_id"]) == response.json()["action_id"]
    # The log is internal: the brand's view of the conversation carries none of it.
    state = snapshot(client, chat)
    assert "trace" not in state and "turn_log" not in state
    assert "record" not in (state["deal"] or {})


def test_a_turn_held_for_the_creator_is_logged_as_held(approval_chat):
    from test_challenge_approval import create_case, run

    client, source, worker, url = approval_chat
    chat = create_case(client, f"I’m Lena from Clear Audio. {source}")
    run(worker)

    [row] = asyncio.run(ChatStore(url).turn_log(chat))
    assert row["result"] == HELD
    assert row["record"]["approval_id"]
    assert row["record"]["decision"]["status"] == "awaiting_review"
    assert row["record"]["decision"]["approval_reasons"]


@pytest.mark.parametrize(
    "error", [TypeError("bad operand"), AttributeError("no attribute"), RuntimeError("x")]
)
def test_an_unexpected_error_ends_the_turn_with_a_holding_reply_instead_of_stopping_the_worker(error):
    store = FakeStore()
    store.action["creator"] = {"profile": {"first_name": "Tomás"}}
    store.action["transcript"] = [{"role": "brand", "id": 1, "text": "Hola, somos una marca de sillas."}]
    assert asyncio.run(process_one(store, failing_graph(error))) is True
    assert store.failed == [True]
    assert store.holdings[0].startswith("Gracias por el mensaje.")
    assert store.records[0]["result"] == FAILED
    assert store.records[0]["error"]["type"] == type(error).__name__
    assert store.records[0]["error"]["unexpected"] is True


def test_a_store_that_cannot_record_the_failure_does_not_stop_the_worker():
    store = FakeStore()

    async def broken(action, *, terminal=False, holding=None):
        raise OSError("database unavailable")

    store.fail = broken
    assert asyncio.run(process_one(store, failing_graph(TypeError("bad operand")))) is True


def test_a_turn_that_fails_for_good_leaves_one_holding_reply_and_can_be_retried(approval_chat):
    from test_challenge_close import headers, open_offer, snapshot

    client, _, worker, url = approval_chat
    chat = open_offer(client, worker)
    sent = client.post(
        f"/conversations/{chat}/messages", json={"message": "Can you do 1,000?"}, headers=headers()
    )
    assert sent.status_code == 202
    store = ChatStore(url)
    holding = "Thanks for your message. I need a little more time to answer this one properly."

    for attempt in range(2):
        action = asyncio.run(store.claim())
        assert str(action["id"]) == sent.json()["action_id"]
        asyncio.run(store.fail(action, terminal=True, holding=holding))
        state = snapshot(client, chat)
        held = [m for m in state["messages"] if m["kind"] == "holding"]
        assert [m["text"] for m in held] == [holding]
        assert state["failed_action_id"] == sent.json()["action_id"]
        if attempt == 0:
            retried = client.post(
                f"/conversations/{chat}/actions/{state['failed_action_id']}/retry", headers=headers()
            )
            assert retried.status_code == 202


def test_unknown_routes_and_wrong_methods_get_the_error_envelope(approval_chat):
    client = approval_chat[0]
    for response, status, code in (
        (client.get("/no-such-route"), 404, "not_found"),
        (client.delete("/health"), 405, "method_not_allowed"),
    ):
        assert response.status_code == status
        assert response.json()["error"]["code"] == code
        assert response.json()["error"]["request_id"]
