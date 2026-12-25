"""The cost of a call is set aside before it is made, so nothing is spent out of sight."""

import asyncio
from decimal import Decimal

import pytest
from sqlalchemy import select

from invoice_api.config import settings
from invoice_api.main import app
from invoice_api.models import LlmCall
from invoice_api.routers import extraction as extraction_router
from invoice_api.services.concurrency import model_calls_per_user
from invoice_api.services.extraction import (
    MAX_OUTPUT_ATTEMPTS,
    SYSTEM_PROMPT,
    Attempt,
    AttemptOutcome,
    ExtractionTimeout,
    get_extractor,
    most_input_tokens,
)
from invoice_api.services.llm_usage import record_attempts, reserve_cost
from invoice_api.services.usage_limits import UsageLimitExceeded
from tests.conftest import user_id_of
from tests.test_concurrency import GatedExtractor
from tests.test_extract_endpoint import TEXT, URL, FakeExtractor, succeed


async def calls(db):
    return (await db.scalars(select(LlmCall).order_by(LlmCall.id))).all()


@pytest.fixture
async def user_id(client, headers_a):
    return await user_id_of(client, headers_a)


@pytest.fixture
def prices(monkeypatch):
    monkeypatch.setattr(settings, "LLM_INPUT_PRICE_PER_MTOK", Decimal("0.10"))
    monkeypatch.setattr(settings, "LLM_OUTPUT_PRICE_PER_MTOK", Decimal("0.50"))


# --- how much -----------------------------------------------------------------------------


def test_the_estimate_grows_with_the_text_and_with_the_pages():
    fixed = most_input_tokens()

    assert fixed > len(SYSTEM_PROMPT) // 2
    assert most_input_tokens(chars=1000) == fixed + 500
    assert most_input_tokens(pages=2) == fixed + 2 * 4568


async def test_what_is_set_aside_covers_every_attempt(db, user_id, prices):
    reservation = await reserve_cost(db, user_id, model="m", chars=1000)

    (row,) = await calls(db)
    most = (
        most_input_tokens(chars=1000) * settings.LLM_INPUT_PRICE_PER_MTOK
        + settings.LLM_MAX_OUTPUT_TOKENS * settings.LLM_OUTPUT_PRICE_PER_MTOK
    ) / 1_000_000
    assert row.id == reservation.call_id
    assert row.outcome == AttemptOutcome.UNFINISHED
    assert float(row.cost_usd) == pytest.approx(float(most * MAX_OUTPUT_ATTEMPTS), abs=1e-7)


async def test_a_spent_budget_sets_nothing_aside(db, user_id, monkeypatch):
    monkeypatch.setattr(settings, "USER_DAILY_BUDGET_USD", Decimal(0))

    with pytest.raises(UsageLimitExceeded):
        await reserve_cost(db, user_id, model="m")

    await db.rollback()
    assert await calls(db) == []


async def test_the_result_takes_the_place_of_the_reservation(db, user_id, prices):
    reservation = await reserve_cost(db, user_id, model="m")

    await record_attempts(
        db,
        user_id,
        [Attempt(AttemptOutcome.OK, 1000, 100)],
        model="m",
        reservation=reservation,
    )

    (row,) = await calls(db)
    assert (row.outcome, row.cost_usd) == (AttemptOutcome.OK, Decimal("0.00015000"))


async def test_a_call_that_timed_out_counts_for_the_most_it_can_have_cost(
    db, user_id, prices, monkeypatch
):
    """The provider may charge it and says nothing: counting zero would hide the spending."""
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 2)
    reservation = await reserve_cost(db, user_id, model="m")

    (row,) = await record_attempts(
        db, user_id, [Attempt(AttemptOutcome.TIMEOUT)], model="m", reservation=reservation
    )

    assert row.cost_usd == reservation.cost_per_try("m") * 3 > 0


@pytest.mark.parametrize(("seconds", "timed_out"), [(29, 0), (31, 1), (65, 2), (900, 2)])
async def test_the_tries_of_the_sdk_that_timed_out_count_even_if_a_later_one_answers(
    db, user_id, prices, monkeypatch, seconds, timed_out
):
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 2)
    monkeypatch.setattr(settings, "LLM_TIMEOUT_SECONDS", 30.0)
    reservation = await reserve_cost(db, user_id, model="m")
    most = reservation.cost_per_try("m")
    waited = seconds * 1000
    attempts = [
        Attempt(AttemptOutcome.OK, 1000, 100, latency_ms=waited),
        Attempt(AttemptOutcome.API_ERROR, 0, 0, latency_ms=waited),
    ]

    answered, failed = await record_attempts(
        db, user_id, attempts, model="m", reservation=reservation
    )

    assert answered.cost_usd == Decimal("0.00015") + most * timed_out
    assert failed.cost_usd == most * timed_out


async def test_the_fallback_model_is_set_aside_and_charged_at_its_own_prices(
    db, user_id, prices, monkeypatch
):
    monkeypatch.setattr(settings, "LLM_FALLBACK_MODEL", "big")
    monkeypatch.setattr(settings, "LLM_FALLBACK_INPUT_PRICE_PER_MTOK", Decimal(2))
    monkeypatch.setattr(settings, "LLM_FALLBACK_OUTPUT_PRICE_PER_MTOK", Decimal(10))
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 0)

    reservation = await reserve_cost(db, user_id, model="m")
    (row,) = await calls(db)
    small, big = reservation.cost_per_try("m"), reservation.cost_per_try("big")
    assert row.cost_usd == small + big * (MAX_OUTPUT_ATTEMPTS - 1) and big == small * 20

    attempts = [
        Attempt(AttemptOutcome.INVALID_OUTPUT, 1000, 100, model="m"),
        Attempt(AttemptOutcome.TIMEOUT, model="big"),
    ]
    stored = await record_attempts(db, user_id, attempts, model="m", reservation=reservation)

    assert [c.cost_usd for c in stored] == [Decimal("0.00015"), big]


# --- through the API ----------------------------------------------------------------------


async def send(client, headers, text=TEXT):
    return await client.post(URL, json={"text": text}, headers=headers)


async def test_extractions_at_the_same_time_see_each_other_s_cost(
    client, db, headers_a, monkeypatch
):
    monkeypatch.setattr(settings, "USER_DAILY_BUDGET_USD", Decimal("0.00000001"))
    extractor = GatedExtractor(succeed())
    app.dependency_overrides[get_extractor] = lambda: extractor
    first = asyncio.create_task(send(client, headers_a))
    await asyncio.wait_for(extractor.entered.wait(), 10)

    second = await send(client, headers_a, f"{TEXT} second")
    extractor.gate.set()

    assert second.status_code == 429
    assert second.json()["code"] == "daily_budget_reached"
    assert (await first).status_code == 201
    assert len(extractor.calls) == 1
    assert [c.outcome for c in await calls(db)] == [AttemptOutcome.OK]


async def test_a_result_that_cannot_be_recorded_still_counts(
    client, db, headers_a, monkeypatch
):
    async def unreachable(*args, **kwargs):
        raise ConnectionError("the database went away")

    monkeypatch.setattr(extraction_router, "record_attempts", unreachable)
    app.dependency_overrides[get_extractor] = lambda: FakeExtractor(succeed())

    with pytest.raises(ConnectionError):
        await send(client, headers_a)

    (row,) = await calls(db)
    assert row.outcome == AttemptOutcome.UNFINISHED and row.cost_usd > 0


async def test_a_timeout_leaves_its_cost_and_no_reservation(client, db, headers_a):
    slow = ExtractionTimeout("slow", [Attempt(AttemptOutcome.TIMEOUT, latency_ms=30_000)])
    app.dependency_overrides[get_extractor] = lambda: FakeExtractor(slow)

    response = await send(client, headers_a)

    assert response.status_code == 504
    (row,) = await calls(db)
    assert row.outcome == AttemptOutcome.TIMEOUT and row.cost_usd > 0


# --- one user cannot take every turn ------------------------------------------------------


@pytest.fixture
def one_call_per_user(monkeypatch):
    monkeypatch.setattr(settings, "LLM_MAX_CONCURRENT_CALLS_PER_USER", 1)
    model_calls_per_user.cache_clear()
    yield
    model_calls_per_user.cache_clear()


async def test_the_calls_of_one_user_at_once_are_limited_and_the_others_go_on(
    client, headers_a, headers_b, one_call_per_user
):
    extractor = GatedExtractor(succeed())
    app.dependency_overrides[get_extractor] = lambda: extractor
    first = asyncio.create_task(send(client, headers_a))
    await asyncio.wait_for(extractor.entered.wait(), 10)

    refused = await send(client, headers_a, f"{TEXT} second")
    app.dependency_overrides[get_extractor] = lambda: FakeExtractor(succeed())
    other = await send(client, headers_b)
    extractor.gate.set()

    assert refused.status_code == 429
    assert refused.json()["code"] == "too_many_extractions"
    assert refused.headers["Retry-After"] == "5"
    assert other.status_code == 201
    assert (await first).status_code == 201
    # Its turn is free again: the model is asked, and this invoice is already stored.
    assert (await send(client, headers_a, f"{TEXT} third")).status_code == 409
