from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Numeric
from sqlalchemy.orm import Mapped, mapped_column

from invoice_api.models.base import Base
from invoice_api.models.invoice import INVOICE_AMOUNT_PRECISION, INVOICE_AMOUNT_SCALE

TAX_LINE_RATE_CHECK = "rate_is_a_percentage"
TAX_LINE_SIGNS_CHECK = "tax_has_the_sign_of_its_base"
# A percentage with up to three decimals: 21, 5.5, 8.875.
TAX_LINE_RATE_PRECISION = 6
TAX_LINE_RATE_SCALE = 3
TAX_LINE_RATE_MAX = 100
INVOICE_MAX_TAX_LINES = 10


class InvoiceTaxLine(Base):
    """What an invoice charges at one tax rate: the base and its tax. An invoice has one row
    for each rate, or none if its breakdown is not known."""

    __tablename__ = "invoice_tax_lines"

    invoice_id: Mapped[int] = mapped_column(
        ForeignKey("invoices.id", ondelete="CASCADE"), primary_key=True
    )
    rate: Mapped[Decimal] = mapped_column(
        Numeric(TAX_LINE_RATE_PRECISION, TAX_LINE_RATE_SCALE), primary_key=True
    )
    base_amount: Mapped[Decimal] = mapped_column(
        Numeric(INVOICE_AMOUNT_PRECISION, INVOICE_AMOUNT_SCALE)
    )
    tax_amount: Mapped[Decimal] = mapped_column(
        Numeric(INVOICE_AMOUNT_PRECISION, INVOICE_AMOUNT_SCALE)
    )

    __table_args__ = (
        CheckConstraint(
            f"rate >= 0 AND rate <= {TAX_LINE_RATE_MAX}", name=TAX_LINE_RATE_CHECK
        ),
        CheckConstraint("base_amount * tax_amount >= 0", name=TAX_LINE_SIGNS_CHECK),
    )
