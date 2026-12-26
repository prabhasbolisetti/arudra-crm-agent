from datetime import datetime, timedelta, timezone

from app.api.whatsapp_webhook import message_text_and_button
from app.services import offers_consent as oc


def test_should_ask_rules():
    now = datetime.now(timezone.utc)
    assert oc.should_ask({"offers_opt_in": None, "offers_asked_at": None})
    assert not oc.should_ask({"offers_opt_in": True})
    assert not oc.should_ask({"offers_opt_in": False})
    assert not oc.should_ask({"offers_opt_in": None, "offers_asked_at": (now - timedelta(days=2)).isoformat()})
    assert oc.should_ask({"offers_opt_in": None, "offers_asked_at": (now - timedelta(days=8)).isoformat()})
    assert not oc.should_ask(None)


def test_choice_of():
    assert oc.choice_of({"button_id": "offers_yes", "body": "Haa"}) == "offers_yes"
    assert oc.choice_of({"button_id": "offers_no", "body": "Vaddu"}) == "offers_no"
    assert oc.choice_of({"body": "STOP"}) == "offers_stop"
    assert oc.choice_of({"body": "offers vaddu!"}) == "offers_stop"
    assert oc.choice_of({"body": "stop chesi S25 chupinchu"}) is None
    assert oc.choice_of({"body": "vaddu"}) is None
    assert oc.choice_of({"button_id": "other", "body": "hi"}) is None


def test_question_and_body_limit():
    assert "Arudra Mobiles" in oc.question({})
    assert "mee Redmi A5 ki" in oc.question({"brand": "Redmi", "model": "A5"})
    # The brand is not repeated when the model already starts with it.
    assert "mee Redmi Note 17 Pro 5G ki" in oc.question(
        {"brand": "Redmi", "model": "Redmi Note 17 Pro 5G"}
    )
    assert "mee phone ki" in oc.question({})
    body = oc.with_question("x" * 2000, {})
    assert len(body) <= oc.BODY_LIMIT and body.endswith("pampamantara?")


def test_button_titles_fit_whatsapp_limit():
    assert all(len(b["title"]) <= 20 for b in oc.buttons())


def test_webhook_message_parsing():
    assert message_text_and_button({"type": "text", "text": {"body": " hi "}}) == ("hi", None)
    tap = {"type": "interactive", "interactive": {"type": "button_reply",
           "button_reply": {"id": "offers_yes", "title": "Haa, cheppandi 👍"}}}
    assert message_text_and_button(tap) == ("Haa, cheppandi 👍", "offers_yes")
    template = {"type": "button", "button": {"payload": "offers_stop", "text": "Stop offers"}}
    assert message_text_and_button(template) == ("Stop offers", "offers_stop")
    assert message_text_and_button({"type": "image"}) == (None, None)
