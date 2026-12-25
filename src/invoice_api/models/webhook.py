from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from invoice_api.models.base import Base

WEBHOOK_URL_MAX_LENGTH = 500
WEBHOOK_EVENT_MAX_LENGTH = 30
WEBHOOK_SALT_LENGTH = 32  # 16 random bytes in hex


class Webhook(Base):
    """An address that is told when something happens to the user's invoices. The signing
    secret is not stored: it is derived from SECRET_KEY and the salt, and shown once."""

    __tablename__ = "webhooks"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    url: Mapped[str] = mapped_column(String(WEBHOOK_URL_MAX_LENGTH))
    events: Mapped[list[str]] = mapped_column(ARRAY(String(WEBHOOK_EVENT_MAX_LENGTH)))
    salt: Mapped[str] = mapped_column(String(WEBHOOK_SALT_LENGTH))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Deliveries that failed one after another. Too many switch the webhook off.
    consecutive_failures: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_delivery_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status_code: Mapped[int | None] = mapped_column(Integer)
