import pytest

from app.services import lead_service


pytestmark = pytest.mark.asyncio


class FakeTable:
    def __init__(self, store, name):
        self.store = store
        self.name = name
        self.action = None
        self.payload = None

    def select(self, *args, **kwargs):
        self.action = "select"
        return self

    def update(self, payload):
        self.action, self.payload = "update", payload
        return self

    def insert(self, payload):
        self.action, self.payload = "insert", payload
        return self

    def __getattr__(self, name):
        # eq, order, limit, in_ and the not_ chain: no filtering needed.
        return lambda *args, **kwargs: self

    @property
    def not_(self):
        return self

    def execute(self):
        class Result:
            pass

        result = Result()
        lead = self.store.get("lead")

        if self.name == "conversations":
            result.data = [{}]
        elif self.action == "select":
            result.data = [dict(lead)] if lead else []
        else:
            self.store["lead"] = {**(lead or {"id": "lead-1"}), **self.payload}
            result.data = [self.store["lead"]]

        return result


@pytest.fixture
def store(monkeypatch):
    store = {}

    class Client:
        def table(self, name):
            return FakeTable(store, name)

    monkeypatch.setattr(lead_service, "get_supabase", lambda: Client())
    return store


async def save(score):
    return await lead_service.save_lead_from_agent(
        customer_id="customer-1",
        conversation_id="conversation-1",
        agent_result={"lead_score": score, "customer_profile": {}},
    )


async def test_goodbye_does_not_erase_a_high_score(store):
    await save(91)
    lead = await save(1)

    assert lead["intent_score"] == 91


async def test_score_rises_and_new_lead_becomes_interested(store):
    first = await save(10)
    second = await save(45)

    assert first["status"] == "new"
    assert second["intent_score"] == 45
    assert second["status"] == "interested"


async def test_staff_status_is_kept(store):
    await save(50)
    store["lead"]["status"] = "negotiating"

    lead = await save(95)

    assert lead["status"] == "negotiating"
