from collections.abc import Mapping
from typing import NoReturn

from fastapi import status
from psycopg.errors import ForeignKeyViolation, UniqueViolation
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.errors import ApiError, Problem


def _raise_conflict(problem: Problem) -> NoReturn:
    raise ApiError(status.HTTP_409_CONFLICT, problem)


async def commit_or_conflict(
    db: AsyncSession,
    *,
    unique: Problem,
    foreign_key: Problem | None = None,
    constraints: Mapping[str, Problem] | None = None,
) -> None:
    """Commit, translating *expected* integrity errors into 409 Conflict.

    - UniqueViolation -> 409 with `unique`, or with the entry of
      `constraints` for the violated constraint when a table has several.
    - ForeignKeyViolation -> 409 with `foreign_key` (if given).
    Any other error is re-raised: it is a real bug and should surface as a 500.
    """
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        cause = exc.orig
        if isinstance(cause, UniqueViolation):
            constraint = cause.diag.constraint_name
            _raise_conflict((constraints or {}).get(constraint or "", unique))
        if isinstance(cause, ForeignKeyViolation) and foreign_key is not None:
            _raise_conflict(foreign_key)
        raise
