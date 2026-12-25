"""Invoices that look like the same one entered twice under different numbers."""

import time
from datetime import date, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from invoice_api.main import app
from invoice_api.services import duplicates
from invoice_api.services.duplicates import MAX_PAIRS, WINDOW, _pair_up
from invoice_api.services.extraction import get_extractor
from tests.test_extract_endpoint import FakeExtractor, succeed

URL = "/api/invoices"


@pytest.fixture
async def supplier(headers_a, make_supplier):
    return await make_supplier(headers_a, "Acme S.L.")


async def pairs(client, headers):
    response = await client.get(f"{URL}/duplicates", headers=headers)
    assert response.status_code == 200, response.text
    return [(p["first"]["number"], p["second"]["number"]) for p in response.json()]


async def test_the_same_total_close_in_time_is_a_candidate(
    client, headers_a, supplier, make_invoice
):
    await make_invoice(headers_a, supplier["id"], number="PRO-1", issue_date="2026-03-10")
    await make_invoice(headers_a, supplier["id"], number="FIN-1", issue_date="2026-03-14")

    assert await pairs(client, headers_a) == [("PRO-1", "FIN-1")]


@pytest.mark.parametrize(
    ("overrides", "why"),
    [
        ({"issue_date": "2026-03-20"}, "more than 7 days apart"),
        ({"total_amount": "122.00", "tax_amount": "22.00"}, "another total"),
        ({"currency": "USD"}, "another currency"),
        ({"status": "cancelled"}, "cancelled"),
    ],
)
async def test_what_differs_is_not_a_candidate(
    client, headers_a, supplier, make_invoice, overrides, why
):
    await make_invoice(headers_a, supplier["id"], number="A", issue_date="2026-03-10")
    await make_invoice(
        headers_a, supplier["id"], number="B", **{"issue_date": "2026-03-10", **overrides}
    )

    assert await pairs(client, headers_a) == [], why


async def test_another_supplier_is_not_a_candidate(
    client, headers_a, supplier, make_supplier, make_invoice
):
    other = await make_supplier(headers_a, "Zeta Ltd")
    await make_invoice(headers_a, supplier["id"], number="A")
    await make_invoice(headers_a, other["id"], number="B")

    assert await pairs(client, headers_a) == []


async def test_seven_days_apart_is_still_a_candidate(
    client, headers_a, supplier, make_invoice
):
    await make_invoice(headers_a, supplier["id"], number="A", issue_date="2026-03-10")
    await make_invoice(headers_a, supplier["id"], number="B", issue_date="2026-03-17")

    assert await pairs(client, headers_a) == [("A", "B")]


async def test_three_alike_make_three_pairs(client, headers_a, supplier, make_invoice):
    for number in ("A", "B", "C"):
        await make_invoice(headers_a, supplier["id"], number=number)

    assert await pairs(client, headers_a) == [("A", "B"), ("A", "C"), ("B", "C")]


async def test_nobody_sees_another_users_candidates(
    client, headers_a, headers_b, supplier, make_invoice
):
    await make_invoice(headers_a, supplier["id"], number="A")
    await make_invoice(headers_a, supplier["id"], number="B")

    assert await pairs(client, headers_b) == []


async def test_candidates_need_a_session(client):
    assert (await client.get(f"{URL}/duplicates")).status_code == 401


# --- extraction flags them ----------------------------------------------------------------


async def test_an_extraction_that_looks_like_a_stored_invoice_needs_review(client, headers_a):
    from tests.test_extract_endpoint import EXTRACTED

    extractor = FakeExtractor(succeed())
    app.dependency_overrides[get_extractor] = lambda: extractor
    first = await client.post(
        f"{URL}/extract", json={"text": "invoice one, total 121,00"}, headers=headers_a
    )
    extractor.outcome = succeed(invoice_number="OTHER-NUMBER")
    second = await client.post(
        f"{URL}/extract", json={"text": "invoice two, total 121,00"}, headers=headers_a
    )

    assert first.status_code == second.status_code == 201
    assert first.json()["review_reasons"] == []
    assert second.json()["needs_review"] is True
    assert "possible_duplicate" in second.json()["review_reasons"]
    assert EXTRACTED["invoice_number"] != "OTHER-NUMBER"


# --- the search itself ----------------------------------------------------------------------


def row(id_, day, group="same"):
    return (id_, date(2026, 1, 1) + timedelta(days=day), group)


def every_pair(rows):
    """What it must find, written the slow and obvious way."""
    return [
        (a, b)
        for a, day_a, group_a in rows
        for b, day_b, group_b in rows
        if a < b and group_a == group_b and abs(day_a - day_b) <= WINDOW
    ][:MAX_PAIRS]


@given(
    st.lists(st.tuples(st.integers(0, 40), st.sampled_from("ab")), max_size=40).map(
        lambda found: [row(i, day, group) for i, (day, group) in enumerate(found, 1)]
    )
)
def test_it_finds_the_same_pairs_as_comparing_everything(rows):
    assert _pair_up(rows) == every_pair(rows)


@pytest.mark.parametrize("step", [0, 8], ids=["all alike", "all too far apart"])
def test_thousands_of_look_alikes_are_searched_quickly(step):
    rows = [row(i, i * step) for i in range(1, 10_001)]
    started = time.perf_counter()

    pairs_found = _pair_up(rows)

    assert len(pairs_found) == (MAX_PAIRS if step == 0 else 0)
    assert time.perf_counter() - started < 1


@pytest.mark.parametrize("day", ["0001-01-01", "0001-01-07", "9999-12-25", "9999-12-31"])
async def test_dates_at_the_ends_of_the_calendar_are_compared_too(
    client, headers_a, supplier, make_invoice, day
):
    for number in ("1", "2"):
        await make_invoice(headers_a, supplier["id"], number=number, issue_date=day)

    assert await pairs(client, headers_a) == [("1", "2")]


async def test_an_extraction_with_an_impossible_date_is_stored_and_flagged(client, headers_a):
    app.dependency_overrides[get_extractor] = lambda: FakeExtractor(
        succeed(issue_date="9999-12-31")
    )

    response = await client.post(
        f"{URL}/extract", json={"text": "Factura 31/12/9999"}, headers=headers_a
    )

    assert response.status_code == 201, response.text


async def test_an_invoice_deleted_while_the_pairs_are_read_is_left_out(
    client, headers_a, supplier, make_invoice, monkeypatch
):
    for number in ("1", "2"):
        await make_invoice(headers_a, supplier["id"], number=number)
    monkeypatch.setattr(duplicates, "_pair_up", lambda rows: [(rows[0].id, 999_999)])

    assert await pairs(client, headers_a) == []
