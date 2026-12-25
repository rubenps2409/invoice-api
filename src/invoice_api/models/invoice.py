from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from invoice_api.models.base import Base

if TYPE_CHECKING:
    from invoice_api.models.category import Category
    from invoice_api.models.invoice_tax_line import InvoiceTaxLine
    from invoice_api.models.supplier import Supplier

INVOICE_NUMBER_UNIQUE = "uq_invoice_user_supplier_number"
# The API already refuses amounts that do not add up (one cent of tolerance); the database
# repeats the rule so no other writer (a script, a future endpoint) can store a broken row.
INVOICE_TOTALS_CHECK = "totals_add_up"
INVOICE_CURRENCY_CHECK = "currency_is_iso_shaped"
INVOICE_DUE_DATE_CHECK = "due_date_not_before_issue_date"
INVOICE_NUMBER_MAX_LENGTH = 100
INVOICE_STATUS_MAX_LENGTH = 20
INVOICE_CURRENCY_LENGTH = 3
INVOICE_SOURCE_HASH_LENGTH = 64  # a hex SHA-256
INVOICE_SOURCE_HASH_INDEX = "ix_invoices_user_id_source_hash"
INVOICE_ISSUE_DATE_INDEX = "ix_invoices_user_id_issue_date_id"
INVOICE_CORRECTION_FIELD_MAX_LENGTH = 30
INVOICE_TAG_MAX_LENGTH = 30
INVOICE_MAX_TAGS = 10
# Amounts: up to 99,999,999.99
INVOICE_AMOUNT_PRECISION = 10
INVOICE_AMOUNT_SCALE = 2


class InvoiceStatus(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    PARTIALLY_PAID = "partially_paid"
    CANCELLED = "cancelled"


# Which status an invoice may move to from each one. Same status is always a no-op.
# A cancelled invoice is final: a mistaken cancellation is fixed by entering a new invoice.
STATUS_TRANSITIONS: dict[InvoiceStatus, frozenset[InvoiceStatus]] = {
    InvoiceStatus.PENDING: frozenset(
        {InvoiceStatus.PARTIALLY_PAID, InvoiceStatus.PAID, InvoiceStatus.CANCELLED}
    ),
    InvoiceStatus.PARTIALLY_PAID: frozenset(
        {InvoiceStatus.PENDING, InvoiceStatus.PAID, InvoiceStatus.CANCELLED}
    ),
    InvoiceStatus.PAID: frozenset({InvoiceStatus.PARTIALLY_PAID, InvoiceStatus.CANCELLED}),
    InvoiceStatus.CANCELLED: frozenset(),
}


class Invoice(Base):
    __tablename__ = "invoices"
    # updated_at is written by the database on UPDATE: read it back with RETURNING, because
    # an expired attribute cannot be reloaded implicitly in async code.
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(INVOICE_NUMBER_MAX_LENGTH))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # clock_timestamp(), not now(): now() is the start of the transaction, so an edit in
    # the same transaction as the insert would not move it.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.clock_timestamp()
    )

    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), index=True)

    base_amount: Mapped[Decimal] = mapped_column(
        Numeric(INVOICE_AMOUNT_PRECISION, INVOICE_AMOUNT_SCALE)
    )

    tax_amount: Mapped[Decimal] = mapped_column(
        Numeric(INVOICE_AMOUNT_PRECISION, INVOICE_AMOUNT_SCALE)
    )

    withholding_amount: Mapped[Decimal] = mapped_column(
        Numeric(INVOICE_AMOUNT_PRECISION, INVOICE_AMOUNT_SCALE)
    )

    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(INVOICE_AMOUNT_PRECISION, INVOICE_AMOUNT_SCALE)
    )

    currency: Mapped[str] = mapped_column(String(INVOICE_CURRENCY_LENGTH))
    issue_date: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date | None] = mapped_column(Date)
    # Free labels of the owner, lower case, without repeats.
    tags: Mapped[list[str]] = mapped_column(
        ARRAY(String(INVOICE_TAG_MAX_LENGTH)), server_default=text("'{}'")
    )
    # Set by the API when the status becomes paid, cleared when it leaves paid.
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[InvoiceStatus] = mapped_column(
        Enum(
            InvoiceStatus,
            native_enum=False,
            length=INVOICE_STATUS_MAX_LENGTH,
            values_callable=lambda e: [m.value for m in e],
        ),
        default=InvoiceStatus.PENDING,
    )

    # What extraction left behind. The text itself is never kept: only a hash of it, so the
    # same text sent twice is answered from the stored invoice without calling the model.
    source_hash: Mapped[str | None] = mapped_column(String(INVOICE_SOURCE_HASH_LENGTH))
    extracted: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # Extractions with something odd (see services/review.py) wait for a person to confirm
    # them, or to correct them; either one clears the flag.
    needs_review: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    review_reasons: Mapped[list[str]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    supplier: Mapped["Supplier"] = relationship(back_populates="invoices", lazy="raise")
    category: Mapped["Category | None"] = relationship(back_populates="invoices", lazy="raise")
    # Always read with the invoice, unlike the other two: it is part of it, not a neighbour.
    tax_lines: Mapped[list["InvoiceTaxLine"]] = relationship(
        order_by="InvoiceTaxLine.rate.desc()",
        lazy="selectin",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    __table_args__ = (
        UniqueConstraint("user_id", "supplier_id", "number", name=INVOICE_NUMBER_UNIQUE),
        CheckConstraint(
            "abs(base_amount + tax_amount - withholding_amount - total_amount) <= 0.01",
            name=INVOICE_TOTALS_CHECK,
        ),
        CheckConstraint(
            "due_date IS NULL OR due_date >= issue_date", name=INVOICE_DUE_DATE_CHECK
        ),
        CheckConstraint(
            f"currency ~ '^[A-Z]{{{INVOICE_CURRENCY_LENGTH}}}$'", name=INVOICE_CURRENCY_CHECK
        ),
        Index(INVOICE_SOURCE_HASH_INDEX, "user_id", "source_hash"),
        # The default list (newest first, one page at a time) reads just this page of the index
        # instead of every invoice of the user (see scripts/explain_queries.py).
        Index(INVOICE_ISSUE_DATE_INDEX, "user_id", "issue_date", "id"),
    )


class InvoiceCorrection(Base):
    """A field of an extracted invoice that its owner changed afterwards: the signal of
    where the model gets it wrong. Only the field name is kept, not either value."""

    __tablename__ = "invoice_corrections"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(
        ForeignKey("invoices.id", ondelete="CASCADE"), index=True
    )
    field: Mapped[str] = mapped_column(String(INVOICE_CORRECTION_FIELD_MAX_LENGTH))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
