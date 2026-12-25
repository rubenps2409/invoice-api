"""Search, sort, total count, summary and CSV export of the invoices."""

import base64
import csv
import io
import json
import time
from itertools import product
from string import ascii_uppercase
from types import SimpleNamespace
from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.fixture
async def seeded(client, headers_a, make_supplier, make_category, make_invoice):
    acme = await make_supplier(headers_a, "Acme S.L.")
    zeta = await make_supplier(headers_a, "Zeta Ltd")
    utilities = await make_category(headers_a, "Utilities")
    await make_invoice(
        headers_a,
        acme["id"],
        number="A-100",
        issue_date="2026-01-10",
        category_id=utilities["id"],
    )
    await make_invoice(
        headers_a,
        acme["id"],
        number="A-200",
        issue_date="2026-02-10",
        base_amount="200.00",
        tax_amount="42.00",
        total_amount="242.00",
    )
    await make_invoice(
        headers_a,
        zeta["id"],
        number="Z_5%",
        issue_date="2026-02-20",
        currency="USD",
        base_amount="50.00",
        tax_amount="0.00",
        total_amount="50.00",
    )
    return {"acme": acme, "zeta": zeta, "utilities": utilities}


async def numbers(client, headers, query=""):
    response = await client.get(f"/api/invoices{query}", headers=headers)
    assert response.status_code == 200, response.text
    return [i["number"] for i in response.json()]


# --- search --------------------------------------------------------------------------------


async def test_search_by_part_of_the_number(client, headers_a, seeded):
    assert await numbers(client, headers_a, "?q=A-1") == ["A-100"]


async def test_search_by_supplier_name_ignores_case(client, headers_a, seeded):
    assert sorted(await numbers(client, headers_a, "?q=acme")) == ["A-100", "A-200"]


async def test_wildcards_in_the_search_are_plain_characters(client, headers_a, seeded):
    assert await numbers(client, headers_a, "?q=%25") == ["Z_5%"]  # a literal %
    assert await numbers(client, headers_a, "?q=_") == ["Z_5%"]  # a literal _
    assert await numbers(client, headers_a, "?q=A_1") == []  # _ is not "any character"


async def test_a_blank_search_matches_everything(client, headers_a, seeded):
    assert len(await numbers(client, headers_a, "?q=%20%20")) == 3


async def test_search_never_finds_another_users_invoices(
    client, headers_a, headers_b, seeded, make_supplier, make_invoice
):
    other = await make_supplier(headers_b, "Acme S.L.")
    await make_invoice(headers_b, other["id"], number="A-999")

    assert "A-999" not in await numbers(client, headers_a, "?q=acme")
    assert await numbers(client, headers_b, "?q=acme") == ["A-999"]


async def test_a_too_long_search_is_422(client, headers_a):
    response = await client.get(f"/api/invoices?q={'x' * 101}", headers=headers_a)

    assert response.status_code == 422


# --- sort and count --------------------------------------------------------------------------


async def test_default_order_is_newest_issue_date_first(client, headers_a, seeded):
    assert await numbers(client, headers_a) == ["Z_5%", "A-200", "A-100"]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("?sort=issue_date&order=asc", ["A-100", "A-200", "Z_5%"]),
        ("?sort=total_amount&order=desc", ["A-200", "A-100", "Z_5%"]),
        ("?sort=total_amount&order=asc", ["Z_5%", "A-100", "A-200"]),
        ("?sort=number&order=asc", ["A-100", "A-200", "Z_5%"]),
    ],
)
async def test_sorting(client, headers_a, seeded, query, expected):
    assert await numbers(client, headers_a, query) == expected


@pytest.mark.parametrize("query", ["?sort=password", "?order=sideways", "?sort=user_id"])
async def test_an_unknown_sort_is_422(client, headers_a, query):
    assert (await client.get(f"/api/invoices{query}", headers=headers_a)).status_code == 422


async def test_the_total_count_ignores_the_page(client, headers_a, seeded):
    response = await client.get("/api/invoices?limit=1&skip=1", headers=headers_a)

    assert response.headers["X-Total-Count"] == "3"
    assert len(response.json()) == 1


async def test_the_total_count_follows_the_filters(client, headers_a, seeded):
    response = await client.get("/api/invoices?q=acme&limit=1", headers=headers_a)

    assert response.headers["X-Total-Count"] == "2"


async def test_the_total_count_counts_only_the_users_own(client, headers_a, headers_b, seeded):
    response = await client.get("/api/invoices", headers=headers_b)

    assert response.headers["X-Total-Count"] == "0"


# --- summary ---------------------------------------------------------------------------------


async def test_the_summary_never_mixes_currencies(client, headers_a, seeded):
    body = (await client.get("/api/invoices/summary", headers=headers_a)).json()

    by_currency = {c["currency"]: c for c in body["currencies"]}
    assert set(by_currency) == {"EUR", "USD"}
    eur = by_currency["EUR"]
    assert (eur["count"], eur["base_amount"], eur["tax_amount"], eur["total_amount"]) == (
        2,
        "300.00",
        "63.00",
        "363.00",
    )
    assert by_currency["USD"]["total_amount"] == "50.00"


async def test_the_summary_groups_by_category_and_month(client, headers_a, seeded):
    body = (await client.get("/api/invoices/summary", headers=headers_a)).json()
    eur = next(c for c in body["currencies"] if c["currency"] == "EUR")

    categories = {c["category_id"]: c for c in eur["by_category"]}
    assert categories[seeded["utilities"]["id"]]["total_amount"] == "121.00"
    assert categories[None]["total_amount"] == "242.00"
    assert [(m["month"], m["total_amount"]) for m in eur["by_month"]] == [
        ("2026-01", "121.00"),
        ("2026-02", "242.00"),
    ]


async def test_the_summary_follows_the_filters(client, headers_a, seeded):
    body = (
        await client.get("/api/invoices/summary?date_from=2026-02-01", headers=headers_a)
    ).json()

    assert sum(c["count"] for c in body["currencies"]) == 2


async def test_the_summary_of_nothing_is_empty(client, headers_a):
    body = (await client.get("/api/invoices/summary", headers=headers_a)).json()

    assert body == {"currencies": []}


async def test_the_summary_counts_only_the_users_own(client, headers_a, headers_b, seeded):
    body = (await client.get("/api/invoices/summary", headers=headers_b)).json()

    assert body == {"currencies": []}


async def test_the_summary_needs_a_session(client):
    assert (await client.get("/api/invoices/summary")).status_code == 401


# --- CSV -------------------------------------------------------------------------------------


def parse(response) -> list[dict]:
    assert response.text.startswith("\ufeff")
    return list(csv.DictReader(io.StringIO(response.text.lstrip("\ufeff"))))


async def test_the_export_is_a_csv_download(client, headers_a, seeded):
    response = await client.get("/api/invoices/export.csv", headers=headers_a)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    rows = parse(response)
    assert [r["number"] for r in rows] == ["Z_5%", "A-200", "A-100"]
    first = rows[2]
    assert first["supplier"] == "Acme S.L." and first["category"] == "Utilities"
    assert (first["currency"], first["total_amount"], first["status"]) == (
        "EUR",
        "121.00",
        "pending",
    )


async def test_the_export_follows_the_filters(client, headers_a, seeded):
    rows = parse(await client.get("/api/invoices/export.csv?q=zeta", headers=headers_a))

    assert [r["number"] for r in rows] == ["Z_5%"]


@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_the_export_has_the_order_of_the_list_also_between_equal_dates(
    client, headers_a, make_supplier, make_invoice, order
):
    supplier = await make_supplier(headers_a)
    for number in ("N-1", "N-2", "N-3"):
        await make_invoice(headers_a, supplier["id"], number=number, issue_date="2026-01-10")

    query = f"?sort=issue_date&order={order}"
    rows = parse(await client.get(f"/api/invoices/export.csv{query}", headers=headers_a))

    assert [r["number"] for r in rows] == await numbers(client, headers_a, query)


async def test_the_export_never_includes_another_users_invoices(
    client, headers_a, headers_b, seeded
):
    rows = parse(await client.get("/api/invoices/export.csv", headers=headers_b))

    assert rows == []


@pytest.mark.parametrize("name", ['=HYPERLINK("http://x")', "+SUM(A1)", "-2+3", "@cmd"])
async def test_a_name_that_looks_like_a_formula_stays_text(
    client, headers_a, make_supplier, make_invoice, name
):
    supplier = await make_supplier(headers_a, name)
    await make_invoice(headers_a, supplier["id"], number="F-1")

    (row,) = parse(await client.get("/api/invoices/export.csv", headers=headers_a))

    assert row["supplier"] == "'" + name


async def test_a_credit_note_keeps_its_negative_amounts(
    client, headers_a, make_supplier, make_invoice
):
    supplier = await make_supplier(headers_a)
    await make_invoice(
        headers_a,
        supplier["id"],
        base_amount="-100.00",
        tax_amount="-21.00",
        total_amount="-121.00",
    )

    (row,) = parse(await client.get("/api/invoices/export.csv", headers=headers_a))

    assert row["total_amount"] == "-121.00"


async def test_commas_and_quotes_in_a_name_are_escaped(
    client, headers_a, make_supplier, make_invoice
):
    supplier = await make_supplier(headers_a, 'Acme, "The" Best')
    await make_invoice(headers_a, supplier["id"])

    (row,) = parse(await client.get("/api/invoices/export.csv", headers=headers_a))

    assert row["supplier"] == 'Acme, "The" Best'


async def test_the_export_needs_a_session(client):
    assert (await client.get("/api/invoices/export.csv")).status_code == 401


# --- keyset pagination -------------------------------------------------------------------


async def walk(client, headers, query):
    """Follow X-Next-Cursor until it stops; the numbers in the order they came."""
    seen, cursor = [], None
    for _ in range(10):
        suffix = f"&after={cursor}" if cursor else ""
        response = await client.get(f"/api/invoices?limit=1{query}{suffix}", headers=headers)
        assert response.status_code == 200, response.text
        seen += [i["number"] for i in response.json()]
        cursor = response.headers.get("x-next-cursor")
        if not cursor or not response.json():
            return seen
    raise AssertionError("the cursor never ended")


@pytest.mark.parametrize(
    "query",
    [
        "",
        "&order=asc",
        "&sort=number",
        "&sort=number&order=asc",
        "&sort=total_amount",
        "&sort=created_at&order=asc",
    ],
)
async def test_following_the_cursor_gives_the_same_rows_as_one_big_page(
    client, headers_a, seeded, query
):
    assert await walk(client, headers_a, query) == await numbers(
        client, headers_a, f"?limit=50{query}"
    )


async def test_a_cursor_survives_a_new_invoice_added_meanwhile(
    client, headers_a, seeded, make_invoice
):
    first = await client.get("/api/invoices?limit=1", headers=headers_a)
    cursor = first.headers["x-next-cursor"]
    await make_invoice(
        headers_a, seeded["acme"]["id"], number="NEWEST", issue_date="2026-12-01"
    )

    rest = await client.get(f"/api/invoices?limit=50&after={cursor}", headers=headers_a)

    assert [i["number"] for i in rest.json()] == ["A-200", "A-100"]


async def test_no_cursor_on_a_short_page(client, headers_a, seeded):
    response = await client.get("/api/invoices?limit=50", headers=headers_a)

    assert "x-next-cursor" not in response.headers


@pytest.mark.parametrize("after", ["garbage", "e30", "WyJudW1iZXIiLCJkZXNjIiwieCIsMV0"])
async def test_a_bad_cursor_is_422(client, headers_a, seeded, after):
    response = await client.get(f"/api/invoices?after={after}", headers=headers_a)

    assert response.status_code == 422


async def test_a_cursor_cannot_change_sort_or_order(client, headers_a, seeded):
    cursor = (await client.get("/api/invoices?limit=1", headers=headers_a)).headers[
        "x-next-cursor"
    ]

    response = await client.get(f"/api/invoices?sort=number&after={cursor}", headers=headers_a)

    assert response.status_code == 422


async def test_skip_and_after_cannot_be_mixed(client, headers_a, seeded):
    cursor = (await client.get("/api/invoices?limit=1", headers=headers_a)).headers[
        "x-next-cursor"
    ]

    response = await client.get(f"/api/invoices?skip=1&after={cursor}", headers=headers_a)

    assert response.status_code == 422


# --- amount range and several statuses ----------------------------------------------------


@pytest.fixture
async def priced(client, headers_a, make_supplier, make_invoice):
    supplier = await make_supplier(headers_a, "Acme S.L.")
    rows = [  # number, base, tax, total, status
        ("P-50", "50.00", "0.00", "50.00", "pending"),
        ("P-121", "100.00", "21.00", "121.00", "paid"),
        ("P-242", "200.00", "42.00", "242.00", "cancelled"),
        ("P-NEG", "-50.00", "-10.50", "-60.50", "pending"),
    ]
    for number, base, tax, total, status in rows:
        await make_invoice(
            headers_a,
            supplier["id"],
            number=number,
            base_amount=base,
            tax_amount=tax,
            total_amount=total,
            status=status,
        )


async def test_min_and_max_total_bound_the_amount(client, headers_a, priced):
    assert sorted(await numbers(client, headers_a, "?min_total=100&max_total=200")) == [
        "P-121"
    ]
    assert sorted(await numbers(client, headers_a, "?min_total=121")) == ["P-121", "P-242"]
    assert sorted(await numbers(client, headers_a, "?max_total=0")) == ["P-NEG"]


async def test_the_range_is_inclusive(client, headers_a, priced):
    assert await numbers(client, headers_a, "?min_total=121&max_total=121") == ["P-121"]


async def test_a_reversed_range_is_422(client, headers_a, priced):
    response = await client.get("/api/invoices?min_total=10&max_total=5", headers=headers_a)

    assert response.status_code == 422


async def test_a_bad_amount_is_422(client, headers_a, priced):
    response = await client.get("/api/invoices?min_total=abc", headers=headers_a)

    assert response.status_code == 422


async def test_several_statuses_can_be_asked_for(client, headers_a, priced):
    got = await numbers(client, headers_a, "?status=paid&status=cancelled")

    assert sorted(got) == ["P-121", "P-242"]


async def test_one_status_still_works(client, headers_a, priced):
    assert sorted(await numbers(client, headers_a, "?status=pending")) == ["P-50", "P-NEG"]


async def test_the_summary_and_the_csv_follow_the_new_filters(client, headers_a, priced):
    summary = (
        await client.get("/api/invoices/summary?min_total=100&status=paid", headers=headers_a)
    ).json()
    csv_text = (
        await client.get("/api/invoices/export.csv?max_total=0", headers=headers_a)
    ).text

    assert summary["currencies"][0]["count"] == 1
    assert "P-NEG" in csv_text and "P-121" not in csv_text


async def test_the_json_export_has_the_names_and_exact_amounts(client, headers_a, seeded):
    response = await client.get("/api/invoices/export.json", headers=headers_a)

    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    rows = response.json()
    assert (
        len(rows)
        == len(
            (await client.get("/api/invoices/export.csv", headers=headers_a))
            .text.strip()
            .splitlines()
        )
        - 1
    )
    assert {"supplier", "supplier_tax_id", "category", "total_amount", "due_date"} <= set(
        rows[0]
    )
    assert isinstance(rows[0]["total_amount"], str)


async def test_the_json_export_follows_the_filters_and_needs_a_session(
    client, headers_a, seeded
):
    zeta = (await client.get("/api/invoices/export.json?q=zeta", headers=headers_a)).json()
    assert zeta and all(
        "zeta" in r["supplier"].lower() or "zeta" in r["number"].lower() for r in zeta
    )
    assert (await client.get("/api/invoices/export.json")).status_code == 401


@pytest.mark.parametrize(
    ("name", "cell"),
    [
        ("Acme;=1+1", "Acme;'=1+1"),
        ('Acme; "=1+1', "Acme;' \"=1+1"),
        ("Acme;Sons - Ltd", "Acme;Sons - Ltd"),
        ("Acme; Sons", "Acme; Sons"),
        ("=1;=2", "'=1;'=2"),
    ],
)
async def test_a_formula_cannot_hide_behind_a_semicolon(
    client, headers_a, make_supplier, make_invoice, name, cell
):
    """Where the comma is the decimal separator, a spreadsheet splits the cells there."""
    supplier = await make_supplier(headers_a, name)
    await make_invoice(headers_a, supplier["id"])

    (row,) = parse(await client.get("/api/invoices/export.csv", headers=headers_a))

    assert row["supplier"] == cell


async def test_the_summary_of_many_currencies_reads_each_row_once(monkeypatch):
    """Any three letters are a currency, so one user can have thousands."""
    from decimal import Decimal

    from invoice_api.services import invoice_queries

    codes = ["".join(code) for code in product(ascii_uppercase, repeat=3)][:5_000]
    one = Decimal(1)
    answers = [
        [(code, 1, one, one, one, one) for code in codes],
        [(code, None, 1, one) for code in codes],
        [(code, "2026-01", 1, one) for code in codes],
        [(code, one, 1, one, one) for code in codes],
    ]

    class Db:
        async def execute(self, stmt):
            rows = answers.pop(0)
            return SimpleNamespace(all=lambda: rows)

    started = time.perf_counter()
    summary = await invoice_queries.summarize(
        cast(AsyncSession, Db()), 1, invoice_queries.InvoiceFilter()
    )

    assert time.perf_counter() - started < 1  # it was more than 2 seconds
    assert len(summary.currencies) == 5_000
    assert all(
        len(c.by_month) == len(c.by_category) == len(c.by_tax_rate) == 1
        for c in summary.currencies
    )


async def test_every_page_can_be_reached_whatever_the_numbers_are_written_in(
    client, headers_a, make_supplier, make_invoice
):
    supplier = await make_supplier(headers_a)
    numbers = {
        "請" * 99 + "1",
        "請" * 100,
        "б" * 100,
        "\U0001f9fe" * 100,
        'a"\\' * 33,
        "z" * 100,
    }
    for number in numbers:
        await make_invoice(headers_a, supplier["id"], number=number)

    seen, after = [], None
    while after is not None or not seen:
        params = {"sort": "number", "limit": 1} | ({"after": after} if after else {})
        page = await client.get("/api/invoices", params=params, headers=headers_a)
        assert page.status_code == 200, page.text
        seen += [i["number"] for i in page.json()]
        after = page.headers.get("X-Next-Cursor")

    assert len(seen) == len(numbers) and set(seen) == numbers


@pytest.mark.parametrize(
    ("sort", "value", "last_id"),
    [
        ("number", "a\0b", 1),
        ("total_amount", "1E+999999", 1),
        ("total_amount", "NaN", 1),
        ("total_amount", "1.00", 10**30),
        ("total_amount", "1.00", "x"),
        ("issue_date", "31/12/2026", 1),
        ("created_at", "2026-12-31T00:00:00", 1),
        ("number", None, 1),
    ],
)
async def test_a_made_up_cursor_is_refused(client, headers_a, sort, value, last_id):
    raw = json.dumps([sort, "desc", value, last_id]).encode()
    cursor = base64.urlsafe_b64encode(raw).decode()

    response = await client.get(
        "/api/invoices", params={"sort": sort, "after": cursor}, headers=headers_a
    )

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_cursor"


async def test_a_long_search_is_still_refused(client, headers_a):
    response = await client.get("/api/invoices", params={"q": "x" * 101}, headers=headers_a)

    assert response.status_code == 422
