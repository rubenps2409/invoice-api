import base64
import csv
import io
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import and_, false, func, not_, or_, select, tuple_

from invoice_api.config import settings
from invoice_api.constants import DEFAULT_PAGE_SIZE, INVOICE_DUPLICATE_DETAIL
from invoice_api.db_helpers import commit_or_conflict
from invoice_api.dependencies import CurrentUserId, DbSession, IdPath, Limit, NotifierDep, Skip
from invoice_api.models import (
    Category,
    Invoice,
    InvoiceChange,
    InvoiceCorrection,
    InvoiceStatus,
    InvoiceTrash,
    Supplier,
)
from invoice_api.models.invoice import INVOICE_MAX_TAGS, STATUS_TRANSITIONS
from invoice_api.schemas.common import DbId, Money
from invoice_api.schemas.invoice import (
    DuplicateCandidates,
    InvoiceChangeRead,
    InvoiceCreate,
    InvoiceRead,
    InvoiceUpdate,
    TagCount,
    TrashedInvoice,
    check_amounts,
    check_due_date,
    normalize_tag,
)
from invoice_api.schemas.summary import (
    CategoryTotal,
    CurrencySummary,
    InvoiceSummary,
    MonthTotal,
)
from invoice_api.services.duplicates import find_pairs
from invoice_api.services.trash import SupplierGone, move_to_trash, purge_expired
from invoice_api.services.trash import restore as restore_from_trash
from invoice_api.services.webhooks import CREATED, DELETED, UPDATED

router = APIRouter(prefix="/invoices", tags=["invoices"])

_REFERENCE_REMOVED = "Supplier or category was removed, retry"
_UNPROCESSABLE = status.HTTP_422_UNPROCESSABLE_CONTENT


async def _get_owned_invoice(db: DbSession, invoice_id: int, user_id: int) -> Invoice:
    invoice = await db.scalar(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.user_id == user_id)
    )
    if invoice is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    return invoice


async def _ensure_references(
    db: DbSession, user_id: int, supplier_id: int | None, category_id: int | None
) -> None:
    """Check that supplier/category exist AND belong to the user.

    Prevents linking invoices to other users' records and FK errors (500).
    """
    if (
        supplier_id is not None
        and await db.scalar(
            select(Supplier.id).where(Supplier.id == supplier_id, Supplier.user_id == user_id)
        )
        is None
    ):
        raise HTTPException(_UNPROCESSABLE, "supplier_id does not exist")
    if (
        category_id is not None
        and await db.scalar(
            select(Category.id).where(Category.id == category_id, Category.user_id == user_id)
        )
        is None
    ):
        raise HTTPException(_UNPROCESSABLE, "category_id does not exist")


@router.post("", response_model=InvoiceRead, status_code=status.HTTP_201_CREATED)
async def create_invoice(
    data: InvoiceCreate, db: DbSession, user_id: CurrentUserId, notify: NotifierDep
):
    await _ensure_references(db, user_id, data.supplier_id, data.category_id)
    invoice = Invoice(**data.model_dump(), user_id=user_id)
    if invoice.status is InvoiceStatus.PAID:
        invoice.paid_at = datetime.now(UTC)
    db.add(invoice)
    # The supplier/category may be deleted between the check and the commit.
    await commit_or_conflict(
        db,
        unique_detail=INVOICE_DUPLICATE_DETAIL,
        fk_detail=_REFERENCE_REMOVED,
    )
    await notify.invoice(CREATED, user_id, invoice)
    return invoice


_SORT_COLUMNS = {
    "issue_date": Invoice.issue_date,
    "created_at": Invoice.created_at,
    "total_amount": Invoice.total_amount,
    "number": Invoice.number,
}
_SEARCH_MAX_LENGTH = 100
# Fields the model never extracts: changing them says nothing about its accuracy.
_NOT_EXTRACTED = frozenset({"status", "paid_at", "tags", "due_date"})
# Lists that are not paged (trash, tags) stop here, whatever the user has accumulated.
_LIST_MAX_ROWS = 500


def coalesce_false(condition):
    """A comparison with a NULL due date is NULL, and NOT NULL is NULL: treat it as false."""
    return func.coalesce(condition, false())


_EXPORT_MAX_ROWS = 10_000
_CURSOR_MAX_LENGTH = 200
_TOTAL_COUNT_HEADER = "X-Total-Count"


def _like_pattern(term: str) -> str:
    """A contains-search pattern in which the user's %, _ and \\ are plain characters."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class _Filters:
    """The filters the list, the summary and the CSV export have in common."""

    def __init__(
        self,
        supplier_id: DbId | None = None,
        category_id: DbId | None = None,
        status_: Annotated[
            list[InvoiceStatus] | None,
            Query(alias="status", description="Repeat it to accept several statuses"),
        ] = None,
        needs_review: bool | None = None,
        tag: Annotated[
            list[str] | None,
            Query(
                max_length=INVOICE_MAX_TAGS, description="Repeat it to require several tags"
            ),
        ] = None,
        overdue: Annotated[
            bool | None,
            Query(description="True: past its due date and not paid or cancelled"),
        ] = None,
        date_from: date | None = None,
        date_to: date | None = None,
        min_total: Annotated[Money | None, Query(description="total_amount >= this")] = None,
        max_total: Annotated[Money | None, Query(description="total_amount <= this")] = None,
        q: Annotated[
            str | None,
            Query(max_length=_SEARCH_MAX_LENGTH, description="Number or supplier name"),
        ] = None,
    ):
        if date_from and date_to and date_from > date_to:
            raise HTTPException(_UNPROCESSABLE, "date_from must be <= date_to")
        if min_total is not None and max_total is not None and min_total > max_total:
            raise HTTPException(_UNPROCESSABLE, "min_total must be <= max_total")
        self.supplier_id = supplier_id
        self.category_id = category_id
        self.status = status_
        self.min_total = min_total
        self.max_total = max_total
        self.needs_review = needs_review
        self.tags = sorted({normalize_tag(t) for t in tag}) if tag else None
        self.overdue = overdue
        self.date_from = date_from
        self.date_to = date_to
        self.q = q.strip() if q else None

    def apply(self, stmt, user_id: int):
        stmt = stmt.where(Invoice.user_id == user_id)
        if self.supplier_id is not None:
            stmt = stmt.where(Invoice.supplier_id == self.supplier_id)
        if self.category_id is not None:
            stmt = stmt.where(Invoice.category_id == self.category_id)
        if self.status is not None:
            stmt = stmt.where(Invoice.status.in_(self.status))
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
            stmt = stmt.where(is_overdue if self.overdue else not_(coalesce_false(is_overdue)))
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


Filters = Annotated[_Filters, Depends()]


_NEXT_CURSOR_HEADER = "X-Next-Cursor"
_CURSOR_PARSERS = {
    "issue_date": date.fromisoformat,
    "created_at": datetime.fromisoformat,
    "total_amount": Decimal,
    "number": str,
}


def _encode_cursor(sort: str, order: str, invoice: Invoice) -> str:
    value = getattr(invoice, sort)
    raw = json.dumps([sort, order, str(value) if sort != "number" else value, invoice.id])
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str, sort: str, order: str):
    """(value, id) of the last row of the previous page, or 422 if it is not ours."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        got_sort, got_order, value, last_id = json.loads(base64.urlsafe_b64decode(padded))
        if (got_sort, got_order) != (sort, order) or not isinstance(last_id, int):
            raise ValueError
        return _CURSOR_PARSERS[sort](value), last_id
    except (ValueError, TypeError, KeyError, ArithmeticError):
        raise HTTPException(_UNPROCESSABLE, "Invalid cursor for this sort and order") from None


@router.get(
    "",
    response_model=list[InvoiceRead],
    responses={
        200: {
            "headers": {
                _TOTAL_COUNT_HEADER: {"schema": {"type": "integer"}},
                _NEXT_CURSOR_HEADER: {"schema": {"type": "string"}},
            }
        }
    },
)
async def list_invoices(
    response: Response,
    db: DbSession,
    user_id: CurrentUserId,
    filters: Filters,
    sort: Annotated[Literal["issue_date", "created_at", "total_amount", "number"], Query()] = (
        "issue_date"
    ),
    order: Annotated[Literal["asc", "desc"], Query()] = "desc",
    skip: Skip = 0,
    limit: Limit = DEFAULT_PAGE_SIZE,
    after: Annotated[
        str | None,
        Query(
            max_length=_CURSOR_MAX_LENGTH,
            description="`X-Next-Cursor` of the previous page; use instead of `skip`",
        ),
    ] = None,
):
    """The user's invoices. `X-Total-Count` holds how many match, whatever the page.

    Two ways to page: `skip` (any page, but a row inserted meanwhile shifts the rest) or
    `after` (keyset: follows the `X-Next-Cursor` header, stable while rows are added)."""
    if after is not None and skip:
        raise HTTPException(_UNPROCESSABLE, "Use either skip or after, not both")
    matching = filters.apply(select(Invoice), user_id)
    response.headers[_TOTAL_COUNT_HEADER] = str(
        await db.scalar(select(func.count()).select_from(matching.subquery()))
    )
    column = _SORT_COLUMNS[sort]
    direction = column.asc() if order == "asc" else column.desc()
    # id as tie-breaker keeps the order deterministic, so pagination is stable.
    tie_breaker = Invoice.id.asc() if order == "asc" else Invoice.id.desc()
    stmt = matching
    if after is not None:
        value, last_id = _decode_cursor(after, sort, order)
        pair, anchor = tuple_(column, Invoice.id), tuple_(value, last_id)
        stmt = stmt.where(pair > anchor if order == "asc" else pair < anchor)
    rows = (
        await db.scalars(stmt.order_by(direction, tie_breaker).offset(skip).limit(limit))
    ).all()
    if len(rows) == limit:
        response.headers[_NEXT_CURSOR_HEADER] = _encode_cursor(sort, order, rows[-1])
    return rows


def _trashed(item: InvoiceTrash) -> TrashedInvoice:
    data = item.payload
    return TrashedInvoice(
        id=item.id,
        number=data["number"],
        supplier_id=data["supplier_id"],
        total_amount=Decimal(data["total_amount"]),
        currency=data["currency"],
        issue_date=date.fromisoformat(data["issue_date"]),
        deleted_at=item.deleted_at,
        expires_at=item.deleted_at + timedelta(days=settings.TRASH_RETENTION_DAYS),
    )


async def _get_owned_trash(db: DbSession, trash_id: int, user_id: int) -> InvoiceTrash:
    await purge_expired(db, user_id)  # what expired is gone, listed or not
    item = await db.scalar(
        select(InvoiceTrash).where(
            InvoiceTrash.id == trash_id, InvoiceTrash.user_id == user_id
        )
    )
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Deleted invoice not found")
    return item


@router.get("/trash", response_model=list[TrashedInvoice])
async def list_trash(db: DbSession, user_id: CurrentUserId):
    """Deleted invoices that can still be restored, most recently deleted first."""
    await purge_expired(db, user_id)
    await db.commit()
    items = await db.scalars(
        select(InvoiceTrash)
        .where(InvoiceTrash.user_id == user_id)
        .order_by(InvoiceTrash.deleted_at.desc(), InvoiceTrash.id.desc())
        .limit(_LIST_MAX_ROWS)
    )
    return [_trashed(item) for item in items.all()]


@router.post(
    "/trash/{trash_id}/restore",
    response_model=InvoiceRead,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {"description": "Another invoice now has this number for the supplier"},
        422: {"description": "The supplier was deleted meanwhile"},
    },
)
async def restore_invoice(
    trash_id: IdPath, db: DbSession, user_id: CurrentUserId, notify: NotifierDep
):
    item = await _get_owned_trash(db, trash_id, user_id)
    try:
        invoice = await restore_from_trash(db, user_id, item)
    except SupplierGone as exc:
        raise HTTPException(
            _UNPROCESSABLE, "The supplier of this invoice no longer exists"
        ) from exc
    await commit_or_conflict(
        db, unique_detail=INVOICE_DUPLICATE_DETAIL, fk_detail=_REFERENCE_REMOVED
    )
    await notify.invoice(CREATED, user_id, invoice)
    return invoice


@router.delete("/trash/{trash_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_from_trash(trash_id: IdPath, db: DbSession, user_id: CurrentUserId):
    """Forget a deleted invoice for good."""
    item = await _get_owned_trash(db, trash_id, user_id)
    await db.delete(item)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/tags", response_model=list[TagCount])
async def list_tags(db: DbSession, user_id: CurrentUserId):
    """Every tag the user has used, with how many invoices carry it."""
    used = (
        select(func.unnest(Invoice.tags).label("tag"))
        .where(Invoice.user_id == user_id)
        .subquery()
    )
    rows = await db.execute(
        select(used.c.tag, func.count())
        .group_by(used.c.tag)
        .order_by(used.c.tag)
        .limit(_LIST_MAX_ROWS)
    )
    return [TagCount(tag=tag, count=count) for tag, count in rows.all()]


@router.get("/duplicates", response_model=list[DuplicateCandidates])
async def list_possible_duplicates(db: DbSession, user_id: CurrentUserId):
    """Pairs of invoices with the same supplier, currency and total, issued within 7 days of
    each other under different numbers. Cancelled invoices are ignored. At most 100 pairs."""
    pairs = await find_pairs(db, user_id)
    return [DuplicateCandidates(first=a, second=b) for a, b in pairs]


@router.get("/summary", response_model=InvoiceSummary)
async def summarize_invoices(db: DbSession, user_id: CurrentUserId, filters: Filters):
    """Totals per currency (never mixed), per category and per month of issue."""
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
    return InvoiceSummary(
        currencies=[
            CurrencySummary(
                currency=currency,
                count=count,
                base_amount=base,
                tax_amount=tax,
                withholding_amount=withholding,
                total_amount=total,
                by_category=[
                    CategoryTotal(category_id=cat, count=n, total_amount=amount)
                    for cur, cat, n, amount in by_category
                    if cur == currency
                ],
                by_month=[
                    MonthTotal(month=m, count=n, total_amount=amount)
                    for cur, m, n, amount in by_month
                    if cur == currency
                ],
            )
            for currency, count, base, tax, withholding, total in totals
        ]
    )


_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def _csv_text(value: str | None) -> str:
    """A text cell that a spreadsheet will not run as a formula (CSV injection): a supplier
    called "=HYPERLINK(...)" must stay text when the file is opened."""
    if not value:
        return ""
    return f"'{value}" if value.startswith(_FORMULA_STARTS) else value


@router.get("/export.csv", response_class=Response)
async def export_invoices_csv(
    db: DbSession,
    user_id: CurrentUserId,
    filters: Filters,
    sort: Annotated[Literal["issue_date", "created_at", "total_amount", "number"], Query()] = (
        "issue_date"
    ),
    order: Annotated[Literal["asc", "desc"], Query()] = "desc",
):
    """The matching invoices as a CSV file (at most 10 000 rows), for a spreadsheet."""
    column = _SORT_COLUMNS[sort]
    direction = column.asc() if order == "asc" else column.desc()
    stmt = (
        filters.apply(
            select(Invoice, Supplier.name, Supplier.tax_id, Category.name)
            .join(Supplier, Supplier.id == Invoice.supplier_id)
            .outerjoin(Category, Category.id == Invoice.category_id),
            user_id,
        )
        .order_by(direction, Invoice.id.desc())
        .limit(_EXPORT_MAX_ROWS)
    )
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(
        [
            "number",
            "issue_date",
            "supplier",
            "supplier_tax_id",
            "category",
            "currency",
            "base_amount",
            "tax_amount",
            "withholding_amount",
            "total_amount",
            "status",
            "needs_review",
            "due_date",
            "paid_at",
            "tags",
        ]
    )
    for invoice, supplier_name, tax_id, category_name in (await db.execute(stmt)).all():
        writer.writerow(
            [
                _csv_text(invoice.number),
                invoice.issue_date.isoformat(),
                _csv_text(supplier_name),
                _csv_text(tax_id),
                _csv_text(category_name),
                invoice.currency,
                invoice.base_amount,
                invoice.tax_amount,
                invoice.withholding_amount,
                invoice.total_amount,
                invoice.status.value,
                "yes" if invoice.needs_review else "no",
                invoice.due_date.isoformat() if invoice.due_date else "",
                invoice.paid_at.isoformat() if invoice.paid_at else "",
                _csv_text(" ".join(invoice.tags)),
            ]
        )
    # A byte-order mark so a spreadsheet reads the accents as UTF-8.
    return Response(
        "\ufeff" + out.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="invoices.csv"'},
    )


@router.get("/export.json", response_class=Response)
async def export_invoices_json(
    db: DbSession,
    user_id: CurrentUserId,
    filters: Filters,
    sort: Annotated[Literal["issue_date", "created_at", "total_amount", "number"], Query()] = (
        "issue_date"
    ),
    order: Annotated[Literal["asc", "desc"], Query()] = "desc",
):
    """The matching invoices as a JSON file (at most 10 000), amounts as exact strings."""
    column = _SORT_COLUMNS[sort]
    direction = column.asc() if order == "asc" else column.desc()
    stmt = (
        filters.apply(
            select(Invoice, Supplier.name, Supplier.tax_id, Category.name)
            .join(Supplier, Supplier.id == Invoice.supplier_id)
            .outerjoin(Category, Category.id == Invoice.category_id),
            user_id,
        )
        .order_by(direction, Invoice.id.desc())
        .limit(_EXPORT_MAX_ROWS)
    )
    rows = []
    for invoice, supplier_name, tax_id, category_name in (await db.execute(stmt)).all():
        item = InvoiceRead.model_validate(invoice).model_dump(
            mode="json", exclude={"extracted", "review_reasons"}
        )
        item.update(supplier=supplier_name, supplier_tax_id=tax_id, category=category_name)
        rows.append(item)
    return Response(
        json.dumps(rows, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="invoices.json"'},
    )


@router.get("/{invoice_id}", response_model=InvoiceRead)
async def get_invoice(invoice_id: IdPath, db: DbSession, user_id: CurrentUserId):
    return await _get_owned_invoice(db, invoice_id, user_id)


@router.patch("/{invoice_id}", response_model=InvoiceRead)
async def update_invoice(
    invoice_id: IdPath,
    data: InvoiceUpdate,
    db: DbSession,
    user_id: CurrentUserId,
    notify: NotifierDep,
):
    invoice = await _get_owned_invoice(db, invoice_id, user_id)
    changes = data.model_dump(exclude_unset=True)

    new_status = changes.get("status")
    if (
        new_status is not None
        and new_status != invoice.status
        and new_status not in STATUS_TRANSITIONS[invoice.status]
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"An invoice cannot go from {invoice.status.value} to {new_status.value}",
        )

    await _ensure_references(
        db,
        user_id,
        changes.get("supplier_id"),
        changes.get("category_id"),
    )

    # The schema only sees the request body; validate the merged state.
    try:
        check_amounts(
            changes.get("base_amount", invoice.base_amount),
            changes.get("tax_amount", invoice.tax_amount),
            changes.get("withholding_amount", invoice.withholding_amount),
            changes.get("total_amount", invoice.total_amount),
        )
    except ValueError as exc:
        raise HTTPException(_UNPROCESSABLE, str(exc)) from exc

    try:
        check_due_date(
            changes.get("issue_date", invoice.issue_date),
            changes["due_date"] if "due_date" in changes else invoice.due_date,
        )
    except ValueError as exc:
        raise HTTPException(_UNPROCESSABLE, str(exc)) from exc

    if new_status is not None and new_status != invoice.status:
        changes["paid_at"] = datetime.now(UTC) if new_status is InvoiceStatus.PAID else None

    if invoice.extracted:
        # What the owner had to fix is what the model got wrong (the field names only).
        corrected = [
            field
            for field, value in changes.items()
            if field not in _NOT_EXTRACTED and getattr(invoice, field) != value
        ]
        db.add_all(InvoiceCorrection(invoice_id=invoice.id, field=f) for f in corrected)
        if corrected and invoice.needs_review:
            invoice.needs_review = False
            invoice.reviewed_at = datetime.now(UTC)

    for field, value in changes.items():
        old = getattr(invoice, field)
        if field != "paid_at" and old != value:
            db.add(
                InvoiceChange(
                    invoice_id=invoice.id,
                    field=field,
                    old_value=_history_text(old),
                    new_value=_history_text(value),
                )
            )
        setattr(invoice, field, value)
    await commit_or_conflict(
        db,
        unique_detail=INVOICE_DUPLICATE_DETAIL,
        fk_detail=_REFERENCE_REMOVED,
    )
    await notify.invoice(UPDATED, user_id, invoice)
    return invoice


def _history_text(value: object) -> str | None:
    if value is None:
        return None
    return value.value if isinstance(value, InvoiceStatus) else str(value)


@router.get("/{invoice_id}/history", response_model=list[InvoiceChangeRead])
async def invoice_history(invoice_id: IdPath, db: DbSession, user_id: CurrentUserId):
    """What was changed in the invoice by hand, oldest first."""
    invoice = await _get_owned_invoice(db, invoice_id, user_id)
    changes = await db.scalars(
        select(InvoiceChange)
        .where(InvoiceChange.invoice_id == invoice.id)
        .order_by(InvoiceChange.created_at, InvoiceChange.id)
    )
    return changes.all()


@router.post("/{invoice_id}/review", response_model=InvoiceRead)
async def confirm_invoice(
    invoice_id: IdPath, db: DbSession, user_id: CurrentUserId, notify: NotifierDep
):
    """The owner looked at an extracted invoice and it is right: it no longer needs review.
    Editing a field (PATCH) clears the flag too."""
    invoice = await _get_owned_invoice(db, invoice_id, user_id)
    if invoice.needs_review:
        invoice.needs_review = False
        invoice.reviewed_at = datetime.now(UTC)
        db.add(
            InvoiceChange(
                invoice_id=invoice.id,
                field="needs_review",
                old_value="True",
                new_value="False",
            )
        )
        await db.commit()
        await notify.invoice(UPDATED, user_id, invoice)
    return invoice


@router.delete("/{invoice_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_invoice(
    invoice_id: IdPath, db: DbSession, user_id: CurrentUserId, notify: NotifierDep
):
    """Moves the invoice to the trash, where it can be restored for a while."""
    # Locked: two simultaneous deletes must not both move the row to the trash.
    invoice = await db.scalar(
        select(Invoice)
        .where(Invoice.id == invoice_id, Invoice.user_id == user_id)
        .with_for_update()
    )
    if invoice is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    await move_to_trash(db, invoice)
    await db.commit()
    await notify.invoice(DELETED, user_id, invoice)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
