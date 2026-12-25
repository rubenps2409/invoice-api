"""How many rows one user can store, so that no account can fill the database of everybody.

Counted before writing, without a lock: a burst of requests can go over by a few rows, which
is no problem for a limit that is only there to stop a flood.
"""

from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.config import settings
from invoice_api.errors import ApiError, ErrorCode, Problem
from invoice_api.models import Category, Invoice, InvoiceTrash, Supplier
from invoice_api.services.trash import purge_expired

_Stored = type[Category] | type[Invoice] | type[InvoiceTrash] | type[Supplier]


async def _count(db: AsyncSession, user_id: int, model: _Stored) -> int:
    stmt = select(func.count()).select_from(model).where(model.user_id == user_id)
    return await db.scalar(stmt) or 0


def _refuse(detail: str) -> ApiError:
    return ApiError(status.HTTP_409_CONFLICT, Problem(ErrorCode.STORAGE_LIMIT, detail))


async def _count_invoices(db: AsyncSession, user_id: int) -> int:
    # The trash counts, or creating and deleting in a loop would have no limit.
    return await _count(db, user_id, Invoice) + await _count(db, user_id, InvoiceTrash)


async def ensure_room_for_invoice(db: AsyncSession, user_id: int) -> None:
    if await _count_invoices(db, user_id) < settings.MAX_INVOICES_PER_USER:
        return
    # What expired in the trash is only removed when somebody uses the trash.
    await purge_expired(db, user_id)
    if await _count_invoices(db, user_id) >= settings.MAX_INVOICES_PER_USER:
        raise _refuse("Too many invoices stored: delete some and remove them from the trash")


async def ensure_room_for_supplier(db: AsyncSession, user_id: int) -> None:
    if await _count(db, user_id, Supplier) >= settings.MAX_SUPPLIERS_PER_USER:
        raise _refuse("Too many suppliers stored: delete some first")


async def ensure_room_for_category(db: AsyncSession, user_id: int) -> None:
    if await _count(db, user_id, Category) >= settings.MAX_CATEGORIES_PER_USER:
        raise _refuse("Too many categories stored: delete some first")
