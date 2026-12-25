"""Deleted invoices go to the trash and can be restored for a while."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from invoice_api.models import InvoiceTrash
from tests.conftest import PASSWORD

URL = "/api/invoices"


@pytest.fixture
async def supplier(headers_a, make_supplier):
    return await make_supplier(headers_a, "Acme S.L.")


async def trash(client, headers):
    response = await client.get(f"{URL}/trash", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def test_deleting_moves_the_invoice_to_the_trash(
    client, headers_a, supplier, make_invoice
):
    created = await make_invoice(headers_a, supplier["id"], number="GONE-1")

    deleted = await client.delete(f"{URL}/{created['id']}", headers=headers_a)

    assert deleted.status_code == 204
    assert (await client.get(f"{URL}/{created['id']}", headers=headers_a)).status_code == 404
    (item,) = await trash(client, headers_a)
    assert item["number"] == "GONE-1"
    assert item["total_amount"] == "121.00"
    assert item["supplier_id"] == supplier["id"]
    expires = datetime.fromisoformat(item["expires_at"]) - datetime.fromisoformat(
        item["deleted_at"]
    )
    assert expires == timedelta(days=30)


async def test_a_deleted_invoice_is_out_of_every_view(
    client, headers_a, supplier, make_invoice
):
    created = await make_invoice(headers_a, supplier["id"])
    await client.delete(f"{URL}/{created['id']}", headers=headers_a)

    assert (await client.get(URL, headers=headers_a)).json() == []
    assert (await client.get(f"{URL}/summary", headers=headers_a)).json()["currencies"] == []
    assert "INV-2026" not in (await client.get(f"{URL}/export.csv", headers=headers_a)).text


async def test_restoring_brings_everything_back_under_a_new_id(
    client, headers_a, supplier, make_invoice, make_category
):
    category = await make_category(headers_a, "Software")
    created = await make_invoice(
        headers_a,
        supplier["id"],
        category_id=category["id"],
        due_date="2026-04-14",
        withholding_amount="0.00",
        status="paid",
    )
    await client.delete(f"{URL}/{created['id']}", headers=headers_a)
    (item,) = await trash(client, headers_a)

    restored = await client.post(f"{URL}/trash/{item['id']}/restore", headers=headers_a)

    assert restored.status_code == 201
    body = restored.json()
    assert body["id"] != created["id"]
    for field in (
        "number",
        "supplier_id",
        "category_id",
        "base_amount",
        "tax_amount",
        "total_amount",
        "currency",
        "issue_date",
        "due_date",
        "status",
        "paid_at",
        "created_at",
    ):
        assert body[field] == created[field], field
    assert await trash(client, headers_a) == []
    assert (await client.get(f"{URL}/{body['id']}", headers=headers_a)).status_code == 200


async def test_restoring_keeps_the_extraction_state(client, headers_a, supplier, db):
    from invoice_api.main import app
    from invoice_api.services.extraction import get_extractor
    from tests.test_extract_endpoint import FakeExtractor, succeed

    extractor = FakeExtractor(succeed())
    app.dependency_overrides[get_extractor] = lambda: extractor
    first = (
        await client.post(f"{URL}/extract", json={"text": "invoice 121,00"}, headers=headers_a)
    ).json()
    await client.delete(f"{URL}/{first['id']}", headers=headers_a)
    (item,) = await trash(client, headers_a)

    restored = (
        await client.post(f"{URL}/trash/{item['id']}/restore", headers=headers_a)
    ).json()

    assert restored["extracted"] is True
    assert restored["number"] == first["number"]


async def test_a_number_taken_meanwhile_blocks_the_restore_with_the_usual_409(
    client, headers_a, supplier, make_invoice
):
    created = await make_invoice(headers_a, supplier["id"], number="DUP-1")
    await client.delete(f"{URL}/{created['id']}", headers=headers_a)
    await make_invoice(headers_a, supplier["id"], number="DUP-1")
    (item,) = await trash(client, headers_a)

    restored = await client.post(f"{URL}/trash/{item['id']}/restore", headers=headers_a)

    assert restored.status_code == 409
    assert "already exists" in restored.json()["detail"]
    assert len(await trash(client, headers_a)) == 1  # still there to try again


async def test_a_deleted_supplier_blocks_the_restore_with_422(
    client, headers_a, supplier, make_invoice
):
    created = await make_invoice(headers_a, supplier["id"])
    await client.delete(f"{URL}/{created['id']}", headers=headers_a)
    assert (
        await client.delete(f"/api/suppliers/{supplier['id']}", headers=headers_a)
    ).status_code == 204
    (item,) = await trash(client, headers_a)

    restored = await client.post(f"{URL}/trash/{item['id']}/restore", headers=headers_a)

    assert restored.status_code == 422
    assert "supplier" in restored.json()["detail"]


async def test_a_deleted_category_is_dropped_on_restore(
    client, headers_a, supplier, make_invoice, make_category
):
    category = await make_category(headers_a, "Software")
    created = await make_invoice(headers_a, supplier["id"], category_id=category["id"])
    await client.delete(f"{URL}/{created['id']}", headers=headers_a)
    await client.delete(f"/api/categories/{category['id']}", headers=headers_a)
    (item,) = await trash(client, headers_a)

    restored = await client.post(f"{URL}/trash/{item['id']}/restore", headers=headers_a)

    assert restored.status_code == 201
    assert restored.json()["category_id"] is None


async def test_the_supplier_of_a_trashed_invoice_can_be_deleted(
    client, headers_a, supplier, make_invoice
):
    created = await make_invoice(headers_a, supplier["id"])
    await client.delete(f"{URL}/{created['id']}", headers=headers_a)

    assert (
        await client.delete(f"/api/suppliers/{supplier['id']}", headers=headers_a)
    ).status_code == 204


async def test_deleting_from_the_trash_is_for_good(client, headers_a, supplier, make_invoice):
    created = await make_invoice(headers_a, supplier["id"])
    await client.delete(f"{URL}/{created['id']}", headers=headers_a)
    (item,) = await trash(client, headers_a)

    gone = await client.delete(f"{URL}/trash/{item['id']}", headers=headers_a)

    assert gone.status_code == 204
    assert await trash(client, headers_a) == []
    assert (
        await client.post(f"{URL}/trash/{item['id']}/restore", headers=headers_a)
    ).status_code == 404


async def test_what_expired_is_forgotten(client, db, headers_a, supplier, make_invoice):
    created = await make_invoice(headers_a, supplier["id"])
    await client.delete(f"{URL}/{created['id']}", headers=headers_a)
    await db.execute(
        update(InvoiceTrash).values(deleted_at=datetime.now(UTC) - timedelta(days=31))
    )
    await db.commit()

    assert await trash(client, headers_a) == []
    assert (await db.scalars(select(InvoiceTrash))).all() == []


async def test_the_trash_is_private(client, headers_a, headers_b, supplier, make_invoice):
    created = await make_invoice(headers_a, supplier["id"])
    await client.delete(f"{URL}/{created['id']}", headers=headers_a)
    (item,) = await trash(client, headers_a)

    assert await trash(client, headers_b) == []
    assert (
        await client.post(f"{URL}/trash/{item['id']}/restore", headers=headers_b)
    ).status_code == 404
    assert (
        await client.delete(f"{URL}/trash/{item['id']}", headers=headers_b)
    ).status_code == 404
    assert len(await trash(client, headers_a)) == 1


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/trash"), ("POST", "/trash/1/restore"), ("DELETE", "/trash/1")],
)
async def test_the_trash_needs_a_session(client, method, path):
    assert (await client.request(method, f"{URL}{path}")).status_code == 401


async def test_deleting_the_account_removes_the_trash(
    client, db, headers_a, supplier, make_invoice
):
    created = await make_invoice(headers_a, supplier["id"])
    await client.delete(f"{URL}/{created['id']}", headers=headers_a)

    response = await client.request(
        "DELETE",
        "/api/users/me",
        json={"password": PASSWORD},
        headers=headers_a,
    )

    assert response.status_code == 204, response.text
    assert (await db.scalars(select(InvoiceTrash))).all() == []


async def test_the_trash_list_is_capped(client, db, headers_a, supplier, monkeypatch):
    from invoice_api.routers import invoice_trash

    monkeypatch.setattr(invoice_trash, "LIST_MAX_ROWS", 2)
    for i in range(3):
        created = await client.post(
            URL,
            json={
                "number": f"CAP-{i}",
                "supplier_id": supplier["id"],
                "base_amount": "1.00",
                "tax_amount": "0.00",
                "total_amount": "1.00",
                "issue_date": "2026-03-15",
            },
            headers=headers_a,
        )
        await client.delete(f"{URL}/{created.json()['id']}", headers=headers_a)

    listed = await trash(client, headers_a)

    assert [item["number"] for item in listed] == ["CAP-2", "CAP-1"]  # the newest first


async def test_an_expired_item_cannot_be_restored_even_if_nobody_listed_the_trash(
    client, db, headers_a, supplier, make_invoice
):
    created = await make_invoice(headers_a, supplier["id"])
    await client.delete(f"{URL}/{created['id']}", headers=headers_a)
    item = (await db.scalars(select(InvoiceTrash))).one()
    await db.execute(
        update(InvoiceTrash).values(deleted_at=datetime.now(UTC) - timedelta(days=40))
    )
    await db.commit()

    restored = await client.post(f"{URL}/trash/{item.id}/restore", headers=headers_a)

    assert restored.status_code == 404
