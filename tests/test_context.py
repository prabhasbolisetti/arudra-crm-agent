from types import SimpleNamespace

import pytest

from app.agent import sales_agent
from app.chains.intent_chain import SalesAnalysis, _build_messages
from app.memory import conversation_manager, history_repository


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    monkeypatch.setattr(conversation_manager, "_conversations", {})
    monkeypatch.setattr(sales_agent.settings, "CHAT_HISTORY_MESSAGES", 0)

    async def no_catalogue(**kwargs):
        return "CATALOGUE MATCHES: none (test)"

    # Unit tests never call the real embedding API.
    monkeypatch.setattr(sales_agent, "build_catalogue_context", no_catalogue)


@pytest.fixture
def captured(monkeypatch):
    calls = []

    async def fake_analysis(**kwargs):
        calls.append(kwargs)
        return SalesAnalysis(
            intent="price_enquiry",
            business_scope="in_scope",
            reply="Sare andi",
            next_best_action="Asked 128GB or 256GB",
            profile_update={"brand": "Apple", "budget_max_inr": 70000},
        )

    monkeypatch.setattr(
        sales_agent, "analyze_sales_conversation", fake_analysis
    )
    return calls


def test_context_is_compact_and_structured():
    context = conversation_manager.build_customer_context({
        "profile": {
            "brand": "Apple",
            "color": "",
            "budget_max_inr": 70000,
            "purchase_timeline": "this week",
            "objections": [],
        },
        "latest_intent": None,
    })

    assert context == {
        "preferences": {"brand": "Apple"},
        "budget": {"max_inr": 70000},
        "purchase_timeline": "this week",
        "next_step": "ask_model",
    }


def test_new_customer_context_is_empty():
    conversation = conversation_manager.get_conversation("new")
    assert conversation_manager.build_customer_context(conversation) == {
        "next_step": "ask_brand",
    }


def test_prompt_has_json_and_message_once():
    messages = _build_messages(
        message="price entha",
        customer_context={"budget": {"max_inr": 70000}},
        business_context="CATALOGUE",
        history=[],
    )

    assert len(messages) == 2
    content = messages[1].content
    assert '{"budget":{"max_inr":70000}}' in content
    assert content.count("price entha") == 1
    assert "CATALOGUE" in content


@pytest.mark.asyncio
async def test_history_not_sent_by_default(captured):
    await sales_agent.handle_message("c1", "iPhone kavali")
    await sales_agent.handle_message("c1", "256")

    assert captured[1]["history"] == []
    assert captured[1]["customer_context"] == {
        "preferences": {"brand": "Apple"},
        "budget": {"max_inr": 70000},
        "last_turn": {
            "intent": "price_enquiry",
            "action": "Asked 128GB or 256GB",
        },
        "next_step": "ask_model",
        "customer_greeted": False,
    }


@pytest.mark.asyncio
async def test_history_can_be_enabled(monkeypatch, captured):
    monkeypatch.setattr(sales_agent.settings, "CHAT_HISTORY_MESSAGES", 2)

    for text in ("one", "two", "three"):
        await sales_agent.handle_message("c2", text)

    assert [m["content"] for m in captured[2]["history"]] == [
        "two",
        "Sare andi",
    ]


def test_brand_change_clears_old_model():
    result = sales_agent._merge_profile(
        {"brand": "Apple", "model": "iPhone 15", "budget_max_inr": 70000},
        {"brand": "Samsung"},
    )
    assert result == {"brand": "Samsung", "budget_max_inr": 70000}


@pytest.mark.asyncio
async def test_state_is_read_from_latest_agent_message(monkeypatch):
    class Query:
        def __getattr__(self, name):
            return lambda *args, **kwargs: self

        def execute(self):
            return SimpleNamespace(data=[{"metadata": {"agent_response": {
                "customer_profile": {"brand": "Apple"},
                "intent": "purchase",
                "next_best_action": "Asked for colour",
            }}}])

    monkeypatch.setattr(history_repository, "get_supabase", Query)

    assert await history_repository.get_conversation_state("conv") == {
        "profile": {"brand": "Apple"},
        "latest_intent": "purchase",
        "next_best_action": "Asked for colour",
    }


def test_known_name_is_sent_to_ai():
    context = conversation_manager.build_customer_context(
        {"profile": {"customer_name": "Ravi"}}
    )

    assert context == {"customer_name": "Ravi", "next_step": "ask_brand"}
