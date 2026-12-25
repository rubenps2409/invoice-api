"""Ending one session and no other (ending them all is raising `User.token_version`)."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, delete, exists
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.config import settings
from invoice_api.models import EndedSession
from invoice_api.security import SessionInfo


def was_ended(session: SessionInfo) -> ColumnElement[bool]:
    return exists().where(EndedSession.session_id == session.id)


async def end(db: AsyncSession, session: SessionInfo) -> None:
    """The tokens of this session stop working. The caller commits."""
    now = datetime.now(UTC)
    # Twice the life of a token: a renewal may be under way, and its token is newer.
    expires = now + 2 * timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    await db.execute(
        insert(EndedSession)
        .values(session_id=session.id, expires_at=expires)
        .on_conflict_do_nothing()
    )
    await db.execute(delete(EndedSession).where(EndedSession.expires_at < now))
