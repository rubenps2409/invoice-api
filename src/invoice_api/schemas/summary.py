from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, PlainSerializer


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


class InvoiceSummary(BaseModel):
    currencies: list[CurrencySummary]
