import asyncio

import pytest

from app.chains import intent_chain
from app.chains.intent_chain import SalesAnalysis
from app.config import settings


pytestmark = pytest.mark.asyncio


def _analysis(reply: str) -> SalesAnalysis:
    return SalesAnalysis.model_validate(
        {
            "intent": "greeting",
            "business_scope": "in_scope",
            "reply": reply,
            "profile_update": {},
            "buying_signals": {},
            "next_best_action": "",
        }
    )


@pytest.fixture(autouse=True)
def fast_hedge(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_HEDGE_AFTER_SECONDS", 0.05)


def _fake_calls(monkeypatch, behaviours):
    """Each Gemini call takes the next behaviour: (delay, reply or error)."""

    calls = []

    async def fake(messages):
        delay, outcome = behaviours[len(calls)]
        calls.append(outcome)
        await asyncio.sleep(delay)
        if isinstance(outcome, Exception):
            raise outcome
        return _analysis(outcome)

    monkeypatch.setattr(intent_chain, "_call_gemini", fake)
    return calls


async def test_fast_answer_makes_one_call(monkeypatch):
    calls = _fake_calls(monkeypatch, [(0, "first")])

    result = await intent_chain._call_gemini_hedged([])

    assert result.reply == "first"
    assert len(calls) == 1


async def test_slow_answer_is_beaten_by_second_call(monkeypatch):
    calls = _fake_calls(monkeypatch, [(5, "slow"), (0, "second")])

    result = await asyncio.wait_for(intent_chain._call_gemini_hedged([]), 1)

    assert result.reply == "second"
    assert len(calls) == 2


async def test_quick_failure_retries_at_once(monkeypatch):
    calls = _fake_calls(
        monkeypatch, [(0, RuntimeError("503")), (0, "second")]
    )

    result = await intent_chain._call_gemini_hedged([])

    assert result.reply == "second"
    assert len(calls) == 2


async def test_both_calls_failing_raises(monkeypatch):
    _fake_calls(
        monkeypatch,
        [(0, RuntimeError("first")), (0, RuntimeError("second"))],
    )

    with pytest.raises(RuntimeError):
        await intent_chain._call_gemini_hedged([])


@pytest.mark.asyncio
async def test_rate_limit_is_not_hedged(monkeypatch):
    calls = []

    async def fake(messages):
        calls.append(1)
        raise RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded")

    monkeypatch.setattr(intent_chain, "_call_gemini", fake)

    with pytest.raises(RuntimeError):
        await intent_chain._call_gemini_hedged([])

    # A second call would only burn more quota.
    assert len(calls) == 1
