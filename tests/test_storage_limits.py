"""Nobody can fill the database of everybody: rows per user and per invoice are limited."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update

from invoice_api.config import settings
from invoice_api.models import InvoiceChange, InvoiceCorrection, InvoiceTrash
from invoice_api.services import invoice_changes
from tests.test_extract_endpoint import post as extract
from tests.test_extract_endpoint import succeed
from tests.test_extract_endpoint import use_extractor as use_extractor  # the fixture


def assert_no_room(response):
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "storage_limit"


async def new_invoice(client, headers, supplier, number):
    return await client.post(
        "/api/invoices",
        json={
            "number": number,
            "supplier_id": supplier["id"],
            "base_amount": "100.00",
            "tax_amount": "21.00",
            "total_amount": "121.00",
            "issue_date": "2026-03-15",
        },
        headers=headers,
    )


async def test_invoices_are_limited_per_user(
    client, headers_a, headers_b, make_supplier, make_invoice, monkeypatch
):
    monkeypatch.setattr(settings, "MAX_INVOICES_PER_USER", 2)
    mine, theirs = await make_supplier(headers_a), await make_supplier(headers_b)
    await make_invoice(headers_a, mine["id"], number="1")
    await make_invoice(headers_a, mine["id"], number="2")

    assert_no_room(await new_invoice(client, headers_a, mine, "3"))
    assert (await new_invoice(client, headers_b, theirs, "3")).status_code == 201


async def test_the_trash_counts_until_it_is_emptied(
    client, headers_a, make_supplier, make_invoice, monkeypatch
):
    monkeypatch.setattr(settings, "MAX_INVOICES_PER_USER", 1)
    supplier = await make_supplier(headers_a)
    invoice = await make_invoice(headers_a, supplier["id"], number="1")
    await client.delete(f"/api/invoices/{invoice['id']}", headers=headers_a)

    assert_no_room(await new_invoice(client, headers_a, supplier, "2"))
    (trashed,) = (await client.get("/api/invoices/trash", headers=headers_a)).json()
    await client.delete(f"/api/invoices/trash/{trashed['id']}", headers=headers_a)
    assert (await new_invoice(client, headers_a, supplier, "2")).status_code == 201


@pytest.mark.parametrize(
    ("path", "setting"),
    [
        ("/api/suppliers", "MAX_SUPPLIERS_PER_USER"),
        ("/api/categories", "MAX_CATEGORIES_PER_USER"),
    ],
)
async def test_suppliers_and_categories_are_limited_per_user(
    client, headers_a, headers_b, monkeypatch, path, setting
):
    monkeypatch.setattr(settings, setting, 1)
    await client.post(path, json={"name": "One"}, headers=headers_a)

    assert_no_room(await client.post(path, json={"name": "Two"}, headers=headers_a))
    others = await client.post(path, json={"name": "Two"}, headers=headers_b)
    assert others.status_code == 201


@pytest.mark.parametrize("setting", ["MAX_INVOICES_PER_USER", "MAX_SUPPLIERS_PER_USER"])
async def test_an_extraction_with_no_room_is_refused_before_paying(
    client, headers_a, make_supplier, make_invoice, use_extractor, monkeypatch, setting
):
    supplier = await make_supplier(headers_a)
    await make_invoice(headers_a, supplier["id"])
    monkeypatch.setattr(settings, setting, 1)
    extractor = use_extractor(succeed())

    assert_no_room(await extract(client, headers_a))
    assert extractor.calls == []


async def test_only_the_newest_changes_of_an_invoice_are_kept(
    client, db, headers_a, use_extractor, monkeypatch
):
    monkeypatch.setattr(invoice_changes, "LIST_MAX_ROWS", 3)
    use_extractor(succeed())
    invoice = (await extract(client, headers_a)).json()

    for i in range(8):
        response = await client.patch(
            f"/api/invoices/{invoice['id']}", json={"number": f"N-{i}"}, headers=headers_a
        )
        assert response.status_code == 200, response.text

    for model in (InvoiceChange, InvoiceCorrection):
        # The rows of the last edit are added after the old ones are removed.
        assert (await db.scalar(select(func.count()).select_from(model)) or 0) <= 4
    newest = await db.scalar(
        select(InvoiceChange.new_value).order_by(InvoiceChange.id.desc()).limit(1)
    )
    assert newest == "N-7"


async def test_what_expired_in_the_trash_takes_no_room(
    client, db, headers_a, make_supplier, make_invoice, monkeypatch
):
    monkeypatch.setattr(settings, "MAX_INVOICES_PER_USER", 1)
    supplier = await make_supplier(headers_a)
    invoice = await make_invoice(headers_a, supplier["id"], number="1")
    await client.delete(f"/api/invoices/{invoice['id']}", headers=headers_a)
    long_ago = datetime.now(UTC) - timedelta(days=settings.TRASH_RETENTION_DAYS + 1)
    await db.execute(update(InvoiceTrash).values(deleted_at=long_ago))

    assert (await new_invoice(client, headers_a, supplier, "2")).status_code == 201
