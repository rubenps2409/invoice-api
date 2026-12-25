"""Reading invoices: filters, ordering, keyset pages, totals and exports.

Every function takes the user's id and only ever sees that user's rows.
"""

import base64
import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import AwareDatetime, TypeAdapter
from sqlalchemy import (
    Row,
    Select,
    UnaryExpression,
    and_,
    false,
    func,
    not_,
    or_,
    select,
    tuple_,
)
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.db_helpers import read_in_parts
from invoice_api.models import Category, Invoice, InvoiceStatus, InvoiceTaxLine, Supplier
from invoice_api.schemas.common import DbId, Money, Str100
from invoice_api.schemas.summary import (
    CategoryTotal,
    CurrencySummary,
    InvoiceSummary,
    MonthTotal,
    TaxRateTotal,
)

EXPORT_MAX_ROWS = 10_000


class SortField(StrEnum):
    ISSUE_DATE = "issue_date"
    CREATED_AT = "created_at"
    TOTAL_AMOUNT = "total_amount"
    NUMBER = "number"


class SortOrder(StrEnum):
    ASC = "asc"
    DESC = "desc"


_COLUMNS = {
    SortField.ISSUE_DATE: Invoice.issue_date,
    SortField.CREATED_AT: Invoice.created_at,
    SortField.TOTAL_AMOUNT: Invoice.total_amount,
    SortField.NUMBER: Invoice.number,
}
# A cursor comes from the client: its values are held to what the columns can hold.
_CURSOR_VALUES: dict[SortField, TypeAdapter] = {
    SortField.ISSUE_DATE: TypeAdapter(date),
    SortField.CREATED_AT: TypeAdapter(AwareDatetime),
    SortField.TOTAL_AMOUNT: TypeAdapter(Money),
    SortField.NUMBER: TypeAdapter(Str100),
}
_CURSOR_ID = TypeAdapter(DbId)


class InvalidCursor(ValueError):
    """The cursor was not made by us, or was made for another ordering."""


def _like_pattern(term: str) -> str:
    """A contains-search pattern in which the user's %, _ and \\ are plain characters."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@dataclass(frozen=True)
class InvoiceFilter:
    """What the list, the summary and the exports can be narrowed by."""

    supplier_id: int | None = None
    category_id: int | None = None
    statuses: Sequence[InvoiceStatus] | None = None
    needs_review: bool | None = None
    tags: Sequence[str] | None = None
    overdue: bool | None = None
    date_from: date | None = None
    date_to: date | None = None
    min_total: Decimal | None = None
    max_total: Decimal | None = None
    q: str | None = None

    def apply(self, stmt: Select, user_id: int) -> Select:
        stmt = stmt.where(Invoice.user_id == user_id)
        if self.supplier_id is not None:
            stmt = stmt.where(Invoice.supplier_id == self.supplier_id)
        if self.category_id is not None:
            stmt = stmt.where(Invoice.category_id == self.category_id)
        if self.statuses is not None:
            stmt = stmt.where(Invoice.status.in_(self.statuses))
        if self.min_total is not None:
            stmt = stmt.where(Invoice.total_amount >= self.min_total)
        if self.max_total is not None:
            stmt = stmt.where(Invoice.total_amount <= self.max_total)
        if self.needs_review is not None:
            stmt = stmt.where(Invoice.needs_review == self.needs_review)
        if self.tags:
            stmt = stmt.where(Invoice.tags.contains(self.tags))
        if self.overdue is not None:
            is_overdue = and_(
                Invoice.due_date < datetime.now(UTC).date(),
                Invoice.status.in_([InvoiceStatus.PENDING, InvoiceStatus.PARTIALLY_PAID]),
            )
            # Without a due date the comparison is NULL, and NOT NULL is NULL: count it as no.
            stmt = stmt.where(
                is_overdue if self.overdue else not_(func.coalesce(is_overdue, false()))
            )
        if self.date_from is not None:
            stmt = stmt.where(Invoice.issue_date >= self.date_from)
        if self.date_to is not None:
            stmt = stmt.where(Invoice.issue_date <= self.date_to)
        if self.q:
            pattern = _like_pattern(self.q)
            stmt = stmt.where(
                or_(
                    Invoice.number.ilike(pattern, escape="\\"),
                    Invoice.supplier_id.in_(
                        select(Supplier.id).where(
                            Supplier.user_id == user_id,
                            Supplier.name.ilike(pattern, escape="\\"),
                        )
                    ),
                )
            )
        return stmt


def encode_cursor(sort: SortField, order: SortOrder, invoice: Invoice) -> str:
    values = [sort, order, str(getattr(invoice, sort)), invoice.id]
    raw = json.dumps(values, ensure_ascii=False)
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(
    cursor: str, sort: SortField, order: SortOrder
) -> tuple[date | datetime | Decimal | str, int]:
    """(value, id) of the last row of the previous page."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        got_sort, got_order, value, last_id = json.loads(base64.urlsafe_b64decode(padded))
        if (got_sort, got_order) != (sort, order):
            raise ValueError
        return (
            _CURSOR_VALUES[sort].validate_python(value),
            _CURSOR_ID.validate_python(last_id),
        )
    except (ValueError, TypeError):
        raise InvalidCursor from None


def _ordering(sort: SortField, order: SortOrder) -> list[UnaryExpression]:
    # id as tie-breaker keeps the order deterministic, so pagination is stable.
    columns = (_COLUMNS[sort], Invoice.id)
    return [c.asc() if order is SortOrder.ASC else c.desc() for c in columns]


@dataclass(frozen=True)
class Page:
    rows: Sequence[Invoice]
    total: int
    next_cursor: str | None


async def list_page(
    db: AsyncSession,
    user_id: int,
    filters: InvoiceFilter,
    *,
    sort: SortField,
    order: SortOrder,
    skip: int,
    limit: int,
    after: str | None,
) -> Page:
    """One page and how many invoices match in all. Raises InvalidCursor."""
    matching = filters.apply(select(Invoice), user_id)
    stmt = matching
    column = _COLUMNS[sort]
    ascending = order is SortOrder.ASC
    if after is not None:
        value, last_id = decode_cursor(after, sort, order)
        pair, anchor = tuple_(column, Invoice.id), tuple_(value, last_id)
        stmt = stmt.where(pair > anchor if ascending else pair < anchor)
    total = await db.scalar(select(func.count()).select_from(matching.subquery()))
    page = stmt.order_by(*_ordering(sort, order)).offset(skip).limit(limit)
    rows = (await db.scalars(page)).all()
    cursor = encode_cursor(sort, order, rows[-1]) if len(rows) == limit else None
    return Page(rows, total or 0, cursor)


async def export_rows(
    db: AsyncSession,
    user_id: int,
    filters: InvoiceFilter,
    sort: SortField,
    order: SortOrder,
) -> Sequence[Row]:
    """(invoice, supplier name, supplier tax id, category name) of the matching invoices."""
    stmt = (
        filters.apply(
            select(Invoice, Supplier.name, Supplier.tax_id, Category.name)
            .join(Supplier, Supplier.id == Invoice.supplier_id)
            .outerjoin(Category, Category.id == Invoice.category_id),
            user_id,
        )
        .order_by(*_ordering(sort, order))
        .limit(EXPORT_MAX_ROWS)
    )
    return await read_in_parts(db, stmt)


async def tag_counts(db: AsyncSession, user_id: int, limit: int) -> Sequence[Row]:
    used = (
        select(func.unnest(Invoice.tags).label("tag"))
        .where(Invoice.user_id == user_id)
        .subquery()
    )
    stmt = select(used.c.tag, func.count()).group_by(used.c.tag).order_by(used.c.tag)
    return (await db.execute(stmt.limit(limit))).all()


async def summarize(db: AsyncSession, user_id: int, filters: InvoiceFilter) -> InvoiceSummary:
    """Totals per currency (never mixed), per category, month of issue and tax rate."""
    matching = filters.apply(select(Invoice), user_id).subquery()
    inv = matching.c
    totals = (
        await db.execute(
            select(
                inv.currency,
                func.count(),
                func.sum(inv.base_amount),
                func.sum(inv.tax_amount),
                func.sum(inv.withholding_amount),
                func.sum(inv.total_amount),
            )
            .group_by(inv.currency)
            .order_by(inv.currency)
        )
    ).all()
    by_category = (
        await db.execute(
            select(inv.currency, inv.category_id, func.count(), func.sum(inv.total_amount))
            .group_by(inv.currency, inv.category_id)
            .order_by(func.sum(inv.total_amount).desc())
        )
    ).all()
    month = func.to_char(inv.issue_date, "YYYY-MM")
    by_month = (
        await db.execute(
            select(inv.currency, month, func.count(), func.sum(inv.total_amount))
            .group_by(inv.currency, month)
            .order_by(month)
        )
    ).all()
    line = InvoiceTaxLine
    by_rate = (
        await db.execute(
            select(
                inv.currency,
                line.rate,
                func.count(),
                func.sum(func.coalesce(line.base_amount, inv.base_amount)),
                func.sum(func.coalesce(line.tax_amount, inv.tax_amount)),
            )
            .select_from(matching)
            .outerjoin(line, line.invoice_id == inv.id)
            .group_by(inv.currency, line.rate)
            .order_by(line.rate.desc().nulls_last())
        )
    ).all()
    # Grouped once: looking for each currency's rows in the whole lists is quadratic.
    categories_of: defaultdict[str, list[CategoryTotal]] = defaultdict(list)
    for currency, category_id, count, total in by_category:
        categories_of[currency].append(
            CategoryTotal(category_id=category_id, count=count, total_amount=total)
        )
    months_of: defaultdict[str, list[MonthTotal]] = defaultdict(list)
    for currency, name, count, total in by_month:
        months_of[currency].append(MonthTotal(month=name, count=count, total_amount=total))
    rates_of: defaultdict[str, list[TaxRateTotal]] = defaultdict(list)
    for currency, rate, count, base, tax in by_rate:
        rates_of[currency].append(
            TaxRateTotal(rate=rate, count=count, base_amount=base, tax_amount=tax)
        )
    return InvoiceSummary(
        currencies=[
            CurrencySummary(
                currency=currency,
                count=count,
                base_amount=base,
                tax_amount=tax,
                withholding_amount=withholding,
                total_amount=total,
                by_category=categories_of[currency],
                by_month=months_of[currency],
                by_tax_rate=rates_of[currency],
            )
            for currency, count, base, tax, withholding, total in totals
        ]
    )
