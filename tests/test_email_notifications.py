import uuid

import fakeredis
import httpx
import pytest
import pytest_asyncio
import redis.asyncio as redis_asyncio
from arq import Retry
from arq.connections import ArqRedis
from pydantic import SecretStr

from app.config import settings
from app.services import email_notifications as notes


pytestmark = pytest.mark.asyncio


class Result:
    def __init__(self, data):
        self.data = data


class Query:
    """Just enough of the supabase-py query builder for these tests."""

    def __init__(self, db, table):
        self.db, self.table, self.filters = db, table, []
        self.action, self.values, self.ignore = "select", None, False

    def select(self, *args, **kwargs):
        return self

    def eq(self, column, value):
        self.filters.append(lambda row: row.get(column) == value)
        return self

    def gt(self, column, value):
        self.filters.append(lambda row: str(row.get(column)) > str(value))
        return self

    def order(self, *args, **kwargs):
        return self

    def limit(self, *args):
        return self

    def upsert(self, values, on_conflict=None, ignore_duplicates=False):
        self.action, self.values = "upsert", values
        self.key, self.ignore = on_conflict, ignore_duplicates
        return self

    def update(self, values):
        self.action, self.values = "update", values
        return self

    def execute(self):
        rows = self.db.tables.setdefault(self.table, [])

        if self.action == "upsert":
            if any(row[self.key] == self.values[self.key] for row in rows):
                return Result([])
            row = {"id": str(uuid.uuid4()), "status": "pending", "attempts": 0, **self.values}
            rows.append(row)
            return Result([dict(row)])

        matched = [row for row in rows if all(f(row) for f in self.filters)]

        if self.action == "update":
            for row in matched:
                row.update(self.values)

        return Result([dict(row) for row in matched])


class FakeSupabase:
    def __init__(self):
        self.tables = {
            "notification_state": [{"id": 1, "unviewed_count": 0, "epoch": 0, "last_viewed_at": None}],
            "admin_users": [
                {"email": "owner@example.com", "is_active": True},
                {"email": "old@example.com", "is_active": False},
            ],
            "leads": [],
        }
        self.counted = set()

    def table(self, name):
        return Query(self, name)

    def rpc(self, name, params):
        state = self.tables["notification_state"][0]

        if name == "count_new_lead":
            lead_id = params["p_lead_id"]
            if lead_id in self.counted:
                row = {"counted": False, "unviewed_count": state["unviewed_count"], "epoch": state["epoch"]}
            else:
                self.counted.add(lead_id)
                state["unviewed_count"] += 1
                row = {"counted": True, "unviewed_count": state["unviewed_count"], "epoch": state["epoch"]}
        else:  # mark_leads_viewed
            waiting = state["unviewed_count"]
            state["unviewed_count"] = 0
            if waiting:
                state["epoch"] += 1
            state["last_viewed_at"] = "2026-12-24T10:00:00+00:00"
            row = {"previous_count": waiting, "epoch": state["epoch"]}

        return Query(self, "_rpc_result")._with([row])

    def emails(self, kind=None):
        rows = self.tables.get("email_notifications", [])
        return [row for row in rows if kind is None or row["kind"] == kind]


def _with(self, rows):
    self.execute = lambda: Result(rows)
    return self


Query._with = _with


@pytest.fixture
def db(monkeypatch):
    fake = FakeSupabase()
    monkeypatch.setattr(notes, "get_supabase", lambda: fake)
    monkeypatch.setattr(settings, "RESEND_API_KEY", SecretStr("re_test"))
    monkeypatch.setattr(settings, "EMAIL_FROM", "CRM <crm@example.com>")
    monkeypatch.setattr(settings, "NOTIFY_EMAIL_TO", None)
    # Never read the real .env in tests.
    monkeypatch.setattr(notes, "live_env", lambda name: None)
    monkeypatch.setattr(settings, "UNVIEWED_LEADS_THRESHOLD", 5)
    monkeypatch.setattr(settings, "EMAIL_MAX_TRIES", 3)
    return fake


@pytest_asyncio.fixture
async def redis():
    server = fakeredis.FakeServer()
    pool = ArqRedis(redis_asyncio.ConnectionPool(
        connection_class=fakeredis.FakeAsyncRedisConnection, server=server,
    ))
    yield pool
    await pool.aclose()


async def queued(redis):
    return await redis.zcard("arq:queue")


ADMIN = {"id": "admin-1", "email": "Owner@Example.com"}


async def test_login_email_once_per_session(db, redis):
    first = await notes.notify_admin_login(redis, ADMIN, "sess-1", ip="1.2.3.4")
    refresh = await notes.notify_admin_login(redis, ADMIN, "sess-1")
    new_login = await notes.notify_admin_login(redis, ADMIN, "sess-2")

    assert first and new_login and refresh is None
    emails = db.emails("login")
    assert len(emails) == 2
    assert emails[0]["recipients"] == ["owner@example.com"]
    assert emails[0]["dedupe_key"] == "login:admin-1:sess-1"
    assert await queued(redis) == 2


async def test_logout_email_once_per_session(db, redis):
    first = await notes.notify_admin_login(redis, ADMIN, "sess-1", event="logout")
    again = await notes.notify_admin_login(redis, ADMIN, "sess-1", event="logout")

    assert first and again is None
    [email] = db.emails("login")
    assert email["dedupe_key"] == "logout:admin-1:sess-1"
    assert email["payload"]["event"] == "logout"

    rendered = notes.render_email("login", email["payload"])
    assert rendered["subject"].startswith("Signed out of")
    assert "signed out of" in rendered["text"]


async def test_notify_email_to_receives_every_email(db, redis, monkeypatch):
    monkeypatch.setattr(
        notes, "live_env",
        lambda name: " Me@Example.com, client@example.com " if name == "NOTIFY_EMAIL_TO" else None,
    )

    await notes.notify_admin_login(redis, ADMIN)
    await notes.notify_new_lead(redis, {"id": "lead-1"})

    expected = ["client@example.com", "me@example.com"]
    assert db.emails("login")[0]["recipients"] == expected
    assert db.emails("first_lead")[0]["recipients"] == expected


async def test_nothing_queued_when_resend_not_configured(db, redis, monkeypatch):
    monkeypatch.setattr(settings, "EMAIL_FROM", None)

    assert await notes.notify_admin_login(redis, ADMIN) is None
    assert db.emails() == []


async def test_first_lead_email_once_per_day(db, redis):
    for number in range(3):
        await notes.notify_new_lead(redis, {"id": f"lead-{number}"})

    [email] = db.emails("first_lead")
    assert email["payload"] == {"lead_id": "lead-0"}
    # Only active admins receive lead emails.
    assert email["recipients"] == ["owner@example.com"]


async def test_unviewed_emails_at_5_then_every_new_lead(db, redis):
    for number in range(1, 8):
        await notes.notify_new_lead(redis, {"id": f"lead-{number}"})

    keys = [row["dedupe_key"] for row in db.emails("unviewed_leads")]
    assert keys == ["unviewed:0:5", "unviewed:0:6", "unviewed:0:7"]


async def test_a_lead_is_never_counted_twice(db, redis):
    for _ in range(6):
        await notes.notify_new_lead(redis, {"id": "same-lead"})

    assert db.tables["notification_state"][0]["unviewed_count"] == 1
    assert db.emails("unviewed_leads") == []


async def test_opening_dashboard_starts_a_fresh_count(db, redis):
    for number in range(5):
        await notes.notify_new_lead(redis, {"id": f"a{number}"})

    assert await notes.mark_leads_viewed("admin-1") == 5

    for number in range(5):
        await notes.notify_new_lead(redis, {"id": f"b{number}"})

    keys = [row["dedupe_key"] for row in db.emails("unviewed_leads")]
    assert keys == ["unviewed:0:5", "unviewed:1:5"]


# --------------------------------------------------
# Sending job
# --------------------------------------------------

def resend_replies(monkeypatch, *responses):
    calls = []
    replies = list(responses)

    async def post(idempotency_key, body):
        calls.append((idempotency_key, body))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, data = reply
        return httpx.Response(status, json=data)

    monkeypatch.setattr(notes, "post_to_resend", post)
    return calls


async def login_email(db, redis):
    await notes.notify_admin_login(redis, ADMIN)
    return db.emails("login")[0]


async def test_send_success_uses_idempotency_key(db, redis, monkeypatch):
    calls = resend_replies(monkeypatch, (200, {"id": "re_123"}))
    email = await login_email(db, redis)

    result = await notes.send_email_notification({"job_try": 1}, email["id"])

    assert result == {"status": "sent"}
    assert email["status"] == "sent" or db.emails("login")[0]["status"] == "sent"
    assert db.emails("login")[0]["provider_message_id"] == "re_123"
    key, body = calls[0]
    assert key == email["dedupe_key"]
    assert body["to"] == ["owner@example.com"]
    assert body["subject"] == "New login to Arudra Mobiles CRM"


async def test_already_sent_is_not_sent_again(db, redis, monkeypatch):
    calls = resend_replies(monkeypatch, (200, {"id": "re_1"}))
    email = await login_email(db, redis)

    await notes.send_email_notification({"job_try": 1}, email["id"])
    await notes.send_email_notification({"job_try": 1}, email["id"])

    assert len(calls) == 1


async def test_temporary_error_retries_with_same_content(db, redis, monkeypatch):
    calls = resend_replies(
        monkeypatch,
        (500, {"message": "server error"}),
        httpx.ConnectError("down"),
        (200, {"id": "re_ok"}),
    )
    email = await login_email(db, redis)

    for job_try in (1, 2):
        with pytest.raises(Retry):
            await notes.send_email_notification({"job_try": job_try}, email["id"])

    assert db.emails("login")[0]["status"] == "pending"
    assert await notes.send_email_notification({"job_try": 3}, email["id"]) == {"status": "sent"}

    # Every try sent the identical email with the identical key.
    assert len({(key, body["html"]) for key, body in calls}) == 1
    assert db.emails("login")[0]["attempts"] == 3


async def test_gives_up_after_max_tries(db, redis, monkeypatch):
    resend_replies(monkeypatch, (429, {"message": "rate limited"}))
    email = await login_email(db, redis)

    result = await notes.send_email_notification({"job_try": 3}, email["id"])

    assert result == {"status": "failed"}
    assert db.emails("login")[0]["last_error"] == "429: rate limited"


async def test_permanent_error_is_not_retried(db, redis, monkeypatch):
    resend_replies(monkeypatch, (422, {"message": "Invalid `from` field"}))
    email = await login_email(db, redis)

    result = await notes.send_email_notification({"job_try": 1}, email["id"])

    assert result == {"status": "failed"}
    assert "Invalid `from` field" in db.emails("login")[0]["last_error"]


async def test_unviewed_email_skipped_if_dashboard_opened_first(db, redis, monkeypatch):
    calls = resend_replies(monkeypatch)
    for number in range(5):
        await notes.notify_new_lead(redis, {"id": f"lead-{number}"})

    await notes.mark_leads_viewed("admin-1")
    email = db.emails("unviewed_leads")[0]

    result = await notes.send_email_notification({"job_try": 1}, email["id"])

    assert result == {"status": "skipped"}
    assert calls == []


@pytest.mark.filterwarnings("ignore")
def test_unviewed_email_content(db):
    db.tables["leads"] = [{
        "id": "l1", "interested_product": "Samsung", "product_model": "S25 FE",
        "intent_score": 83, "created_at": "2026-12-24T09:00:00+00:00",
        "customers": {"name": None, "whatsapp_profile_name": "Ravi <b>", "phone_e164": "+919876543210"},
    }]

    email = notes.render_email("unviewed_leads", {"count": 6, "epoch": 0})

    assert email["subject"] == "6 new leads are waiting"
    assert "Ravi &lt;b&gt;" in email["html"]          # escaped
    assert "•••• 3210" in email["html"]               # phone masked
    assert "+919876543210" not in email["html"]
    assert "and 5 more" in email["text"]
