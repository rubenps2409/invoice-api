from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Query, Response, status
from sqlalchemy import select

from invoice_api.constants import DEFAULT_PAGE_SIZE, LIST_MAX_ROWS, NEXT_CURSOR_HEADER
from invoice_api.db_helpers import commit_or_conflict
from invoice_api.dependencies import CurrentUserId, DbSession, IdPath, Limit, NotifierDep, Skip
from invoice_api.errors import (
    DUPLICATE_INVOICE,
    REFERENCE_REMOVED,
    ApiError,
    ErrorCode,
    Problem,
)
from invoice_api.models import Category, Invoice, InvoiceChange, InvoiceStatus, Supplier
from invoice_api.ownership import find_owned, get_owned
from invoice_api.quotas import ensure_room_for_invoice
from invoice_api.routers.invoice_params import Filters, Order, Sort
from invoice_api.schemas.invoice import (
    InvoiceChangeRead,
    InvoiceCreate,
    InvoiceRead,
    InvoiceUpdate,
)
from invoice_api.services import tax_lines
from invoice_api.services.invoice_changes import (
    InvalidAmounts,
    InvalidDueDate,
    InvalidStatusChange,
    InvalidTaxLines,
    apply_changes,
    check_merged,
    check_status_change,
    confirm,
    forget_old_changes,
)
from invoice_api.services.invoice_queries import InvalidCursor, SortField, SortOrder, list_page
from invoice_api.services.trash import move_to_trash
from invoice_api.services.webhooks import CREATED, DELETED, UPDATED

router = APIRouter(prefix="/invoices", tags=["invoices"])

_NOT_FOUND = "Invoice not found"
_UNPROCESSABLE = status.HTTP_422_UNPROCESSABLE_CONTENT
# Room for the longest number (100 characters, up to six bytes each) once encoded.
_CURSOR_MAX_LENGTH = 1_000
_TOTAL_COUNT_HEADER = "X-Total-Count"


async def _ensure_references(
    db: DbSession, user_id: int, supplier_id: int | None, category_id: int | None
) -> None:
    """Check that supplier/category exist AND belong to the user.

    Prevents linking invoices to other users' records and FK errors (500).
    """
    if supplier_id is not None and not await find_owned(db, Supplier, supplier_id, user_id):
        raise ApiError(
            _UNPROCESSABLE, Problem(ErrorCode.UNKNOWN_SUPPLIER, "supplier_id does not exist")
        )
    if category_id is not None and not await find_owned(db, Category, category_id, user_id):
        raise ApiError(
            _UNPROCESSABLE, Problem(ErrorCode.UNKNOWN_CATEGORY, "category_id does not exist")
        )


@router.post("", response_model=InvoiceRead, status_code=status.HTTP_201_CREATED)
async def create_invoice(
    data: InvoiceCreate, db: DbSession, user_id: CurrentUserId, notify: NotifierDep
) -> Invoice:
    await ensure_room_for_invoice(db, user_id)
    await _ensure_references(db, user_id, data.supplier_id, data.category_id)
    invoice = Invoice(
        **data.model_dump(exclude={"tax_lines"}),
        tax_lines=tax_lines.new_rows(data.tax_lines),
        user_id=user_id,
    )
    if invoice.status is InvoiceStatus.PAID:
        invoice.paid_at = datetime.now(UTC)
    db.add(invoice)
    # The supplier/category may be deleted between the check and the commit.
    await commit_or_conflict(db, unique=DUPLICATE_INVOICE, foreign_key=REFERENCE_REMOVED)
    await notify.invoice(CREATED, user_id, invoice)
    return invoice


@router.get(
    "",
    response_model=list[InvoiceRead],
    responses={
        200: {
            "headers": {
                _TOTAL_COUNT_HEADER: {"schema": {"type": "integer"}},
                NEXT_CURSOR_HEADER: {"schema": {"type": "string"}},
            }
        }
    },
)
async def list_invoices(
    response: Response,
    db: DbSession,
    user_id: CurrentUserId,
    filters: Filters,
    sort: Sort = SortField.ISSUE_DATE,
    order: Order = SortOrder.DESC,
    skip: Skip = 0,
    limit: Limit = DEFAULT_PAGE_SIZE,
    after: Annotated[
        str | None,
        Query(
            max_length=_CURSOR_MAX_LENGTH,
            description="`X-Next-Cursor` of the previous page; use instead of `skip`",
        ),
    ] = None,
) -> Sequence[Invoice]:
    """The user's invoices. `X-Total-Count` holds how many match, whatever the page.

    Two ways to page: `skip` (any page, but a row inserted meanwhile shifts the rest) or
    `after` (keyset: follows the `X-Next-Cursor` header, stable while rows are added)."""
    if after is not None and skip:
        raise ApiError(
            _UNPROCESSABLE,
            Problem(ErrorCode.INVALID_CURSOR, "Use either skip or after, not both"),
        )
    try:
        page = await list_page(
            db, user_id, filters, sort=sort, order=order, skip=skip, limit=limit, after=after
        )
    except InvalidCursor as exc:
        raise ApiError(
            _UNPROCESSABLE,
            Problem(ErrorCode.INVALID_CURSOR, "Invalid cursor for this sort and order"),
        ) from exc
    response.headers[_TOTAL_COUNT_HEADER] = str(page.total)
    if page.next_cursor is not None:
        response.headers[NEXT_CURSOR_HEADER] = page.next_cursor
    return page.rows


@router.get("/{invoice_id}", response_model=InvoiceRead)
async def get_invoice(invoice_id: IdPath, db: DbSession, user_id: CurrentUserId) -> Invoice:
    return await get_owned(db, Invoice, invoice_id, user_id, _NOT_FOUND)


@router.patch("/{invoice_id}", response_model=InvoiceRead)
async def update_invoice(
    invoice_id: IdPath,
    data: InvoiceUpdate,
    db: DbSession,
    user_id: CurrentUserId,
    notify: NotifierDep,
) -> Invoice:
    # Locked: the change is checked against the stored values, which must not move meanwhile.
    invoice = await get_owned(db, Invoice, invoice_id, user_id, _NOT_FOUND, lock=True)
    changes = data.model_dump(exclude_unset=True, exclude={"tax_lines"})
    if data.tax_lines is not None:
        changes["tax_lines"] = data.tax_lines
    try:
        check_status_change(invoice, changes)
    except InvalidStatusChange as exc:
        raise ApiError(
            status.HTTP_409_CONFLICT, Problem(ErrorCode.INVALID_STATUS_CHANGE, str(exc))
        ) from exc
    await _ensure_references(
        db, user_id, changes.get("supplier_id"), changes.get("category_id")
    )
    try:
        check_merged(invoice, changes)
    except InvalidAmounts as exc:
        raise ApiError(_UNPROCESSABLE, Problem(ErrorCode.INVALID_AMOUNTS, str(exc))) from exc
    except InvalidTaxLines as exc:
        raise ApiError(_UNPROCESSABLE, Problem(ErrorCode.INVALID_TAX_LINES, str(exc))) from exc
    except InvalidDueDate as exc:
        raise ApiError(_UNPROCESSABLE, Problem(ErrorCode.INVALID_DUE_DATE, str(exc))) from exc
    await forget_old_changes(db, invoice)
    apply_changes(db, invoice, changes)
    await commit_or_conflict(db, unique=DUPLICATE_INVOICE, foreign_key=REFERENCE_REMOVED)
    await notify.invoice(UPDATED, user_id, invoice)
    return invoice


@router.get("/{invoice_id}/history", response_model=list[InvoiceChangeRead])
async def invoice_history(
    invoice_id: IdPath, db: DbSession, user_id: CurrentUserId
) -> Sequence[InvoiceChange]:
    """What was changed in the invoice by hand, oldest first (the last 500 changes)."""
    invoice = await get_owned(db, Invoice, invoice_id, user_id, _NOT_FOUND)
    changes = await db.scalars(
        select(InvoiceChange)
        .where(InvoiceChange.invoice_id == invoice.id)
        .order_by(InvoiceChange.id.desc())
        .limit(LIST_MAX_ROWS)
    )
    return changes.all()[::-1]


@router.post("/{invoice_id}/review", response_model=InvoiceRead)
async def confirm_invoice(
    invoice_id: IdPath, db: DbSession, user_id: CurrentUserId, notify: NotifierDep
) -> Invoice:
    """The owner looked at an extracted invoice and it is right: it no longer needs review.
    Editing a field (PATCH) clears the flag too."""
    invoice = await get_owned(db, Invoice, invoice_id, user_id, _NOT_FOUND, lock=True)
    if invoice.needs_review:
        confirm(db, invoice)
        await db.commit()
        await notify.invoice(UPDATED, user_id, invoice)
    return invoice


@router.delete("/{invoice_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_invoice(
    invoice_id: IdPath, db: DbSession, user_id: CurrentUserId, notify: NotifierDep
) -> None:
    """Moves the invoice to the trash, where it can be restored for a while."""
    # Locked: two simultaneous deletes must not both move the row to the trash.
    invoice = await get_owned(db, Invoice, invoice_id, user_id, _NOT_FOUND, lock=True)
    await move_to_trash(db, invoice)
    await db.commit()
    await notify.invoice(DELETED, user_id, invoice)
