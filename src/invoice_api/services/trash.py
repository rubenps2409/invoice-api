"""Deleting an invoice moves it to the trash; restoring moves it back."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.config import settings
from invoice_api.models import Category, Invoice, InvoiceStatus, InvoiceTrash, Supplier
from invoice_api.ownership import find_owned
from invoice_api.schemas.tax_line import TaxLine
from invoice_api.services.tax_lines import lines_of, new_rows

# What is kept of an invoice. Corrections are not: they belong to the live row.
_FIELDS = (
    "number",
    "supplier_id",
    "category_id",
    "base_amount",
    "tax_amount",
    "withholding_amount",
    "total_amount",
    "currency",
    "issue_date",
    "due_date",
    "paid_at",
    "tags",
    "status",
    "source_hash",
    "extracted",
    "needs_review",
    "review_reasons",
    "reviewed_at",
    "created_at",
)
_DECIMALS = ("base_amount", "tax_amount", "withholding_amount", "total_amount")
_DATES = ("issue_date", "due_date")
_DATETIMES = ("paid_at", "reviewed_at", "created_at")


class SupplierGone(Exception):
    """The invoice's supplier was deleted while it sat in the trash."""


def _to_json(invoice: Invoice) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for field in _FIELDS:
        value = getattr(invoice, field)
        if isinstance(value, Decimal | date | datetime):
            value = value.isoformat() if not isinstance(value, Decimal) else str(value)
        elif isinstance(value, InvoiceStatus):
            value = value.value
        data[field] = value
    data["tax_lines"] = [line.model_dump(mode="json") for line in lines_of(invoice)]
    return data


def _from_json(payload: dict[str, Any]) -> dict[str, Any]:
    data = dict(payload)
    data.setdefault("tags", [])
    for field in _DECIMALS:
        data[field] = Decimal(data[field])
    for field in _DATES:
        if data[field] is not None:
            data[field] = date.fromisoformat(data[field])
    for field in _DATETIMES:
        if data[field] is not None:
            data[field] = datetime.fromisoformat(data[field])
    data["status"] = InvoiceStatus(data["status"])
    # Absent in what was deleted before invoices had a breakdown.
    data["tax_lines"] = new_rows(
        [TaxLine.model_validate(line) for line in data.get("tax_lines", [])]
    )
    return data


async def purge_expired(db: AsyncSession, user_id: int) -> None:
    """Forget what has been in the trash longer than the retention period."""
    limit = datetime.now(UTC) - timedelta(days=settings.TRASH_RETENTION_DAYS)
    await db.execute(
        delete(InvoiceTrash).where(
            InvoiceTrash.user_id == user_id, InvoiceTrash.deleted_at < limit
        )
    )


async def move_to_trash(db: AsyncSession, invoice: Invoice) -> None:
    """Add the invoice to the trash and delete it, in the caller's transaction."""
    await purge_expired(db, invoice.user_id)
    db.add(InvoiceTrash(user_id=invoice.user_id, payload=_to_json(invoice)))
    await db.delete(invoice)


async def restore(db: AsyncSession, user_id: int, item: InvoiceTrash) -> Invoice:
    """Put a trashed invoice back as a new row. Raises SupplierGone if its supplier is gone.

    A category that was deleted meanwhile is dropped (the invoice is restored without one).
    The change history and the recorded corrections belong to the old row and are not
    restored. A number that was taken meanwhile makes the commit fail with the usual unique
    error, which the caller turns into the usual 409."""
    data = _from_json(item.payload)
    if await find_owned(db, Supplier, data["supplier_id"], user_id) is None:
        raise SupplierGone
    category_id = data["category_id"]
    if category_id is not None and (
        await find_owned(db, Category, category_id, user_id) is None
    ):
        data["category_id"] = None
    invoice = Invoice(user_id=user_id, **data)
    db.add(invoice)
    await db.delete(item)
    return invoice
