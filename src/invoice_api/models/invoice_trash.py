from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from invoice_api.models.base import Base


class InvoiceTrash(Base):
    """A deleted invoice, kept for a while so it can be restored.

    The invoice row itself is really deleted (so every query on `invoices`, the unique
    constraint and the foreign keys keep working untouched); what it contained is kept here
    as JSON until it is restored or purged. There is no foreign key to the supplier or the
    category: they may be deleted meanwhile, and restoring checks that they still exist.
    """

    __tablename__ = "invoice_trash"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
