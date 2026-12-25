"""Deleted invoices: list them, restore one, forget one for good."""

from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Response, status
from sqlalchemy import select

from invoice_api.config import settings
from invoice_api.constants import LIST_MAX_ROWS
from invoice_api.db_helpers import commit_or_conflict
from invoice_api.dependencies import CurrentUserId, DbSession, IdPath, NotifierDep
from invoice_api.errors import (
    DUPLICATE_INVOICE,
    REFERENCE_REMOVED,
    ApiError,
    ErrorCode,
    Problem,
)
from invoice_api.models import InvoiceTrash
from invoice_api.ownership import get_owned
from invoice_api.schemas.invoice import InvoiceRead, TrashedInvoice
from invoice_api.services.trash import SupplierGone, purge_expired, restore
from invoice_api.services.webhooks import CREATED

router = APIRouter(prefix="/invoices/trash", tags=["invoices"])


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
    return await get_owned(db, InvoiceTrash, trash_id, user_id, "Deleted invoice not found")


@router.get("", response_model=list[TrashedInvoice])
async def list_trash(db: DbSession, user_id: CurrentUserId):
    """Deleted invoices that can still be restored, most recently deleted first."""
    await purge_expired(db, user_id)
    await db.commit()
    items = await db.scalars(
        select(InvoiceTrash)
        .where(InvoiceTrash.user_id == user_id)
        .order_by(InvoiceTrash.deleted_at.desc(), InvoiceTrash.id.desc())
        .limit(LIST_MAX_ROWS)
    )
    return [_trashed(item) for item in items.all()]


@router.post(
    "/{trash_id}/restore",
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
        invoice = await restore(db, user_id, item)
    except SupplierGone as exc:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            Problem(ErrorCode.SUPPLIER_GONE, "The supplier of this invoice no longer exists"),
        ) from exc
    await commit_or_conflict(db, unique=DUPLICATE_INVOICE, foreign_key=REFERENCE_REMOVED)
    await notify.invoice(CREATED, user_id, invoice)
    return invoice


@router.delete("/{trash_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_from_trash(trash_id: IdPath, db: DbSession, user_id: CurrentUserId):
    """Forget a deleted invoice for good."""
    item = await _get_owned_trash(db, trash_id, user_id)
    await db.delete(item)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
