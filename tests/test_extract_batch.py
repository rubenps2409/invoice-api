"""Several texts in one request: one result per text, failures do not stop the rest."""

import pytest
from sqlalchemy import select

from invoice_api.config import settings
from invoice_api.main import app
from invoice_api.models import Invoice, LlmCall
from invoice_api.services.extraction import ExtractionTimeout, get_extractor
from tests.test_extract_endpoint import OK_ATTEMPT, FakeExtractor, succeed

URL = "/api/invoices/extract-batch"


class Sequence_(FakeExtractor):
    """Answers each call with the next scripted outcome."""

    def __init__(self, outcomes):
        super().__init__(None)
        self.outcomes = list(outcomes)

    async def extract(self, text, categories=()):
        self.calls.append((text, list(categories)))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.fixture
def use_sequence():
    def _use(*outcomes):
        extractor = Sequence_(outcomes)
        app.dependency_overrides[get_extractor] = lambda: extractor
        return extractor

    return _use


async def post(client, headers, *texts):
    return await client.post(URL, json={"texts": list(texts)}, headers=headers)


async def test_every_text_is_stored_and_reported_in_order(client, headers_a, use_sequence):
    use_sequence(
        succeed(invoice_number="B-1"),
        succeed(invoice_number="B-2"),
    )

    response = await post(client, headers_a, "one", "two")

    assert response.status_code == 200
    results = response.json()["results"]
    assert [r["index"] for r in results] == [0, 1]
    assert [r["status_code"] for r in results] == [201, 201]
    assert [r["invoice"]["number"] for r in results] == ["B-1", "B-2"]
    assert all(r["detail"] is None and r["replay"] is False for r in results)


async def test_a_failure_does_not_stop_the_others(client, db, headers_a, use_sequence):
    use_sequence(
        succeed(invoice_number="C-1"),
        ExtractionTimeout("too slow", [OK_ATTEMPT]),
        succeed(invoice_number="C-3"),
    )

    results = (await post(client, headers_a, "a", "b", "c")).json()["results"]

    assert [r["status_code"] for r in results] == [201, 504, 201]
    assert results[1]["invoice"] is None and results[1]["detail"]
    numbers = (await db.scalars(select(Invoice.number).order_by(Invoice.number))).all()
    assert numbers == ["C-1", "C-3"]
    assert len((await db.scalars(select(LlmCall))).all()) == 3  # the failed one is counted


async def test_a_repeated_text_is_replayed_and_a_duplicate_number_is_a_409(
    client, headers_a, use_sequence
):
    extractor = use_sequence(
        succeed(invoice_number="D-1"),
        succeed(invoice_number="D-1"),
    )

    results = (await post(client, headers_a, "same", "other", "same")).json()["results"]

    assert [r["status_code"] for r in results] == [201, 409, 200]
    assert results[2]["replay"] is True
    assert results[2]["invoice"]["id"] == results[0]["invoice"]["id"]
    assert len(extractor.calls) == 2  # the repeated text did not reach the model


async def test_the_daily_budget_stops_the_texts_after_it(
    client, headers_a, use_sequence, monkeypatch
):
    monkeypatch.setattr(settings, "USER_DAILY_BUDGET_USD", 0.0000001)
    use_sequence(succeed(invoice_number="E-1"))

    results = (await post(client, headers_a, "first", "second")).json()["results"]

    assert [r["status_code"] for r in results] == [201, 429]


@pytest.mark.parametrize(
    "body",
    [
        {"texts": []},
        {"texts": [""]},
        {"texts": ["   "]},
        {"texts": ["bad\x00text"]},
        {"texts": ["x"] * 100},
        {"text": "wrong key"},
        {"texts": ["ok"], "extra": 1},
    ],
)
async def test_invalid_batches_are_422_and_call_nothing(client, headers_a, use_sequence, body):
    extractor = use_sequence()

    response = await client.post(URL, json=body, headers=headers_a)

    assert response.status_code == 422
    assert extractor.calls == []


async def test_the_limit_is_the_configured_one(client, headers_a, use_sequence):
    use_sequence(*[succeed(invoice_number=f"F-{i}") for i in range(settings.MAX_BATCH_ITEMS)])

    ok = await post(client, headers_a, *[f"t{i}" for i in range(settings.MAX_BATCH_ITEMS)])
    too_many = await post(
        client, headers_a, *[f"u{i}" for i in range(settings.MAX_BATCH_ITEMS + 1)]
    )

    assert ok.status_code == 200
    assert too_many.status_code == 422


async def test_a_batch_needs_a_session(client):
    assert (await client.post(URL, json={"texts": ["x"]})).status_code == 401


async def test_the_invoices_belong_to_the_caller(client, headers_a, headers_b, use_sequence):
    use_sequence(succeed(invoice_number="G-1"))
    await post(client, headers_a, "mine")

    assert (await client.get("/api/invoices", headers=headers_b)).json() == []


async def test_every_text_of_a_batch_counts_against_the_minute_limit(
    client, headers_a, use_sequence, monkeypatch
):
    monkeypatch.setattr(settings, "EXTRACTIONS_PER_MINUTE_PER_USER", 3)
    use_sequence(*[succeed(invoice_number=f"R-{i}") for i in range(3)])

    results = (await post(client, headers_a, "a", "b", "c", "d", "e")).json()["results"]

    assert [r["status_code"] for r in results] == [201, 201, 201, 429, 429]
    assert "Too many extractions" in results[3]["detail"]


async def test_an_unexpected_failure_in_one_text_does_not_lose_the_others(
    client, headers_a, use_sequence
):
    use_sequence(
        succeed(invoice_number="Z-1"),
        RuntimeError("boom"),
        succeed(invoice_number="Z-3"),
    )

    results = (await post(client, headers_a, "a", "b", "c")).json()["results"]

    assert [r["status_code"] for r in results] == [201, 500, 201]
    assert "boom" not in str(results)
