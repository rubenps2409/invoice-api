"""The breakdown of an invoice's tax by rate."""

from collections.abc import Sequence
from decimal import Decimal
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    model_validator,
)

from invoice_api.models.invoice_tax_line import (
    INVOICE_MAX_TAX_LINES,
    TAX_LINE_RATE_MAX,
    TAX_LINE_RATE_PRECISION,
    TAX_LINE_RATE_SCALE,
)
from invoice_api.schemas.common import TOTALS_TOLERANCE, Money


def rate_text(rate: Decimal) -> str:
    """Without the zeros the column adds: "21", "5.5"."""
    return format(rate.normalize(), "f")


Rate = Annotated[
    Decimal,
    Field(
        ge=0,
        le=TAX_LINE_RATE_MAX,
        max_digits=TAX_LINE_RATE_PRECISION,
        decimal_places=TAX_LINE_RATE_SCALE,
        allow_inf_nan=False,
    ),
    PlainSerializer(rate_text, return_type=str, when_used="json"),
]


class TaxLine(BaseModel):
    """What the invoice charges at one rate. A base that is exempt goes with rate 0."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    rate: Rate
    base_amount: Money
    tax_amount: Money

    @model_validator(mode="after")
    def _signs_match(self) -> "TaxLine":
        if self.base_amount * self.tax_amount < 0:
            raise ValueError("base_amount and tax_amount must have the same sign")
        return self


def _one_per_rate(lines: list[TaxLine]) -> list[TaxLine]:
    if len({line.rate for line in lines}) != len(lines):
        raise ValueError("each rate can appear only once")
    return by_rate(lines)


def by_rate[T: TaxLine](lines: Sequence[T]) -> list[T]:
    return sorted(lines, key=lambda line: line.rate, reverse=True)


TaxLines = Annotated[
    list[TaxLine], Field(max_length=INVOICE_MAX_TAX_LINES), AfterValidator(_one_per_rate)
]


def adds_up(lines: Sequence[TaxLine], base: Decimal, tax: Decimal) -> bool:
    """Whether the breakdown is that of these amounts. No breakdown says nothing wrong."""
    if not lines:
        return True
    base_gap = abs(sum((line.base_amount for line in lines), Decimal(0)) - base)
    tax_gap = abs(sum((line.tax_amount for line in lines), Decimal(0)) - tax)
    return max(base_gap, tax_gap) <= TOTALS_TOLERANCE


def check_tax_lines(lines: Sequence[TaxLine], base: Decimal, tax: Decimal) -> None:
    if not adds_up(lines, base, tax):
        raise ValueError("tax_lines must add up to base_amount and tax_amount")
