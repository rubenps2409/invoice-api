from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from invoice_api.models.base import Base

INVOICE_CHANGE_FIELD_MAX_LENGTH = 50


class InvoiceChange(Base):
    """One field of an invoice that its owner changed: what it was, what it is now.
    The history goes away with the invoice."""

    __tablename__ = "invoice_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(
        ForeignKey("invoices.id", ondelete="CASCADE"), index=True
    )
    field: Mapped[str] = mapped_column(String(INVOICE_CHANGE_FIELD_MAX_LENGTH))
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
