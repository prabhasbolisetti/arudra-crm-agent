import pytest

from app.agent import sales_agent
from app.chains.intent_chain import BuyingSignals
from app.memory import conversation_manager
from app.memory.conversation_manager import next_step
from app.qualification.scoring import calculate_lead_score, timeline_bucket


NOTE_17_PRO = [
    {"brand": "Redmi", "model": "Note 17 Pro 5G", "variant": "8GB/128GB", "price_inr": 40999},
    {"brand": "Redmi", "model": "Note 17 Pro 5G", "variant": "8GB/256GB", "price_inr": 43999},
]


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    monkeypatch.setattr(conversation_manager, "_conversations", {})
    # No real catalogue lookups in tests.
    monkeypatch.setattr(sales_agent, "variants_of_model", lambda brand, model: [])


@pytest.mark.parametrize("message, expected", [
    ("Hi", True),
    ("hello sir", True),
    ("Namaskaram andi 🙏", True),
    ("good morning", True),
    ("hii arudra mobiles", True),
    ("hi samsung phone kavali", False),
    ("hi 20k phone", False),
    ("good", False),
    ("good phone kavali", False),
    ("ok", False),
    ("price entha", False),
])
def test_is_greeting(message, expected):
    assert sales_agent.is_greeting(message) is expected


@pytest.mark.asyncio
async def test_greeting_skips_ai_and_search(monkeypatch):
    async def must_not_run(**kwargs):
        raise AssertionError("AI or catalogue called for a greeting")

    monkeypatch.setattr(sales_agent, "analyze_sales_conversation", must_not_run)
    monkeypatch.setattr(sales_agent, "build_catalogue_context", must_not_run)

    result = await sales_agent.handle_message("c1", "Hi")

    assert result["intent"] == "greeting"
    assert "ye brand mobile purchase cheyalanukuntunnaru" in result["reply"]
    assert result["lead_score"] == 0


def test_greeting_uses_known_name():
    assert sales_agent.greeting_reply({"customer_name": "Ravi"}).startswith(
        "Namaskaram Ravi garu!"
    )


@pytest.mark.asyncio
async def test_greeting_mid_conversation_goes_to_ai(monkeypatch):
    called = []

    async def analysis(**kwargs):
        called.append(kwargs)
        raise RuntimeError("stop here")

    async def catalogue(**kwargs):
        return ""

    monkeypatch.setattr(sales_agent, "analyze_sales_conversation", analysis)
    monkeypatch.setattr(sales_agent, "build_catalogue_context", catalogue)
    conversation_manager.get_conversation("c1")["profile"]["brand"] = "Samsung"

    with pytest.raises(RuntimeError):
        await sales_agent.handle_message("c1", "hi")

    assert called


@pytest.mark.parametrize("profile, expected", [
    ({}, "ask_brand"),
    ({"brand": "Samsung"}, "ask_model"),
    ({"model": "Galaxy S25 FE"}, "ask_variant"),
    ({"brand": "Samsung", "model": "S25 FE", "storage": "8GB/256GB"}, "ask_timeline_and_budget"),
    ({"model": "S25 FE", "storage": "256GB", "purchase_timeline": "today"}, "ask_timeline_and_budget"),
    ({"model": "S25 FE", "storage": "256GB", "purchase_timeline": "today",
      "budget_max_inr": 66000}, "ask_payment"),
    ({"model": "S25 FE", "storage": "256GB", "purchase_timeline": "just_enquiry",
      "budget_max_inr": 66000}, "close_enquiry"),
    ({"model": "S25 FE", "storage": "256GB", "purchase_timeline": "this_week",
      "budget_max_inr": 66000, "payment_method": "cash"}, "close_thank_you"),
])
def test_next_step(profile, expected):
    assert next_step(profile) == expected


@pytest.mark.parametrize("value, expected", [
    ("today", "today"),
    ("eeroju", "today"),
    ("repu", "tomorrow"),
    ("this_week", "this_week"),
    ("ee week lo", "this_week"),
    ("2026-12-28", "date"),
    ("just_enquiry", "just_enquiry"),
    ("just checking", "just_enquiry"),
    ("next month", "this_month"),
    ("", None),
    ("sometime", "unknown"),
])
def test_timeline_bucket(value, expected):
    assert timeline_bucket(value) == expected


def test_score_follows_the_buying_flow():
    full = {
        "brand": "Samsung", "model": "S25 FE", "storage": "8GB/256GB",
        "budget_max_inr": 66000, "purchase_timeline": "today",
        "payment_method": "cash",
    }
    signals = BuyingSignals(transaction_readiness=1, engagement=1)

    assert calculate_lead_score({})["score"] == 0
    assert calculate_lead_score({"brand": "Samsung"})["level"] == "cold"
    assert calculate_lead_score(full, signals) == {
        "score": 100,
        "level": "high",
        "signal_breakdown": {
            "brand": 10, "model": 15, "variant": 10, "budget": 10,
            "timeline": 25, "payment": 15,
            "transaction_readiness": 10, "engagement": 5,
        },
    }


def test_just_enquiry_scores_lower_than_buying_today():
    base = {"brand": "Samsung", "model": "S25 FE", "storage": "256GB",
            "budget_max_inr": 66000}

    enquiry = calculate_lead_score({**base, "purchase_timeline": "just_enquiry"})
    today = calculate_lead_score({**base, "purchase_timeline": "today"})

    assert enquiry["level"] == "warm"
    assert today["level"] == "hot"
    assert today["score"] > enquiry["score"]


@pytest.mark.parametrize("message, expected", [
    ("cash", False),
    ("eeroju konali, budget 66k", False),
    ("repu vastha", False),
    ("phonepe tho pay chesta", False),
    ("8/256", True),
    ("S25 FE price entha", True),
    ("cash, emi undha?", True),
    ("samsung 20k lo", True),
    ("ee week lo 25k phone", True),
])
def test_needs_catalogue(message, expected):
    assert sales_agent.needs_catalogue(message, sales_agent.message_hints(message)) is expected


@pytest.mark.asyncio
async def test_flow_answer_skips_search_once_product_chosen(monkeypatch):
    searched, given = [], []

    async def catalogue(**kwargs):
        searched.append(kwargs)
        return "CATALOGUE MATCHES"

    async def analysis(**kwargs):
        given.append(kwargs["business_context"])
        raise RuntimeError("stop")

    monkeypatch.setattr(sales_agent, "build_catalogue_context", catalogue)
    monkeypatch.setattr(sales_agent, "analyze_sales_conversation", analysis)
    conversation_manager.get_conversation("c1")["profile"].update(
        {"brand": "Samsung", "model": "S25 FE", "storage": "8GB/256GB"}
    )

    with pytest.raises(RuntimeError):
        await sales_agent.handle_message("c1", "cash")

    assert searched == []
    assert given == [sales_agent.FLOW_ONLY_CONTEXT]



class Analysis:
    """Captures what the AI was given and returns a fixed analysis."""

    def __init__(self, profile_update=None, ends_conversation=False):
        self.calls = []
        self.profile_update = profile_update or {}
        self.ends_conversation = ends_conversation

    async def __call__(self, **kwargs):
        from app.chains.intent_chain import SalesAnalysis

        self.calls.append(kwargs)
        return SalesAnalysis(
            intent="purchase", business_scope="in_scope", reply="ok",
            profile_update=self.profile_update,
            ends_conversation=self.ends_conversation,
        )


def _ready_to_close(conversation):
    conversation["profile"].update({
        "brand": "Redmi", "model": "Note 17 Pro Max", "storage": "8GB/256GB",
        "purchase_timeline": "today", "budget_max_inr": 60000,
    })
    conversation["latest_intent"] = "product_enquiry"


async def _no_search(**kwargs):
    return "CATALOGUE"


@pytest.mark.asyncio
async def test_thank_you_is_sent_once_then_after_close(monkeypatch):
    conversation = conversation_manager.get_conversation("c1")
    _ready_to_close(conversation)
    ai = Analysis(profile_update={"payment_method": "cash"})
    monkeypatch.setattr(sales_agent, "analyze_sales_conversation", ai)
    monkeypatch.setattr(sales_agent, "build_catalogue_context", _no_search)

    await sales_agent.handle_message("c1", "cash")
    assert ai.calls[-1]["customer_context"]["next_step"] == "close_thank_you"
    assert conversation["profile"]["flow_closed"] is True

    ai.profile_update = {}
    await sales_agent.handle_message("c1", "Hi")

    # Returning "Hi" goes to the AI with history, never the thank-you again.
    assert ai.calls[-1]["customer_context"]["next_step"] == "after_close"
    assert ai.calls[-1]["customer_context"]["preferences"]["model"] == "Note 17 Pro Max"
    assert ai.calls[-1]["customer_context"]["customer_greeted"] is True


@pytest.mark.asyncio
async def test_ok_after_close_is_not_a_greeting(monkeypatch):
    conversation = conversation_manager.get_conversation("c1")
    _ready_to_close(conversation)
    conversation["profile"].update({"payment_method": "cash", "flow_closed": True})
    ai = Analysis()
    monkeypatch.setattr(sales_agent, "analyze_sales_conversation", ai)
    monkeypatch.setattr(sales_agent, "build_catalogue_context", _no_search)

    await sales_agent.handle_message("c1", "Ha okay")

    context = ai.calls[-1]["customer_context"]
    assert context["next_step"] == "after_close"
    assert context["customer_greeted"] is False


def test_just_enquiry_closes_without_budget():
    profile = {"brand": "Samsung", "model": "S25 FE", "storage": "8GB/128GB",
               "purchase_timeline": "just_enquiry"}
    assert next_step(profile) == "close_enquiry"


@pytest.mark.asyncio
async def test_phone_named_after_close_is_a_new_enquiry(monkeypatch):
    conversation = conversation_manager.get_conversation("c1")
    _ready_to_close(conversation)
    conversation["profile"].update({"payment_method": "cash", "flow_closed": True})
    ai = Analysis()
    monkeypatch.setattr(sales_agent, "analyze_sales_conversation", ai)
    monkeypatch.setattr(sales_agent, "build_catalogue_context", _no_search)

    await sales_agent.handle_message("c1", "Samsung S25 FE 5G kavali?")

    assert ai.calls[-1]["customer_context"]["next_step"] == "new_enquiry"


@pytest.mark.asyncio
async def test_new_product_after_close_restarts_the_flow(monkeypatch):
    conversation = conversation_manager.get_conversation("c1")
    _ready_to_close(conversation)
    conversation["profile"].update({"payment_method": "cash", "flow_closed": True})
    ai = Analysis(profile_update={"brand": "realme", "model": "16 Pro+ 5G"})
    monkeypatch.setattr(sales_agent, "analyze_sales_conversation", ai)
    monkeypatch.setattr(sales_agent, "build_catalogue_context", _no_search)

    await sales_agent.handle_message("c1", "realme 16 pro+ chupinchandi")

    profile = conversation["profile"]
    assert "flow_closed" not in profile
    assert "storage" not in profile
    assert next_step(profile) == "ask_variant"


@pytest.mark.asyncio
async def test_ai_thank_you_ends_the_chat_even_if_a_step_was_missed(monkeypatch):
    # The real 26 Dec chat: the variant was picked by price ("41k dhi"),
    # never saved, yet the AI sent the thank-you after "Cash ey".
    conversation = conversation_manager.get_conversation("c1")
    conversation["profile"].update({"brand": "Redmi", "model": "Redmi Note 17 Pro 5G"})
    ai = Analysis(profile_update={"payment_method": "cash"}, ends_conversation=True)
    monkeypatch.setattr(sales_agent, "analyze_sales_conversation", ai)
    monkeypatch.setattr(sales_agent, "build_catalogue_context", _no_search)

    result = await sales_agent.handle_message("c1", "Cash ey")

    assert result["flow_closed_now"] is True
    assert conversation["profile"]["flow_closed"] is True

    # The "Ok" sign-off after that is not a second ending.
    ai.profile_update = {}
    result = await sales_agent.handle_message("c1", "Ok")
    assert result["next_step"] == "after_close"
    assert result["flow_closed_now"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("given, saved", [
    ("41k dhi", None),
    ("8GB + 128GB", "8GB/128GB"),
])
async def test_only_a_real_variant_is_saved(monkeypatch, given, saved):
    conversation = conversation_manager.get_conversation("c1")
    conversation["profile"].update({"brand": "Redmi", "model": "Note 17 Pro"})
    ai = Analysis(profile_update={"storage": given})
    monkeypatch.setattr(sales_agent, "analyze_sales_conversation", ai)
    monkeypatch.setattr(sales_agent, "build_catalogue_context", _no_search)

    await sales_agent.handle_message("c1", "41k dhi kavali")

    assert conversation["profile"].get("storage") == saved


@pytest.mark.asyncio
@pytest.mark.parametrize("message, ai_storage, saved", [
    # The real chat: "41k" is the ₹40,999 variant, whatever the AI said.
    ("41k dhi kavali", "8GB/256GB", "8GB/128GB"),
    ("44000 dhi", None, "8GB/256GB"),
    # No variant near ₹50k: the AI's answer stands.
    ("50k budget", "8GB/256GB", "8GB/256GB"),
])
async def test_variant_picked_by_price(monkeypatch, message, ai_storage, saved):
    conversation = conversation_manager.get_conversation("c1")
    conversation["profile"].update({"brand": "Redmi", "model": "Note 17 Pro 5G"})
    monkeypatch.setattr(sales_agent, "variants_of_model", lambda brand, model: NOTE_17_PRO)
    ai = Analysis(profile_update={"storage": ai_storage} if ai_storage else {})
    monkeypatch.setattr(sales_agent, "analyze_sales_conversation", ai)
    monkeypatch.setattr(sales_agent, "build_catalogue_context", _no_search)

    await sales_agent.handle_message("c1", message)

    assert conversation["profile"].get("storage") == saved


@pytest.mark.asyncio
async def test_ai_is_told_the_variant_picked_by_price(monkeypatch):
    conversation = conversation_manager.get_conversation("c1")
    conversation["profile"].update({"brand": "Redmi", "model": "Note 17 Pro 5G"})
    monkeypatch.setattr(sales_agent, "variants_of_model", lambda brand, model: NOTE_17_PRO)
    ai = Analysis()
    monkeypatch.setattr(sales_agent, "analyze_sales_conversation", ai)
    monkeypatch.setattr(sales_agent, "build_catalogue_context", _no_search)

    await sales_agent.handle_message("c1", "41k dhi kavali")

    context = ai.calls[-1]["customer_context"]
    assert context["preferences"]["storage"] == "8GB/128GB"
    assert context["next_step"] == "ask_timeline_and_budget"


@pytest.mark.asyncio
async def test_chat_going_on_is_not_an_ending(monkeypatch):
    conversation = conversation_manager.get_conversation("c1")
    conversation["profile"].update({"brand": "Redmi", "model": "Note 17 Pro"})
    ai = Analysis(ends_conversation=False)
    monkeypatch.setattr(sales_agent, "analyze_sales_conversation", ai)
    monkeypatch.setattr(sales_agent, "build_catalogue_context", _no_search)

    result = await sales_agent.handle_message("c1", "price entha?")

    assert result["flow_closed_now"] is False


@pytest.mark.asyncio
async def test_no_ending_without_a_phone_discussed(monkeypatch):
    ai = Analysis(ends_conversation=True)
    monkeypatch.setattr(sales_agent, "analyze_sales_conversation", ai)
    monkeypatch.setattr(sales_agent, "build_catalogue_context", _no_search)
    conversation_manager.get_conversation("c1")["latest_intent"] = "greeting"

    result = await sales_agent.handle_message("c1", "ok bye")

    assert result["flow_closed_now"] is False


@pytest.mark.asyncio
async def test_returning_customer_greeting_goes_to_ai(monkeypatch):
    conversation = conversation_manager.get_conversation("c1")
    conversation["latest_intent"] = "greeting"
    ai = Analysis()
    monkeypatch.setattr(sales_agent, "analyze_sales_conversation", ai)
    monkeypatch.setattr(sales_agent, "build_catalogue_context", _no_search)

    result = await sales_agent.handle_message("c1", "hello")

    assert ai.calls and result["reply"] == "ok"


@pytest.mark.parametrize("message, expected", [
    ("8/256 adhe kavali", "8GB/256GB"),
    ("3+64", "3GB/64GB"),
    ("8 gb / 256 gb", "8GB/256GB"),
    ("256gb", "256GB"),
    ("1tb kavali", "1TB"),
    ("budget 20k", None),
    ("S25 FE", None),
])
def test_variant_from_message(message, expected):
    assert sales_agent.variant_from_message(message) == expected


def test_variant_answer_moves_straight_to_thank_you_when_rest_known():
    profile = {"brand": "realme", "model": "16 Pro+ 5G", "purchase_timeline": "today",
               "budget_max_inr": 60000, "payment_method": "cash"}
    hints = sales_agent.message_hints("8/256 adhe kavali")

    assert next_step({**profile, **hints}) == "close_thank_you"


def test_same_search_text_reuses_the_embedding(monkeypatch):
    from app.services import embedding_service

    calls = []

    def fake_embedding(text):
        calls.append(text)
        return [0.1, 0.2]

    embedding_service._cached_query_embedding.cache_clear()
    monkeypatch.setattr(embedding_service, "generate_embedding", fake_embedding)

    first = embedding_service.embed_query("Redmi Note 17 Pro")
    second = embedding_service.embed_query("  redmi   note 17 pro ")

    assert first == second == [0.1, 0.2]
    assert len(calls) == 1
    embedding_service._cached_query_embedding.cache_clear()
