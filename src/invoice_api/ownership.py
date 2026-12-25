"""The one place where a row is looked up on behalf of a user."""

from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.errors import ApiError, ErrorCode, Problem
from invoice_api.models import ApiKey, Category, Invoice, InvoiceTrash, Supplier, Webhook

_Owned = ApiKey | Category | Invoice | InvoiceTrash | Supplier | Webhook


async def find_owned[T: _Owned](
    db: AsyncSession, model: type[T], row_id: int, user_id: int, *, lock: bool = False
) -> T | None:
    stmt = select(model).where(model.id == row_id, model.user_id == user_id)
    if lock:
        stmt = stmt.with_for_update()
    return await db.scalar(stmt)


async def get_owned[T: _Owned](
    db: AsyncSession,
    model: type[T],
    row_id: int,
    user_id: int,
    missing: str,
    *,
    lock: bool = False,
) -> T:
    """The user's row, or 404 with `missing`. Another user's row is a 404 as well, so its
    existence is not leaked."""
    row = await find_owned(db, model, row_id, user_id, lock=lock)
    if row is None:
        raise ApiError(status.HTTP_404_NOT_FOUND, Problem(ErrorCode.NOT_FOUND, missing))
    return row
