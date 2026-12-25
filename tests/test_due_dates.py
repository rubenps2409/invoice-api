"""Due date, payment time and the overdue filter."""

from datetime import UTC, datetime, timedelta

import pytest

URL = "/api/invoices"


@pytest.fixture
async def supplier(headers_a, make_supplier):
    return await make_supplier(headers_a)


def days(offset: int) -> str:
    return (datetime.now(UTC).date() + timedelta(days=offset)).isoformat()


async def numbers(client, headers, query):
    response = await client.get(f"{URL}{query}", headers=headers)
    assert response.status_code == 200, response.text
    return sorted(i["number"] for i in response.json())


# --- the fields -------------------------------------------------------------------------


async def test_an_invoice_has_no_due_date_unless_given(headers_a, supplier, make_invoice):
    created = await make_invoice(headers_a, supplier["id"])

    assert created["due_date"] is None
    assert created["paid_at"] is None


async def test_the_due_date_is_stored_and_returned(headers_a, supplier, make_invoice):
    created = await make_invoice(
        headers_a, supplier["id"], issue_date="2026-03-15", due_date="2026-04-14"
    )

    assert created["due_date"] == "2026-04-14"


async def test_the_same_day_is_a_valid_due_date(client, headers_a, supplier, make_invoice):
    created = await make_invoice(
        headers_a, supplier["id"], issue_date="2026-03-15", due_date="2026-03-15"
    )

    assert created["due_date"] == "2026-03-15"


async def test_a_due_date_before_the_issue_date_is_422(client, headers_a, supplier):
    response = await client.post(
        URL,
        json={
            "number": "X",
            "supplier_id": supplier["id"],
            "base_amount": "100.00",
            "tax_amount": "21.00",
            "total_amount": "121.00",
            "issue_date": "2026-03-15",
            "due_date": "2026-03-14",
        },
        headers=headers_a,
    )

    assert response.status_code == 422


async def test_patch_sets_and_clears_the_due_date(client, headers_a, supplier, make_invoice):
    created = await make_invoice(headers_a, supplier["id"], issue_date="2026-03-15")

    set_ = await client.patch(
        f"{URL}/{created['id']}", json={"due_date": "2026-05-01"}, headers=headers_a
    )
    cleared = await client.patch(
        f"{URL}/{created['id']}", json={"due_date": None}, headers=headers_a
    )

    assert set_.json()["due_date"] == "2026-05-01"
    assert cleared.json()["due_date"] is None


async def test_patch_checks_the_due_date_against_the_stored_issue_date(
    client, headers_a, supplier, make_invoice
):
    created = await make_invoice(
        headers_a, supplier["id"], issue_date="2026-03-15", due_date="2026-04-01"
    )

    moved_issue = await client.patch(
        f"{URL}/{created['id']}", json={"issue_date": "2026-05-01"}, headers=headers_a
    )
    early_due = await client.patch(
        f"{URL}/{created['id']}", json={"due_date": "2026-01-01"}, headers=headers_a
    )

    assert moved_issue.status_code == 422
    assert early_due.status_code == 422


# --- paid_at ------------------------------------------------------------------------------


async def test_paying_an_invoice_records_when(client, headers_a, supplier, make_invoice):
    created = await make_invoice(headers_a, supplier["id"])

    paid = await client.patch(
        f"{URL}/{created['id']}", json={"status": "paid"}, headers=headers_a
    )

    assert paid.json()["paid_at"] is not None
    stamp = datetime.fromisoformat(paid.json()["paid_at"])
    assert abs(datetime.now(UTC) - stamp) < timedelta(seconds=30)


async def test_leaving_paid_clears_the_payment_time(client, headers_a, supplier, make_invoice):
    created = await make_invoice(headers_a, supplier["id"])
    await client.patch(f"{URL}/{created['id']}", json={"status": "paid"}, headers=headers_a)

    back = await client.patch(
        f"{URL}/{created['id']}", json={"status": "partially_paid"}, headers=headers_a
    )

    assert back.json()["paid_at"] is None


async def test_editing_something_else_keeps_the_payment_time(
    client, headers_a, supplier, make_invoice
):
    created = await make_invoice(headers_a, supplier["id"])
    paid = await client.patch(
        f"{URL}/{created['id']}", json={"status": "paid"}, headers=headers_a
    )

    edited = await client.patch(
        f"{URL}/{created['id']}", json={"number": "RENAMED"}, headers=headers_a
    )

    assert edited.json()["paid_at"] == paid.json()["paid_at"]


async def test_an_invoice_created_as_paid_has_a_payment_time(
    headers_a, supplier, make_invoice
):
    created = await make_invoice(headers_a, supplier["id"], status="paid")

    assert created["paid_at"] is not None


async def test_paid_at_cannot_be_set_by_the_client(client, headers_a, supplier, make_invoice):
    created = await make_invoice(headers_a, supplier["id"])

    response = await client.patch(
        f"{URL}/{created['id']}", json={"paid_at": "2020-01-01T00:00:00Z"}, headers=headers_a
    )

    assert response.status_code == 422


# --- the overdue filter -------------------------------------------------------------------


@pytest.fixture
async def dated(headers_a, supplier, make_invoice):
    base = {"issue_date": "2025-01-01"}
    await make_invoice(headers_a, supplier["id"], number="LATE", due_date=days(-5), **base)
    await make_invoice(
        headers_a,
        supplier["id"],
        number="LATE-PART",
        due_date=days(-1),
        status="partially_paid",
        **base,
    )
    await make_invoice(headers_a, supplier["id"], number="TODAY", due_date=days(0), **base)
    await make_invoice(headers_a, supplier["id"], number="FUTURE", due_date=days(10), **base)
    await make_invoice(headers_a, supplier["id"], number="NO-DUE", **base)
    await make_invoice(
        headers_a, supplier["id"], number="PAID", due_date=days(-30), status="paid", **base
    )
    await make_invoice(
        headers_a,
        supplier["id"],
        number="CANCELLED",
        due_date=days(-30),
        status="cancelled",
        **base,
    )


async def test_overdue_means_past_due_and_still_owed(client, headers_a, dated):
    assert await numbers(client, headers_a, "?overdue=true") == ["LATE", "LATE-PART"]


async def test_not_overdue_is_everything_else_including_no_due_date(client, headers_a, dated):
    assert await numbers(client, headers_a, "?overdue=false") == [
        "CANCELLED",
        "FUTURE",
        "NO-DUE",
        "PAID",
        "TODAY",
    ]


async def test_overdue_follows_the_other_filters(client, headers_a, dated):
    assert await numbers(client, headers_a, "?overdue=true&status=partially_paid") == [
        "LATE-PART"
    ]


async def test_overdue_never_shows_other_users_invoices(client, headers_a, headers_b, dated):
    assert await numbers(client, headers_b, "?overdue=true") == []


async def test_the_csv_has_the_new_columns(client, headers_a, supplier, make_invoice):
    await make_invoice(
        headers_a, supplier["id"], issue_date="2026-03-15", due_date="2026-04-14"
    )

    response = await client.get(f"{URL}/export.csv", headers=headers_a)

    header, row = response.text.lstrip("\ufeff").splitlines()[:2]
    assert header.endswith("due_date,paid_at,tags,tax_breakdown")
    assert "2026-04-14" in row


async def test_a_due_date_is_not_a_model_correction_and_does_not_confirm(
    client, headers_a, supplier, db
):
    from sqlalchemy import select

    from invoice_api.main import app
    from invoice_api.models import InvoiceCorrection
    from invoice_api.services.extraction import get_extractor
    from tests.test_extract_endpoint import FakeExtractor, succeed

    app.dependency_overrides[get_extractor] = lambda: FakeExtractor(succeed())
    created = (
        await client.post(
            f"{URL}/extract", json={"text": "invoice 1 total 121,00 EUR"}, headers=headers_a
        )
    ).json()
    await client.post(f"{URL}/{created['id']}/review", headers=headers_a)  # no-op if unflagged

    await client.patch(
        f"{URL}/{created['id']}", json={"due_date": "2027-01-31"}, headers=headers_a
    )

    assert (await db.scalars(select(InvoiceCorrection))).all() == []
