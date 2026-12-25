"""Invoices that look like the same one entered twice under different numbers.

The unique constraint already stops the same number from the same supplier. What it cannot
see is the same invoice typed or extracted twice with a different number (a pro-forma and the
final one, a re-sent copy): same supplier, same currency, same total, issued a few days apart.
"""

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from invoice_api.models import Invoice, InvoiceStatus

WINDOW = timedelta(days=7)
MAX_PAIRS = 100


async def find_similar(
    db: AsyncSession,
    user_id: int,
    *,
    supplier_id: int,
    currency: str,
    total_amount,
    issue_date: date,
) -> list[Invoice]:
    """The user's live invoices that look like one with these figures."""
    stmt = select(Invoice).where(
        Invoice.user_id == user_id,
        Invoice.supplier_id == supplier_id,
        Invoice.currency == currency,
        Invoice.total_amount == total_amount,
        Invoice.status != InvoiceStatus.CANCELLED,
        Invoice.issue_date.between(issue_date - WINDOW, issue_date + WINDOW),
    )
    return list((await db.scalars(stmt.order_by(Invoice.id))).all())


async def find_pairs(db: AsyncSession, user_id: int) -> list[tuple[Invoice, Invoice]]:
    """Every pair of the user's invoices that look alike, oldest id first."""
    first, second = aliased(Invoice), aliased(Invoice)
    stmt = (
        select(first, second)
        .where(
            first.user_id == user_id,
            second.user_id == user_id,
            first.id < second.id,
            first.supplier_id == second.supplier_id,
            first.currency == second.currency,
            first.total_amount == second.total_amount,
            first.status != InvoiceStatus.CANCELLED,
            second.status != InvoiceStatus.CANCELLED,
            second.issue_date.between(first.issue_date - WINDOW, first.issue_date + WINDOW),
        )
        .order_by(first.id, second.id)
        .limit(MAX_PAIRS)
    )
    return [(a, b) for a, b in (await db.execute(stmt)).all()]
