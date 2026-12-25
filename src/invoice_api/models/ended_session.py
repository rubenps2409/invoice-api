from datetime import datetime

from sqlalchemy import DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from invoice_api.models.base import Base

ENDED_SESSION_EXPIRES_INDEX = "ix_ended_sessions_expires_at"
SESSION_ID_LENGTH = 32  # a UUID in hexadecimal


class EndedSession(Base):
    """A session that was signed out before its tokens expired. Its tokens are refused while
    the row exists; after `expires_at` none of them can be valid, and it is deleted."""

    __tablename__ = "ended_sessions"

    session_id: Mapped[str] = mapped_column(String(SESSION_ID_LENGTH), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index(ENDED_SESSION_EXPIRES_INDEX, "expires_at"),)
