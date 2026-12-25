from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, PlainSerializer

from invoice_api.schemas.tax_line import Rate


def _fixed_point(value: Decimal) -> str:
    return format(value, "f")


# A sum of invoices can have more digits than one invoice column holds, so it is not Money.
Total = Annotated[Decimal, PlainSerializer(_fixed_point, return_type=str, when_used="json")]


class CategoryTotal(BaseModel):
    category_id: int | None
    count: int
    total_amount: Total


class MonthTotal(BaseModel):
    month: str  # YYYY-MM, by issue date
    count: int
    total_amount: Total


class TaxRateTotal(BaseModel):
    """What was charged at one rate. A null rate gathers the invoices without a breakdown,
    so the rows add up to the totals of the currency."""

    rate: Rate | None
    count: int  # invoices
    base_amount: Total
    tax_amount: Total


class CurrencySummary(BaseModel):
    """One currency: amounts in different currencies are never added together."""

    currency: str
    count: int
    base_amount: Total
    tax_amount: Total
    withholding_amount: Total
    total_amount: Total
    by_category: list[CategoryTotal]
    by_month: list[MonthTotal]
    by_tax_rate: list[TaxRateTotal]


class InvoiceSummary(BaseModel):
    currencies: list[CurrencySummary]
