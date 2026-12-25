"""Requests that arrive at the same moment, each on a connection of its own."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.database import get_db
from invoice_api.main import app
from invoice_api.models import (
    Base,
    Category,
    Invoice,
    Supplier,
    TokenPurpose,
    User,
    Webhook,
)
from invoice_api.schemas.invoice import check_amounts
from invoice_api.schemas.tax_line import check_tax_lines
from invoice_api.services import invoice_creation, one_time_tokens, webhooks
from invoice_api.services.invoice_creation import create_invoice_from_extraction
from invoice_api.services.tax_lines import lines_of
from tests.conftest import PASSWORD, create_user, login_headers, make_client
from tests.test_invoice_creation import extracted

EMAIL = "concurrent-edits@example.com"
URL = "/api/invoices"


def line(rate, base, tax):
    return {"rate": rate, "base_amount": base, "tax_amount": tax}


async def empty(engine) -> None:
    async with AsyncSession(engine) as session:
        # The other tests roll back what they do, so whatever is there came from here.
        for table in reversed(Base.metadata.sorted_tables):
            await session.execute(delete(table))
        await session.commit()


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
        await empty(engine)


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


# --- a request that waits for somebody else's transaction -------------------------------


@asynccontextmanager
async def somebody_else(engine) -> AsyncGenerator[AsyncSession]:
    """Another request that is halfway: it holds its locks until the block ends, and then
    commits."""
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session
        await asyncio.sleep(_ENOUGH_TO_BE_WAITING)
        await session.commit()


_ENOUGH_TO_BE_WAITING = 0.3


async def user_of(engine) -> User:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        return (await session.scalars(select(User).where(User.email == EMAIL))).one()


async def add(engine, *rows) -> None:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        session.add_all(rows)
        await session.commit()


async def test_a_webhook_cannot_be_switched_on_while_the_password_is_reset(
    engine, real_client, headers
):
    user = await user_of(engine)
    hook = Webhook(
        user_id=user.id, url="https://intruder.example/x", events=["invoice.created"], salt="s"
    )
    await add(engine, hook)

    async with somebody_else(engine) as reset:
        await reset.execute(
            update(User).where(User.id == user.id).values(token_version=user.token_version + 1)
        )
        await webhooks.disable_all(reset, user.id)
        enabling = asyncio.create_task(
            real_client.post(f"/api/webhooks/{hook.id}/enable", headers=headers)
        )

    assert (await enabling).status_code == 401
    async with AsyncSession(engine) as session:
        assert (await session.scalars(select(Webhook.disabled_at))).one() is not None


async def test_an_account_is_deleted_with_what_was_being_added(engine, real_client, headers):
    user = await user_of(engine)

    async with somebody_else(engine) as script:
        script.add(Supplier(name="Late", user_id=user.id))
        await script.flush()
        deleting = asyncio.create_task(
            real_client.request(
                "DELETE", "/api/users/me", json={"password": PASSWORD}, headers=headers
            )
        )

    assert (await deleting).status_code == 204
    async with AsyncSession(engine) as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 0


async def test_a_reset_and_a_password_change_do_not_wait_for_each_other(engine, real_client):
    await create_user(real_client, EMAIL)
    user = await user_of(engine)
    async with AsyncSession(engine) as session:
        secret = await one_time_tokens.issue(
            session, user.id, TokenPurpose.RESET_PASSWORD, timedelta(hours=1)
        )
        await session.commit()

    async with somebody_else(engine) as change:
        await change.scalar(
            select(User.id).where(User.id == user.id).with_for_update(key_share=True)
        )
        resetting = asyncio.create_task(
            real_client.post(
                "/api/auth/reset-password",
                json={"token": secret, "new_password": "another-password-456"},
            )
        )
        await asyncio.sleep(_ENOUGH_TO_BE_WAITING)
        await one_time_tokens.revoke(change, user.id, TokenPurpose.RESET_PASSWORD)

    assert (await resetting).status_code == 422  # the change won: its link is no longer good


@pytest.mark.parametrize("path", ["suppliers", "categories"])
async def test_changing_what_is_being_deleted_is_a_404(engine, real_client, headers, path):
    created = await real_client.post(f"/api/{path}", json={"name": "Old"}, headers=headers)
    row_id = created.json()["id"]
    model = Supplier if path == "suppliers" else Category

    async with somebody_else(engine) as other:
        await other.execute(delete(model).where(model.id == row_id))
        changing = asyncio.create_task(
            real_client.put(f"/api/{path}/{row_id}", json={"name": "New"}, headers=headers)
        )

    assert (await changing).status_code == 404


async def test_the_history_ends_with_the_change_that_is_in_the_invoice(
    engine, real_client, headers
):
    user = await user_of(engine)
    supplier = Supplier(name="Acme", user_id=user.id)
    await add(engine, supplier)
    body = {
        "number": "0",
        "supplier_id": supplier.id,
        "issue_date": "2026-03-15",
        "base_amount": "1.00",
        "tax_amount": "0.00",
        "total_amount": "1.00",
    }
    invoice = (await real_client.post(URL, json=body, headers=headers)).json()
    url = f"{URL}/{invoice['id']}"

    await asyncio.gather(
        *(
            real_client.patch(url, json={"number": str(n)}, headers=headers)
            for n in range(1, 9)
        )
    )

    stored = (await real_client.get(url, headers=headers)).json()["number"]
    history = (await real_client.get(f"{url}/history", headers=headers)).json()
    assert history[-1]["new_value"] == stored
    assert [c["old_value"] for c in history] == ["0", *(c["new_value"] for c in history[:-1])]


# --- the supplier of an extraction ------------------------------------------------------


async def test_a_supplier_that_just_learned_another_tax_id_is_another_company(engine):
    user = User(email=EMAIL, hashed_password="x")
    await add(engine, user)
    supplier = Supplier(name="Acme", user_id=user.id)
    await add(engine, supplier)

    async def store() -> Invoice:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            return await create_invoice_from_extraction(
                session, user.id, extracted(supplier_name="Acme", supplier_tax_id="A58818501")
            )

    try:
        async with somebody_else(engine) as other:
            await other.execute(
                update(Supplier).where(Supplier.id == supplier.id).values(tax_id="B12345674")
            )
            storing = asyncio.create_task(store())
        invoice = await storing

        assert invoice.supplier_id != supplier.id
        async with AsyncSession(engine) as session:
            found = await session.execute(select(Supplier.name, Supplier.tax_id))
            assert sorted(tuple(row) for row in found) == [
                ("Acme", "B12345674"),
                ("Acme (A58818501)", "A58818501"),
            ]
    finally:
        await empty(engine)


async def test_a_supplier_deleted_before_the_invoice_is_stored_is_made_again(
    engine, monkeypatch
):
    user = User(email=EMAIL, hashed_password="x")
    await add(engine, user)
    await add(engine, Supplier(name="Acme", user_id=user.id))
    real_find_similar = invoice_creation.find_similar
    calls = []

    async def deleted_meanwhile(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            async with AsyncSession(engine) as other:
                await other.execute(delete(Supplier))
                await other.commit()
        return await real_find_similar(*args, **kwargs)

    monkeypatch.setattr(invoice_creation, "find_similar", deleted_meanwhile)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            invoice = await create_invoice_from_extraction(
                session, user.id, extracted(supplier_name="Acme")
            )

        assert invoice.id is not None and len(calls) == 2
    finally:
        await empty(engine)
