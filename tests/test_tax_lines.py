"""The breakdown of an invoice's tax by rate: what is accepted, how it follows the invoice."""

import csv
import io
from decimal import Decimal

import pytest
from sqlalchemy import event, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from invoice_api import db_helpers
from invoice_api.main import app
from invoice_api.models import InvoiceCorrection, InvoiceTaxLine, InvoiceTrash
from invoice_api.models.invoice_tax_line import INVOICE_MAX_TAX_LINES
from invoice_api.services.extraction import get_extractor
from tests.test_extract_endpoint import FakeExtractor, succeed

URL = "/api/invoices"
TWO_RATES = {
    "base_amount": "150.00",
    "tax_amount": "26.00",
    "total_amount": "176.00",
    "tax_lines": [
        {"rate": "10", "base_amount": "50.00", "tax_amount": "5.00"},
        {"rate": "21", "base_amount": "100.00", "tax_amount": "21.00"},
    ],
}
STORED = [TWO_RATES["tax_lines"][1], TWO_RATES["tax_lines"][0]]  # the highest rate first


def line(rate, base, tax):
    return {"rate": rate, "base_amount": base, "tax_amount": tax}


@pytest.fixture
async def supplier(headers_a, make_supplier):
    return await make_supplier(headers_a, "Acme S.L.")


@pytest.fixture
async def invoice(headers_a, supplier, make_invoice):
    return await make_invoice(headers_a, supplier["id"], **TWO_RATES)


@pytest.fixture
def patch(client, headers_a, invoice):
    async def _patch(**body):
        return await client.patch(f"{URL}/{invoice['id']}", json=body, headers=headers_a)

    return _patch


async def history(client, headers, invoice):
    changes = (await client.get(f"{URL}/{invoice['id']}/history", headers=headers)).json()
    return {c["field"]: (c["old_value"], c["new_value"]) for c in changes}


# --- creating -----------------------------------------------------------------------------


async def test_the_breakdown_is_stored_and_read_back(client, headers_a, invoice):
    read = await client.get(f"{URL}/{invoice['id']}", headers=headers_a)

    assert invoice["tax_lines"] == read.json()["tax_lines"] == STORED


async def test_an_invoice_does_not_need_a_breakdown(headers_a, supplier, make_invoice):
    assert (await make_invoice(headers_a, supplier["id"]))["tax_lines"] == []


@pytest.mark.parametrize(("sent", "read"), [("5.50", "5.5"), ("8.875", "8.875"), ("0", "0")])
async def test_a_rate_is_read_without_the_zeros_of_the_column(
    client, db, headers_a, supplier, make_invoice, sent, read
):
    tax = "0.00" if sent == "0" else "21.00"
    created = await make_invoice(
        headers_a,
        supplier["id"],
        tax_amount=tax,
        total_amount=str(100 + Decimal(tax)),
        tax_lines=[line(sent, "100.00", tax)],
    )
    db.expire_all()

    again = await client.get(f"{URL}/{created['id']}", headers=headers_a)

    assert created["tax_lines"][0]["rate"] == again.json()["tax_lines"][0]["rate"] == read


@pytest.mark.parametrize(
    "lines",
    [
        [line("21", "100.00", "21.00")],  # half of the invoice
        [line("21", "150.00", "25.00")],  # a tax that is not the invoice's
        [line("21", "100.00", "21.00"), line("21", "50.00", "5.00")],
        [line("21", "100.00", "21.00"), line("21.000", "50.00", "5.00")],
        [line("100.001", "150.00", "26.00")],
        [line("-21", "150.00", "26.00")],
        [line("21.1234", "150.00", "26.00")],
        [line("NaN", "150.00", "26.00")],
        [line("21", "-10.00", "5.00"), line("10", "160.00", "21.00")],
        [{**line("21", "150.00", "26.00"), "name": "IVA"}],
        [{"rate": "21", "base_amount": "150.00"}],
        [line(str(n), "0.00", "0.00") for n in range(INVOICE_MAX_TAX_LINES + 1)],
        None,
    ],
)
async def test_a_wrong_breakdown_is_refused(client, headers_a, supplier, lines):
    body = {
        **TWO_RATES,
        "number": "A-1",
        "supplier_id": supplier["id"],
        "issue_date": "2026-03-15",
        "tax_lines": lines,
    }

    assert (await client.post(URL, json=body, headers=headers_a)).status_code == 422


async def test_a_cent_of_rounding_is_accepted(headers_a, supplier, make_invoice):
    lines = [line("21", "100.00", "21.01"), line("10", "50.01", "5.00")]

    created = await make_invoice(
        headers_a, supplier["id"], **{**TWO_RATES, "tax_lines": lines}
    )

    assert created["tax_lines"] == lines


async def test_a_credit_note_has_a_negative_breakdown(headers_a, supplier, make_invoice):
    lines = [line("21", "-100.00", "-21.00")]

    created = await make_invoice(
        headers_a,
        supplier["id"],
        base_amount="-100.00",
        tax_amount="-21.00",
        total_amount="-121.00",
        tax_lines=lines,
    )

    assert created["tax_lines"] == lines


@pytest.mark.parametrize(
    ("rate", "base", "tax"), [(Decimal(101), 1, 1), (Decimal(-1), 1, 1), (Decimal(21), 1, -1)]
)
async def test_the_database_refuses_an_impossible_line(db, invoice, rate, base, tax):
    row = insert(InvoiceTaxLine).values(
        invoice_id=invoice["id"], rate=rate, base_amount=base, tax_amount=tax
    )

    with pytest.raises(IntegrityError):
        async with db.begin_nested():
            await db.execute(row)


async def test_the_list_reads_every_breakdown_at_once(
    client, db, headers_a, supplier, make_invoice
):
    for n in range(4):
        await make_invoice(headers_a, supplier["id"], number=f"A-{n}", **TWO_RATES)
    db.expunge_all()
    reads = []
    connection = (await db.connection()).sync_connection

    def note(conn, cursor, statement, *_):
        if "invoice_tax_lines" in statement:
            reads.append(statement)

    event.listen(connection, "before_cursor_execute", note)
    listed = (await client.get(URL, headers=headers_a)).json()
    event.remove(connection, "before_cursor_execute", note)

    assert [i["tax_lines"] for i in listed] == [STORED] * 4
    assert len(reads) == 1


# --- changing -----------------------------------------------------------------------------


async def test_a_new_breakdown_replaces_the_old_one(client, db, headers_a, invoice, patch):
    lines = [line("21", "120.00", "25.20"), line("4", "30.00", "0.80")]

    response = await patch(tax_lines=lines)

    assert response.status_code == 200, response.text
    assert response.json()["tax_lines"] == lines
    assert response.json()["updated_at"] > invoice["updated_at"]
    assert await db.scalar(select(func.count()).select_from(InvoiceTaxLine)) == 2
    assert (await history(client, headers_a, invoice))["tax_lines"] == (
        "21% 100.00 + 21.00 | 10% 50.00 + 5.00",
        "21% 120.00 + 25.20 | 4% 30.00 + 0.80",
    )


async def test_the_same_breakdown_changes_nothing(client, headers_a, invoice, patch):
    response = await patch(tax_lines=TWO_RATES["tax_lines"])

    assert response.json()["updated_at"] == invoice["updated_at"]
    assert await history(client, headers_a, invoice) == {}


async def test_the_breakdown_changes_together_with_the_amounts(patch):
    response = await patch(
        base_amount="200.00",
        tax_amount="42.00",
        total_amount="242.00",
        tax_lines=[line("21", "200.00", "42.00")],
    )

    assert response.json()["tax_lines"] == [line("21", "200.00", "42.00")]


@pytest.mark.parametrize(
    "body",
    [
        {"tax_lines": [line("21", "100.00", "21.00")]},
        {
            "base_amount": "200.00",
            "total_amount": "226.00",
            "tax_lines": TWO_RATES["tax_lines"],
        },
    ],
)
async def test_a_breakdown_that_is_not_the_invoices_is_refused(
    client, headers_a, invoice, patch, body
):
    response = await patch(**body)

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_tax_lines"
    read = (await client.get(f"{URL}/{invoice['id']}", headers=headers_a)).json()
    assert read["tax_lines"] == STORED
    assert read["base_amount"] == "150.00"


async def test_new_amounts_drop_a_breakdown_that_no_longer_matches(
    client, headers_a, invoice, patch
):
    response = await patch(base_amount="200.00", total_amount="226.00")

    assert response.status_code == 200
    assert response.json()["tax_lines"] == []
    old, new = (await history(client, headers_a, invoice))["tax_lines"]
    assert old == "21% 100.00 + 21.00 | 10% 50.00 + 5.00"
    assert new is None


@pytest.mark.parametrize(
    "body",
    [
        {"number": "B-2"},
        {"base_amount": "150.01", "total_amount": "176.01"},
        {"withholding_amount": "10.00", "total_amount": "166.00"},
    ],
)
async def test_other_changes_keep_the_breakdown(patch, body):
    assert (await patch(**body)).json()["tax_lines"] == STORED


async def test_the_breakdown_can_be_removed_but_not_set_to_null(patch):
    assert (await patch(tax_lines=None)).status_code == 422
    assert (await patch(tax_lines=[])).json()["tax_lines"] == []


async def test_nobody_changes_the_breakdown_of_another_user(client, headers_b, invoice):
    response = await client.patch(
        f"{URL}/{invoice['id']}", json={"tax_lines": []}, headers=headers_b
    )

    assert response.status_code == 404


# --- from an extraction ---------------------------------------------------------------------


@pytest.fixture
def extract(client, headers_a):
    async def _extract(**overrides):
        app.dependency_overrides[get_extractor] = lambda: FakeExtractor(succeed(**overrides))
        response = await client.post(
            f"{URL}/extract", json={"text": "Invoice text"}, headers=headers_a
        )
        assert response.status_code == 201, response.text
        return response.json()

    return _extract


async def test_an_extraction_stores_the_breakdown(extract):
    assert (await extract(**TWO_RATES))["tax_lines"] == STORED


async def test_an_extraction_without_a_usable_breakdown_is_stored_without_it(extract):
    created = await extract(tax_lines=[line("21", "1.00", "0.21")])

    assert created["tax_lines"] == []
    assert created["total_amount"] == "121.00"


async def test_only_a_breakdown_fixed_by_hand_counts_as_a_mistake_of_the_model(
    client, db, headers_a, extract
):
    created = await extract(**TWO_RATES)
    url = f"{URL}/{created['id']}"
    changed = {"base_amount": "200.00", "total_amount": "226.00"}

    await client.patch(url, json=changed, headers=headers_a)
    first = set((await db.scalars(select(InvoiceCorrection.field))).all())
    await client.patch(
        url, json={"tax_lines": [line("13", "200.00", "26.00")]}, headers=headers_a
    )
    second = set((await db.scalars(select(InvoiceCorrection.field))).all())

    assert first == {"base_amount", "total_amount"}
    assert second - first == {"tax_lines"}


# --- the trash, the exports and the summary -------------------------------------------------


async def trashed(client, headers, invoice):
    await client.delete(f"{URL}/{invoice['id']}", headers=headers)
    (item,) = (await client.get(f"{URL}/trash", headers=headers)).json()
    return item["id"]


async def restore(client, headers, item):
    response = await client.post(f"{URL}/trash/{item}/restore", headers=headers)
    assert response.status_code in (200, 201), response.text
    return response.json()


async def test_the_breakdown_comes_back_from_the_trash(client, db, headers_a, invoice):
    item = await trashed(client, headers_a, invoice)
    assert await db.scalar(select(func.count()).select_from(InvoiceTaxLine)) == 0

    assert (await restore(client, headers_a, item))["tax_lines"] == STORED


async def test_what_was_deleted_before_breakdowns_existed_can_be_restored(
    client, db, headers_a, invoice
):
    item = await trashed(client, headers_a, invoice)
    await db.execute(
        update(InvoiceTrash).values(payload=InvoiceTrash.payload.op("-")("tax_lines"))
    )
    db.expire_all()

    assert (await restore(client, headers_a, item))["tax_lines"] == []


async def test_the_exports_carry_the_breakdown(
    client, db, headers_a, supplier, invoice, make_invoice, monkeypatch
):
    monkeypatch.setattr(db_helpers, "_ROWS_PER_PART", 2)  # rows that come in several parts
    for n in range(4):
        await make_invoice(headers_a, supplier["id"], number=f"B-{n}")
    db.expunge_all()

    text = (await client.get(f"{URL}/export.csv", headers=headers_a)).text
    data = (await client.get("/api/users/me/export", headers=headers_a)).json()

    rows = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    cells = {row["number"]: row["tax_breakdown"] for row in rows}
    lines = {i["number"]: i["tax_lines"] for i in data["invoices"]}
    assert len(cells) == len(lines) == 5
    assert cells.pop(invoice["number"]) == "21% 100.00 + 21.00 | 10% 50.00 + 5.00"
    assert lines.pop(invoice["number"]) == STORED
    assert set(cells.values()) == {""}
    assert list(lines.values()) == [[]] * 4


async def test_the_summary_adds_up_each_rate(
    client, headers_a, headers_b, supplier, invoice, make_invoice, make_supplier
):
    await make_invoice(
        headers_a, supplier["id"], number="B-1", tax_lines=[line("21", "100.00", "21.00")]
    )
    await make_invoice(headers_a, supplier["id"], number="B-2")  # no breakdown
    await make_invoice(headers_a, supplier["id"], number="B-3", currency="USD")
    other = await make_supplier(headers_b, "Zeta S.L.")
    await make_invoice(headers_b, other["id"], **TWO_RATES)

    summary = (await client.get(f"{URL}/summary", headers=headers_a)).json()

    eur, usd = summary["currencies"]
    assert eur["by_tax_rate"] == [
        {"rate": "21", "count": 2, "base_amount": "200.00", "tax_amount": "42.00"},
        {"rate": "10", "count": 1, "base_amount": "50.00", "tax_amount": "5.00"},
        {"rate": None, "count": 1, "base_amount": "100.00", "tax_amount": "21.00"},
    ]
    assert [row["rate"] for row in usd["by_tax_rate"]] == [None]
    for name in ("base_amount", "tax_amount"):
        assert sum(Decimal(r[name]) for r in eur["by_tax_rate"]) == Decimal(eur[name])


async def test_the_rates_of_the_summary_follow_its_filters(
    client, headers_a, supplier, invoice, make_invoice
):
    await make_invoice(headers_a, supplier["id"], number="B-1", issue_date="2025-01-01")

    summary = await client.get(f"{URL}/summary?date_to=2025-12-31", headers=headers_a)

    (eur,) = summary.json()["currencies"]
    assert [(r["rate"], r["count"]) for r in eur["by_tax_rate"]] == [(None, 1)]
