"""Invoices that look like the same one entered twice under different numbers.

The unique constraint already stops the same number from the same supplier. What it cannot
see is the same invoice typed or extracted twice with a different number (a pro-forma and the
final one, a re-sent copy): same supplier, same currency, same total, issued a few days apart.
"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Sequence
from datetime import date, timedelta
from operator import itemgetter

from sqlalchemy import Row, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.models import Invoice, InvoiceStatus

WINDOW = timedelta(days=7)
MAX_PAIRS = 100
# Invoices compared, the oldest first, among those that share supplier, currency and total.
_MAX_COMPARED = 10_000


def _window(day: date) -> tuple[date, date]:
    """The first and the last day that are near this one, within what a date can be."""
    return (
        max(day, date.min + WINDOW) - WINDOW,
        min(day, date.max - WINDOW) + WINDOW,
    )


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
        Invoice.issue_date.between(*_window(issue_date)),
    )
    return list((await db.scalars(stmt.order_by(Invoice.id))).all())


_day = itemgetter(0)


def _pair_up(rows: Sequence[Row]) -> list[tuple[int, int]]:
    """(id, id) of the first MAX_PAIRS pairs. `rows` are (id, date, group...) by id.

    Joining the table with itself would build every pair before keeping 100, and thousands
    of look-alikes make millions of pairs. Here each invoice only looks at the dates near its
    own, and the search stops as soon as there are enough."""
    groups: defaultdict[tuple, list[tuple[date, int]]] = defaultdict(list)
    for id_, issued, *group in rows:
        groups[tuple(group)].append((issued, id_))
    for members in groups.values():
        members.sort()
    pairs: list[tuple[int, int]] = []
    for id_, issued, *group in rows:
        members = groups[tuple(group)]
        first, last = _window(issued)
        near = members[
            bisect_left(members, first, key=_day) : bisect_right(members, last, key=_day)
        ]
        pairs += [(id_, other) for other in sorted(o for _, o in near if o > id_)]
        if len(pairs) >= MAX_PAIRS:
            break
    return pairs[:MAX_PAIRS]


async def find_pairs(db: AsyncSession, user_id: int) -> list[tuple[Invoice, Invoice]]:
    """Every pair of the user's invoices that look alike, oldest id first."""
    group = (Invoice.supplier_id, Invoice.currency, Invoice.total_amount)
    alike = (
        select(
            Invoice.id,
            Invoice.issue_date,
            *group,
            func.count().over(partition_by=group).label("size"),
        )
        .where(Invoice.user_id == user_id, Invoice.status != InvoiceStatus.CANCELLED)
        .subquery()
        .c
    )
    rows = await db.execute(
        select(
            alike.id, alike.issue_date, alike.supplier_id, alike.currency, alike.total_amount
        )
        .where(alike.size > 1)
        .order_by(alike.id)
        .limit(_MAX_COMPARED)
    )
    pairs = _pair_up(rows.all())
    ids = {id_ for pair in pairs for id_ in pair}
    found = {i.id: i for i in await db.scalars(select(Invoice).where(Invoice.id.in_(ids)))}
    # One may have been deleted since the pairs were read.
    return [(found[a], found[b]) for a, b in pairs if a in found and b in found]
