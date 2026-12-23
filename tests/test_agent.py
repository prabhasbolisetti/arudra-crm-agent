
import os

os.environ.update({
    "GEMINI_API_KEY": "test-key",
    "WHATSAPP_ACCESS_TOKEN": "test-token",
    "WHATSAPP_PHONE_NUMBER_ID": "123456",
    "WHATSAPP_BUSINESS_ACCOUNT_ID": "123456",
    "WHATSAPP_VERIFY_TOKEN": "test-verify",
    "WHATSAPP_APP_SECRET": "test-secret",
})

from types import SimpleNamespace
import pytest

from app.agent import sales_agent


@pytest.fixture
def agent_dependencies(monkeypatch):
    conversation = {
        "history": [],
        "profile": {},
    }
    saved = []

    monkeypatch.setattr(
        sales_agent,
        "get_conversation",
        lambda session_id: conversation,
    )

    async def catalogue(**kwargs):
        return "Mobile catalogue"

    monkeypatch.setattr(
        sales_agent,
        "build_catalogue_context",
        catalogue,
    )

    monkeypatch.setattr(
        sales_agent,
        "save_turn",
        lambda **kwargs: saved.append(kwargs),
    )

    monkeypatch.setattr(
        sales_agent,
        "calculate_lead_score",
        lambda profile, signals=None: {
            "score": 75,
            "level": "hot",
            "signal_breakdown": {"intent": 75},
        },
    )

    return conversation, saved


def make_analysis(
    reply="Hello customer",
    scope="in_scope",
    intent="product_query",
    profile=None,
):
    return SimpleNamespace(
        reply=reply,
        business_scope=scope,
        intent=intent,
        profile_update=SimpleNamespace(
            model_dump=lambda **kwargs: profile or {}
        ),
        buying_signals=SimpleNamespace(
            model_dump=lambda: {"purchase_intent": 0.8}
        ),
        next_best_action="Ask budget",
        handoff_required=False,
    )


@pytest.mark.asyncio
async def test_handle_message_success(
    monkeypatch,
    agent_dependencies,
):
    conversation, saved = agent_dependencies

    async def fake_analysis(**kwargs):
        return make_analysis(
            reply="Welcome to Arudra Mobiles",
            profile={
                "brand": "Apple",
                "budget_max_inr": 70000,
            },
        )

    monkeypatch.setattr(
        sales_agent,
        "analyze_sales_conversation",
        fake_analysis,
    )

    result = await sales_agent.handle_message(
        "customer001",
        "I want an iPhone",
    )

    assert result["reply"] == "Welcome to Arudra Mobiles"
    assert result["intent"] == "product_query"
    assert result["lead_score"] == 75
    assert result["lead_level"] == "hot"

    assert conversation["profile"]["brand"] == "Apple"
    assert conversation["profile"]["budget_max_inr"] == 70000

    assert len(saved) == 1


@pytest.mark.asyncio
async def test_out_of_scope_message(
    monkeypatch,
    agent_dependencies,
):
    async def fake_analysis(**kwargs):
        return make_analysis(
            reply="",
            scope="out_of_scope",
            intent="out_of_scope",
        )

    monkeypatch.setattr(
        sales_agent,
        "analyze_sales_conversation",
        fake_analysis,
    )

    result = await sales_agent.handle_message(
        "customer002",
        "Tell me about cricket",
    )

    assert result["reply"] == sales_agent.OUT_OF_SCOPE_REPLY


@pytest.mark.asyncio
async def test_empty_session_id():
    with pytest.raises(ValueError):
        await sales_agent.handle_message("", "Hello")


@pytest.mark.asyncio
async def test_empty_message():
    with pytest.raises(ValueError):
        await sales_agent.handle_message("customer003", "")


@pytest.mark.asyncio
async def test_message_exceeds_limit():
    with pytest.raises(ValueError):
        await sales_agent.handle_message(
            "customer004",
            "A" * 2001,
        )


def test_merge_profile():
    current = {
        "brand": "Apple",
        "preferences": ["camera"],
    }

    updates = {
        "brand": "",
        "budget": 60000,
        "preferences": ["camera", "battery"],
    }

    result = sales_agent._merge_profile(current, updates)

    assert result["brand"] == "Apple"
    assert result["budget"] == 60000
    assert result["preferences"] == ["camera", "battery"]


def test_normalise_reply():
    result = sales_agent._normalise_reply(
        "  Hello   customer \n welcome "
    )

    assert result == "Hello customer welcome"


def test_normalise_reply_maximum_length():
    result = sales_agent._normalise_reply("A" * 2000)

    assert len(result) == 1500


def test_empty_reply_rejected():
    with pytest.raises(RuntimeError):
        sales_agent._normalise_reply("")


import pytest as _pytest
from app.agent.sales_agent import clean_customer_name


@_pytest.mark.parametrize("value, expected", [
    ("Ravi", "Ravi"),
    ("  ravi   kumar ", "ravi kumar"),
    ("K. Ravi", "K. Ravi"),
    ("Sai-Teja", "Sai-Teja"),
    ("O'Neil", "O'Neil"),
    ("రవి", "రవి"),
    ("", None),
    (None, None),
    ("Ravi123", None),
    ("samsung s23", None),
    ("hi i am ravi from kavali town", None),
    ("x" * 61, None),
])
def test_clean_customer_name(value, expected):
    assert clean_customer_name(value) == expected
