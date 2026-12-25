"""The one place where a row is looked up on behalf of a user."""

from collections.abc import Sequence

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
        # Read again even if the session already has it: a lock on old values is no lock.
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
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


async def list_owned[T: _Owned](
    db: AsyncSession, model: type[T], user_id: int, *, skip: int, limit: int, after: int | None
) -> Sequence[T]:
    """A page of the user's rows in the order they were created. `after` is the id of the
    last row already seen: unlike `skip`, it is not shifted by rows added or deleted."""
    stmt = select(model).where(model.user_id == user_id).order_by(model.id)
    if after is not None:
        stmt = stmt.where(model.id > after)
    return (await db.scalars(stmt.offset(skip).limit(limit))).all()
