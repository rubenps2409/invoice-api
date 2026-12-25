"""Changes to one invoice that arrive at the same moment, each on a connection of its own."""

import asyncio
from collections.abc import AsyncGenerator
from decimal import Decimal

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.database import get_db
from invoice_api.main import app
from invoice_api.models import Base, Invoice
from invoice_api.schemas.invoice import check_amounts
from invoice_api.schemas.tax_line import check_tax_lines
from invoice_api.services.tax_lines import lines_of
from tests.conftest import create_user, login_headers, make_client

EMAIL = "concurrent-edits@example.com"
URL = "/api/invoices"


def line(rate, base, tax):
    return {"rate": rate, "base_amount": base, "tax_amount": tax}


@pytest.fixture
async def real_client(engine):
    """Every request has its own session and really commits, as in production."""

    async def session_per_request() -> AsyncGenerator[AsyncSession]:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session

    app.dependency_overrides[get_db] = session_per_request
    try:
        async with make_client() as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        async with AsyncSession(engine) as session:
            # The other tests roll back what they do, so whatever is there came from here.
            for table in reversed(Base.metadata.sorted_tables):
                await session.execute(delete(table))
            await session.commit()


@pytest.fixture
async def headers(real_client):
    await create_user(real_client, EMAIL)
    return await login_headers(real_client, EMAIL)


async def test_changes_at_the_same_time_leave_an_invoice_that_adds_up(
    engine, real_client, headers
):
    created = await real_client.post("/api/suppliers", json={"name": "Acme"}, headers=headers)
    body = {
        "number": "A-1",
        "supplier_id": created.json()["id"],
        "issue_date": "2026-03-15",
        "base_amount": "150.00",
        "tax_amount": "26.00",
        "total_amount": "176.00",
        "tax_lines": [line("21", "100.00", "21.00"), line("10", "50.00", "5.00")],
    }
    # Each one is right for the invoice it was written for, and wrong after another.
    changes = [
        {"base_amount": "200.00", "total_amount": "226.00"},
        {"tax_amount": "30.00", "total_amount": "180.00"},
        {"tax_lines": [line("21", "100.00", "21.00"), line("4", "50.00", "5.00")]},
        {"tax_lines": [line("10", "100.00", "21.00"), line("4", "50.00", "5.00")]},
        {"tax_lines": []},
    ]

    for number in range(6):
        invoice = await real_client.post(
            URL, json={**body, "number": f"A-{number}"}, headers=headers
        )
        url = f"{URL}/{invoice.json()['id']}"
        answers = await asyncio.gather(
            *(real_client.patch(url, json=change, headers=headers) for change in changes)
        )

        assert {a.status_code for a in answers} <= {200, 422}, [a.text for a in answers]

    async with AsyncSession(engine) as session:
        for stored in await session.scalars(select(Invoice)):
            amounts = (stored.base_amount, stored.tax_amount)
            check_amounts(*amounts, Decimal(0), stored.total_amount)
            check_tax_lines(lines_of(stored), *amounts)
