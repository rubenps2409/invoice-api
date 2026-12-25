"""Invoices that look like the same one entered twice under different numbers."""

import pytest

from invoice_api.main import app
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
