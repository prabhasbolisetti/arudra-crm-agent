import pytest
from fastapi.testclient import TestClient

from app.api import admin
from app.main import app


class FakeQuery:
    """Records the PostgREST calls made by the admin endpoints."""

    def __init__(self, log, rows):
        self.log = log
        self.rows = rows

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.log.append((name, args))
            return self
        return call

    @property
    def not_(self):
        self.log.append(("not", ()))
        return self

    def execute(self):
        class Result:
            pass

        result = Result()
        result.data = self.rows
        result.count = len(self.rows)
        return result


@pytest.fixture
def supabase(monkeypatch):
    state = {"log": [], "rows": [{"id": "lead-1", "call_done_at": None}]}

    class Client:
        def table(self, name):
            state["log"].append(("table", (name,)))
            return FakeQuery(state["log"], state["rows"])

    monkeypatch.setattr(admin, "get_supabase", lambda: Client())
    app.dependency_overrides[admin.require_admin] = lambda: {"id": "admin-1"}
    yield state
    app.dependency_overrides.clear()


def test_tick_call_done_records_time_and_admin(supabase):
    response = TestClient(app).patch(
        "/api/v1/admin/leads/lead-1/call", json={"done": True}
    )

    assert response.status_code == 200
    update = next(args[0] for name, args in supabase["log"] if name == "update")
    assert update["call_done_by"] == "admin-1"
    assert update["call_done_at"]


def test_untick_clears_call(supabase):
    TestClient(app).patch("/api/v1/admin/leads/lead-1/call", json={"done": False})

    update = next(args[0] for name, args in supabase["log"] if name == "update")
    assert update == {"call_done_at": None, "call_done_by": None}


def test_call_done_rejects_bad_body(supabase):
    response = TestClient(app).patch(
        "/api/v1/admin/leads/lead-1/call", json={"done": "yes"}
    )

    assert response.status_code == 400


def test_unknown_lead_returns_404(supabase):
    supabase["rows"] = []

    response = TestClient(app).patch(
        "/api/v1/admin/leads/missing/call", json={"done": True}
    )

    assert response.status_code == 404


def test_calls_page_filters_called_and_sorts_by_call_time(supabase):
    response = TestClient(app).get(
        "/api/v1/admin/leads?call_done=true&sort=called"
    )

    assert response.status_code == 200
    log = supabase["log"]
    assert ("not", ()) in log
    assert ("is_", ("call_done_at", "null")) in log
    assert any(name == "order" and args[0] == "call_done_at" for name, args in log)


def test_leads_page_shows_only_not_called(supabase):
    TestClient(app).get("/api/v1/admin/leads?call_done=false")

    log = supabase["log"]
    assert ("is_", ("call_done_at", "null")) in log
    assert ("not", ()) not in log


def test_day_filter_uses_last_message_for_leads(supabase):
    TestClient(app).get(
        "/api/v1/admin/leads?call_done=false"
        "&date_from=2026-12-23T00:00:00%2B05:30&date_to=2026-12-24T00:00:00%2B05:30"
    )

    log = supabase["log"]
    assert any(name == "gte" and args[0] == "last_message_at" for name, args in log)
    assert any(name == "lt" and args[0] == "last_message_at" for name, args in log)


def test_day_filter_uses_call_time_for_calls(supabase):
    TestClient(app).get(
        "/api/v1/admin/leads?call_done=true&sort=called"
        "&date_from=2026-12-23T00:00:00%2B05:30"
    )

    assert any(
        name == "gte" and args[0] == "call_done_at" for name, args in supabase["log"]
    )


def test_missing_call_columns_falls_back_instead_of_500(supabase, monkeypatch):
    calls = {"n": 0}
    original = FakeQuery.execute

    def execute(self):
        calls["n"] += 1
        # Only this query: the entries after its table() call.
        last_table = max(i for i, (name, _) in enumerate(self.log) if name == "table")
        current = self.log[last_table:]
        if any(args and args[0] == "call_done_at" for _, args in current):
            raise RuntimeError("column leads.call_done_at does not exist")
        return original(self)

    monkeypatch.setattr(FakeQuery, "execute", execute)
    client = TestClient(app)

    leads = client.get("/api/v1/admin/leads?call_done=false").json()
    supabase["log"].clear()
    called = client.get("/api/v1/admin/leads?call_done=true&sort=called").json()

    assert leads["call_tracking"] is False
    assert leads["items"]
    assert called == {
        "items": [], "count": 0, "limit": 50, "offset": 0, "call_tracking": False,
    }
