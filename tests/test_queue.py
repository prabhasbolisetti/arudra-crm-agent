import hashlib
import hmac
import asyncio
import json
from datetime import datetime, timedelta, timezone

import fakeredis
import redis.asyncio as redis_asyncio
import httpx
import pytest
import pytest_asyncio
from arq import func
from arq.connections import ArqRedis
from arq.worker import Worker

from app.api import whatsapp_webhook as webhook
from app.config import settings
from app.main import app
from app.memory import history_repository
from app.queue import jobs
from app.queue.redis import QUEUE_NAME


PHONE = "919999999999"

pytestmark = pytest.mark.asyncio


class FakeDatabase:
    """In-memory replacement for the Supabase message functions."""

    def __init__(self):
        self.messages = []
        self.leads = []
        self.profile_names = []
        self.read_on_arrival = []
        self.typing_on_arrival = []
        self.lookups = 0
        self.customer_names = []
        self.clock = datetime.now(timezone.utc)
        self.fail_outbound_save = False
        self.fail_inbound_save = False
        self.offers = {"offers_opt_in": None, "offers_asked_at": None}
        self.offers_asked = 0
        self.offers_answers = []

    def _now(self):
        self.clock += timedelta(milliseconds=1)
        return self.clock.isoformat()

    async def save_message(self, **kwargs):
        if kwargs["direction"] == "inbound" and self.fail_inbound_save:
            raise RuntimeError("database down")
        if kwargs["direction"] == "outbound" and self.fail_outbound_save:
            raise RuntimeError("database down")

        provider_id = kwargs.get("provider_message_id")

        for row in self.messages:
            if provider_id and row["provider_message_id"] == provider_id:
                return {**row, "_inserted": False}

        row = {**kwargs, "created_at": self._now()}
        self.messages.append(row)
        return {**row, "_inserted": True}

    async def get_inbound_messages(self, conversation_id, after, limit=10):
        rows = [
            row for row in self.messages
            if row["conversation_id"] == conversation_id
            and row["direction"] == "inbound"
            and datetime.fromisoformat(row["created_at"]) > after
        ]
        # Like the real query: button_id comes from metadata.
        return [
            {**row, "button_id": (row.get("metadata") or {}).get("button_id")}
            for row in rows[-limit:]
        ]

    async def get_latest_outbound_message(self, conversation_id):
        rows = [
            row for row in self.messages
            if row["conversation_id"] == conversation_id
            and row["direction"] == "outbound"
        ]
        return rows[-1] if rows else None

    def outbound(self):
        return [r for r in self.messages if r["direction"] == "outbound"]


@pytest_asyncio.fixture
async def redis():
    server = fakeredis.FakeServer()
    connections = redis_asyncio.ConnectionPool(
        connection_class=fakeredis.FakeAsyncRedisConnection,
        server=server,
    )
    pool = ArqRedis(connections, default_queue_name=QUEUE_NAME)
    yield pool
    await pool.aclose()


@pytest.fixture
def db(monkeypatch):
    database = FakeDatabase()

    async def returns(value, *args, **kwargs):
        return value

    async def customer(phone, profile_name=None):
        database.lookups += 1
        database.profile_names.append(profile_name)
        return {"id": "customer-1"}

    async def conversation(customer_id):
        return {"id": "conversation-1"}

    async def nothing(*args, **kwargs):
        return None

    async def save_lead(**kwargs):
        database.leads.append(kwargs)
        return {"id": "lead-1"}

    monkeypatch.setattr(webhook, "get_or_create_customer", customer)
    monkeypatch.setattr(webhook, "get_or_create_conversation", conversation)
    monkeypatch.setattr(webhook, "save_message", database.save_message)
    monkeypatch.setattr(webhook, "update_conversation_timestamp", nothing)

    async def read_on_arrival(message_id):
        database.read_on_arrival.append(message_id)

    monkeypatch.setattr(webhook, "send_read_receipt", read_on_arrival)

    async def typing_on_arrival(message_id):
        database.typing_on_arrival.append(message_id)

    monkeypatch.setattr(webhook, "send_typing_indicator", typing_on_arrival)

    monkeypatch.setattr(jobs, "save_message", database.save_message)
    monkeypatch.setattr(jobs, "get_inbound_messages", database.get_inbound_messages)
    monkeypatch.setattr(
        jobs, "get_latest_outbound_message", database.get_latest_outbound_message
    )
    monkeypatch.setattr(jobs, "get_conversation_state", nothing)
    monkeypatch.setattr(jobs, "update_conversation_timestamp", nothing)
    monkeypatch.setattr(jobs, "send_typing_indicator", nothing)
    monkeypatch.setattr(jobs, "save_lead_from_agent", save_lead)

    async def save_name(customer_id, name):
        database.customer_names.append((customer_id, name))

    monkeypatch.setattr(jobs, "update_customer_name", save_name)

    async def get_offers(customer_id):
        return database.offers

    async def mark_asked(customer_id):
        database.offers_asked += 1
        database.offers["offers_asked_at"] = database._now()

    async def set_opt_in(customer_id, opted_in):
        database.offers_answers.append(opted_in)
        database.offers["offers_opt_in"] = opted_in

    monkeypatch.setattr(jobs, "get_customer_offers", get_offers)
    monkeypatch.setattr(jobs, "mark_offers_asked", mark_asked)
    monkeypatch.setattr(jobs, "set_offers_opt_in", set_opt_in)

    monkeypatch.setattr(settings, "QUEUE_DEBOUNCE_SECONDS", 0)
    monkeypatch.setattr(settings, "QUEUE_MAX_TRIES", 4)
    monkeypatch.setattr(jobs, "_retry_delay", lambda job_try: 0)
    monkeypatch.setattr(jobs, "LOCK_WAIT_SECONDS", 2)

    return database


@pytest.fixture
def whatsapp(monkeypatch):
    sent = []

    async def send(recipient, message):
        sent.append(message)
        return {"messages": [{"id": f"wamid.out{len(sent)}"}]}

    monkeypatch.setattr(jobs, "send_whatsapp_message", send)
    return sent


@pytest.fixture
def agent(monkeypatch):
    calls = []
    behaviour = {"fail_times": 0, "on_call": None}

    async def handle_message(session_id, message):
        calls.append(message)

        if behaviour["on_call"]:
            await behaviour["on_call"](len(calls))

        if len(calls) <= behaviour["fail_times"]:
            raise RuntimeError("Gemini unavailable")

        return {
            "customer_name_update": behaviour.get("name"),
            "reply": f"Reply to: {message}",
            "intent": "product_enquiry",
            "customer_profile": behaviour.get("profile") or {},
            "lead_score": 10,
            "flow_closed_now": behaviour.get("closes", False),
        }

    monkeypatch.setattr(jobs, "handle_message", handle_message)
    return calls, behaviour


def text_message(message_id, body):
    return {
        "from": PHONE,
        "id": message_id,
        "type": "text",
        "text": {"body": body},
    }


async def post_webhook(redis, messages, contacts=None):
    app.state.redis = redis

    body = json.dumps({
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{
            "field": "messages",
            "value": {"messages": messages, "contacts": contacts or []},
        }]}],
    }).encode()

    secret = settings.WHATSAPP_APP_SECRET.get_secret_value().encode()
    signature = hmac.new(secret, body, hashlib.sha256).hexdigest()

    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        return await client.post(
            "/api/v1/whatsapp/webhook",
            content=body,
            headers={"X-Hub-Signature-256": f"sha256={signature}"},
        )


async def run_worker(redis):
    worker = Worker(
        functions=[func(
            jobs.process_conversation,
            name=jobs.JOB_NAME,
            max_tries=settings.QUEUE_MAX_TRIES,
        )],
        redis_pool=redis,
        queue_name=QUEUE_NAME,
        burst=True,
        poll_delay=0.01,
        max_jobs=10,
        keep_result=3600,
        handle_signals=False,
    )
    await worker.main()
    await worker.close()
    return worker


async def queued_jobs(redis):
    return await redis.zcard(QUEUE_NAME)


async def test_webhook_saves_and_queues_message_once(redis, db):
    first = await post_webhook(redis, [text_message("wamid.1", "hi")])
    again = await post_webhook(redis, [text_message("wamid.1", "hi")])

    assert first.status_code == 200
    assert again.status_code == 200
    assert len(db.messages) == 1
    assert await queued_jobs(redis) == 1


async def test_webhook_asks_meta_to_resend_when_saving_fails(redis, db):
    db.fail_inbound_save = True

    response = await post_webhook(redis, [text_message("wamid.1", "hi")])

    assert response.status_code == 500
    assert await queued_jobs(redis) == 0


async def test_webhook_skips_non_text_messages(redis, db):
    response = await post_webhook(
        redis, [{"from": PHONE, "id": "wamid.img", "type": "image"}]
    )

    assert response.status_code == 200
    assert db.messages == []
    assert await queued_jobs(redis) == 0


async def test_quick_messages_get_one_reply_in_order(redis, db, whatsapp, agent):
    calls, _ = agent

    for index, text in enumerate(["hi", "iPhone 16", "price entha?"]):
        await post_webhook(redis, [text_message(f"wamid.{index}", text)])

    worker = await run_worker(redis)

    assert calls == ["hi\niPhone 16\nprice entha?"]
    assert whatsapp == ["Reply to: hi\niPhone 16\nprice entha?"]
    assert db.outbound()[0]["metadata"]["reply_to_ids"] == [
        "wamid.0", "wamid.1", "wamid.2",
    ]
    assert len(db.leads) == 1
    assert worker.jobs_failed == 0


async def test_message_during_processing_gets_its_own_reply(
    redis, db, whatsapp, agent
):
    calls, behaviour = agent

    async def customer_writes_again(call_number):
        if call_number == 1:
            await post_webhook(redis, [text_message("wamid.2", "256GB")])

    behaviour["on_call"] = customer_writes_again

    await post_webhook(redis, [text_message("wamid.1", "iPhone 16")])
    await run_worker(redis)

    assert calls == ["iPhone 16", "256GB"]
    assert whatsapp == ["Reply to: iPhone 16", "Reply to: 256GB"]


async def test_gemini_failure_is_retried(redis, db, whatsapp, agent):
    calls, behaviour = agent
    behaviour["fail_times"] = 2

    await post_webhook(redis, [text_message("wamid.1", "hi")])
    await run_worker(redis)

    assert len(calls) == 3
    assert whatsapp == ["Reply to: hi"]


async def test_fallback_sent_once_after_final_try(redis, db, whatsapp, agent):
    calls, behaviour = agent
    behaviour["fail_times"] = 100

    await post_webhook(redis, [text_message("wamid.1", "hi")])
    await run_worker(redis)

    assert len(calls) == settings.QUEUE_MAX_TRIES
    assert whatsapp == [jobs.FALLBACK_REPLY]
    assert db.outbound()[0]["sender_type"] == "system"
    assert db.leads == []


async def test_save_failure_after_send_causes_no_duplicate(
    redis, db, whatsapp, agent
):
    db.fail_outbound_save = True

    await post_webhook(redis, [text_message("wamid.1", "hi")])
    await run_worker(redis)

    # A later job for the same conversation finds nothing to answer.
    await jobs.enqueue_conversation_job(
        redis, "conversation-1", "customer-1", PHONE, "wamid.extra"
    )
    await run_worker(redis)

    assert whatsapp == ["Reply to: hi"]


async def test_temporary_whatsapp_error_is_retried(
    redis, db, agent, monkeypatch
):
    sent = []

    async def send(recipient, message):
        if not sent:
            sent.append(None)
            request = httpx.Request("POST", "https://graph.facebook.com")
            raise httpx.HTTPStatusError(
                "server error",
                request=request,
                response=httpx.Response(503, request=request),
            )
        sent.append(message)
        return {"messages": [{"id": "wamid.out"}]}

    monkeypatch.setattr(jobs, "send_whatsapp_message", send)

    await post_webhook(redis, [text_message("wamid.1", "hi")])
    await run_worker(redis)

    assert sent == [None, "Reply to: hi"]


async def test_old_unanswered_messages_are_not_answered(
    redis, db, whatsapp, agent
):
    db.messages.append({
        "conversation_id": "conversation-1",
        "direction": "inbound",
        "body": "old message",
        "provider_message_id": "wamid.old",
        "created_at": (
            datetime.now(timezone.utc) - timedelta(days=2)
        ).isoformat(),
    })

    await post_webhook(redis, [text_message("wamid.new", "new message")])
    await run_worker(redis)

    assert whatsapp == ["Reply to: new message"]


async def test_inbound_query_uses_utc_filters(monkeypatch):
    calls = []

    class Query:
        def __getattr__(self, name):
            def method(*args, **kwargs):
                calls.append((name, args))
                return self
            return method

        def execute(self):
            from types import SimpleNamespace
            return SimpleNamespace(data=[{"id": 2}, {"id": 1}])

    monkeypatch.setattr(history_repository, "get_supabase", Query)

    after = datetime(2026, 12, 22, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    rows = await history_repository.get_inbound_messages("c", after=after, limit=5)

    assert rows == [{"id": 1}, {"id": 2}]
    assert ("gt", ("created_at", "2026-12-22T04:30:00Z")) in calls
    assert ("eq", ("direction", "inbound")) in calls


async def test_webhook_shows_blue_tick_on_arrival(redis, db):
    await post_webhook(redis, [text_message("wamid.1", "hi")])
    await asyncio.sleep(0)

    # Shown straight away, before any worker has run.
    assert db.read_on_arrival == ["wamid.1"]


async def test_question_gets_blue_tick_and_typing_together(redis, db):
    await post_webhook(redis, [text_message("wamid.1", "S25 FE price entha?")])
    await asyncio.sleep(0)

    # One request does both: blue ticks then "typing..." at once.
    assert db.typing_on_arrival == ["wamid.1"]
    assert db.read_on_arrival == []


async def test_greeting_gets_only_blue_tick(redis, db):
    await post_webhook(redis, [text_message("wamid.1", "hi")])
    await asyncio.sleep(0)

    assert db.read_on_arrival == ["wamid.1"]
    assert db.typing_on_arrival == []


async def test_follow_up_messages_skip_customer_lookups(redis, db):
    await post_webhook(redis, [text_message("wamid.1", "hi")])
    await post_webhook(redis, [text_message("wamid.2", "S25 price?")])
    await post_webhook(redis, [text_message("wamid.3", "8/256")])

    assert db.lookups == 1
    assert len(db.messages) == 3


async def test_worker_does_not_resend_typing_shown_by_webhook(
    redis, db, whatsapp, agent, monkeypatch
):
    calls = []

    async def typing(message_id):
        calls.append(message_id)

    monkeypatch.setattr(jobs, "send_typing_indicator", typing)
    monkeypatch.setattr(settings, "TYPING_DELAY_SECONDS", 0)

    await post_webhook(redis, [text_message("wamid.1", "S25 price?")])
    await run_worker(redis)

    # Webhook showed it; the worker only refreshes after 20 s.
    assert calls == []
    assert whatsapp == ["Reply to: S25 price?"]


async def test_no_blue_tick_for_messages_the_bot_skips(redis, db):
    await post_webhook(redis, [{"from": PHONE, "id": "wamid.img", "type": "image"}])
    await asyncio.sleep(0)

    assert db.read_on_arrival == []


async def test_fast_reply_comes_without_typing(
    redis, db, whatsapp, agent, monkeypatch
):
    calls = []

    async def typing(message_id):
        calls.append(message_id)

    monkeypatch.setattr(jobs, "send_typing_indicator", typing)

    await post_webhook(redis, [text_message("wamid.1", "hi")])
    await run_worker(redis)

    # The reply came before TYPING_DELAY_SECONDS, so no "typing...".
    assert calls == []
    assert whatsapp == ["Reply to: hi"]


async def test_typing_kept_alive_during_slow_reply_and_never_after(
    redis, db, whatsapp, agent, monkeypatch
):
    events = []
    _, behaviour = agent

    async def typing(message_id):
        events.append("typing")

    async def slow_ai(number):
        await asyncio.sleep(0.35)

    async def send(recipient, message):
        events.append("reply")
        whatsapp.append(message)
        return {"messages": [{"id": "wamid.out"}]}

    monkeypatch.setattr(jobs, "send_typing_indicator", typing)
    monkeypatch.setattr(jobs, "send_whatsapp_message", send)
    monkeypatch.setattr(settings, "TYPING_DELAY_SECONDS", 0.1)
    monkeypatch.setattr(jobs, "TYPING_REFRESH_SECONDS", 0.1)
    behaviour["on_call"] = slow_ai

    await post_webhook(redis, [text_message("wamid.1", "hi")])
    await run_worker(redis)
    await asyncio.sleep(0.3)

    assert events.count("typing") >= 2
    assert events[-1] == "reply"


async def test_slow_typing_does_not_hold_the_reply(
    redis, db, whatsapp, agent, monkeypatch
):
    async def typing(message_id):
        await asyncio.sleep(30)

    monkeypatch.setattr(jobs, "send_typing_indicator", typing)
    monkeypatch.setattr(settings, "TYPING_DELAY_SECONDS", 0)
    monkeypatch.setattr(jobs, "TYPING_WAIT_SECONDS", 0.05)

    await post_webhook(redis, [text_message("wamid.1", "hi")])
    await asyncio.wait_for(run_worker(redis), 5)

    assert whatsapp == ["Reply to: hi"]


async def test_webhook_saves_whatsapp_profile_name(redis, db):
    await post_webhook(
        redis,
        [text_message("wamid.1", "hi")],
        contacts=[{"wa_id": PHONE, "profile": {"name": "Prabhas"}}],
    )

    assert db.profile_names == ["Prabhas"]


async def test_name_typed_in_chat_is_saved(redis, db, whatsapp, agent):
    _, behaviour = agent
    behaviour["name"] = "Ravi"

    await post_webhook(redis, [text_message("wamid.1", "na peru Ravi")])
    await run_worker(redis)

    assert db.customer_names == [("customer-1", "Ravi")]


async def test_no_name_update_when_none_given(redis, db, whatsapp, agent):
    await post_webhook(redis, [text_message("wamid.1", "hi")])
    await run_worker(redis)

    assert db.customer_names == []


# --------------------------------------------------
# Offers buttons at the end of the chat
# --------------------------------------------------

@pytest.fixture
def buttons_sent(monkeypatch):
    sent = []

    async def send(recipient, body, buttons):
        sent.append((body, buttons))
        return {"messages": [{"id": f"wamid.btn{len(sent)}"}]}

    monkeypatch.setattr(jobs, "send_whatsapp_buttons", send)
    return sent


def button_tap(message_id, button_id, title):
    return {
        "from": PHONE,
        "id": message_id,
        "type": "interactive",
        "interactive": {
            "type": "button_reply",
            "button_reply": {"id": button_id, "title": title},
        },
    }


async def test_thank_you_reply_ends_with_offers_buttons(
    redis, db, whatsapp, agent, buttons_sent
):
    _, behaviour = agent
    behaviour.update(closes=True, profile={"brand": "Samsung", "model": "Galaxy S25 FE"})

    await post_webhook(redis, [text_message("wamid.1", "cash")])
    await run_worker(redis)

    assert whatsapp == []
    [(body, buttons)] = buttons_sent
    assert body.startswith("Reply to: cash")
    assert "Arudra Mobiles nunchi mee Samsung Galaxy S25 FE ki" in body
    assert [b["id"] for b in buttons] == ["offers_yes", "offers_no"]
    assert all(len(b["title"]) <= 20 for b in buttons)
    assert db.offers_asked == 1

    [reply] = db.outbound()
    assert reply["message_type"] == "interactive"
    assert reply["body"] == body
    assert len(db.leads) == 1


async def test_offers_asked_only_once(redis, db, whatsapp, agent, buttons_sent):
    _, behaviour = agent
    behaviour["closes"] = True

    await post_webhook(redis, [text_message("wamid.1", "cash")])
    await run_worker(redis)
    await post_webhook(redis, [text_message("wamid.2", "phonepe")])
    await run_worker(redis)

    assert len(buttons_sent) == 1
    assert whatsapp == ["Reply to: phonepe"]


async def test_customer_who_answered_is_not_asked_again(
    redis, db, whatsapp, agent, buttons_sent
):
    _, behaviour = agent
    behaviour["closes"] = True
    db.offers["offers_opt_in"] = False

    await post_webhook(redis, [text_message("wamid.1", "cash")])
    await run_worker(redis)

    assert buttons_sent == []
    assert whatsapp == ["Reply to: cash"]


async def test_normal_replies_have_no_buttons(redis, db, whatsapp, agent, buttons_sent):
    await post_webhook(redis, [text_message("wamid.1", "S25 FE price?")])
    await run_worker(redis)

    assert buttons_sent == []
    assert db.offers_asked == 0


async def test_yes_tap_is_saved_and_answered_without_ai(redis, db, whatsapp, agent):
    calls, _ = agent

    await post_webhook(redis, [button_tap("wamid.t1", "offers_yes", "Haa, cheppandi 👍")])
    await run_worker(redis)

    assert calls == []
    assert db.offers_answers == [True]
    assert whatsapp == [jobs.offers_consent.ACK["offers_yes"]]

    tap = db.messages[0]
    assert tap["body"] == "Haa, cheppandi 👍"
    assert tap["message_type"] == "interactive"
    assert tap["metadata"]["button_id"] == "offers_yes"
    assert db.outbound()[0]["sender_type"] == "system"
    assert db.leads == []


async def test_no_tap_is_saved(redis, db, whatsapp, agent):
    await post_webhook(redis, [button_tap("wamid.t1", "offers_no", "Vaddu")])
    await run_worker(redis)

    assert db.offers_answers == [False]
    assert whatsapp == [jobs.offers_consent.ACK["offers_no"]]


async def test_stop_message_opts_out(redis, db, whatsapp, agent):
    calls, _ = agent

    await post_webhook(redis, [text_message("wamid.1", "STOP")])
    await run_worker(redis)

    assert calls == []
    assert db.offers_answers == [False]
    assert whatsapp == [jobs.offers_consent.ACK["offers_stop"]]


async def test_tap_with_a_question_still_gets_an_ai_answer(redis, db, whatsapp, agent):
    calls, _ = agent

    await post_webhook(redis, [
        button_tap("wamid.t1", "offers_yes", "Haa, cheppandi 👍"),
        text_message("wamid.2", "EMI undha?"),
    ])
    await run_worker(redis)

    assert db.offers_answers == [True]
    assert calls == ["EMI undha?"]
    assert whatsapp == ["Reply to: EMI undha?"]


async def test_rejected_buttons_fall_back_to_text(
    redis, db, whatsapp, agent, monkeypatch
):
    _, behaviour = agent
    behaviour["closes"] = True

    async def rejected(recipient, body, buttons):
        request = httpx.Request("POST", "https://graph.facebook.com")
        raise httpx.HTTPStatusError(
            "bad", request=request, response=httpx.Response(400, request=request)
        )

    monkeypatch.setattr(jobs, "send_whatsapp_buttons", rejected)

    await post_webhook(redis, [text_message("wamid.1", "cash")])
    await run_worker(redis)

    [text] = whatsapp
    assert text.startswith("Reply to: cash")
    assert db.offers_asked == 0
    assert db.outbound()[0]["message_type"] == "text"


async def test_offers_columns_missing_sends_plain_thank_you(
    redis, db, whatsapp, agent, buttons_sent, monkeypatch
):
    _, behaviour = agent
    behaviour["closes"] = True

    async def missing(customer_id):
        raise RuntimeError("column customers.offers_opt_in does not exist")

    monkeypatch.setattr(jobs, "get_customer_offers", missing)

    await post_webhook(redis, [text_message("wamid.1", "cash")])
    await run_worker(redis)

    assert buttons_sent == []
    assert whatsapp == ["Reply to: cash"]
