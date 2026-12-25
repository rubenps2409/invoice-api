from datetime import date
from decimal import Decimal
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    ValidatorFunctionWrapHandler,
    WrapValidator,
    model_validator,
)

from invoice_api.config import settings
from invoice_api.errors import ErrorCode
from invoice_api.models.invoice_tax_line import INVOICE_MAX_TAX_LINES
from invoice_api.normalization import normalize_tax_id
from invoice_api.schemas.common import Currency, Money, Str100, Str255, reject_nul
from invoice_api.schemas.invoice import InvoiceRead, check_amounts
from invoice_api.schemas.tax_line import TaxLine, adds_up, by_rate


def _tax_id_or_none(value: object) -> str | None:
    return normalize_tax_id(value) if isinstance(value, str) else None


def _none_if_blank(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


# The tax id only helps to recognise the supplier, so a malformed one is dropped
# (the supplier is then matched by name) instead of rejecting the whole invoice.
OptionalTaxId = Annotated[str | None, BeforeValidator(_tax_id_or_none)]


class _ExtractedTaxLine(TaxLine):
    model_config = ConfigDict(extra="ignore")


def _add_up_same_rates(lines: list[TaxLine]) -> list[TaxLine]:
    """The model may give a line for each item of the invoice instead of one per rate."""
    totals: dict[Decimal, tuple[Decimal, Decimal]] = {}
    for line in lines:
        base, tax = totals.get(line.rate, (Decimal(0), Decimal(0)))
        totals[line.rate] = (base + line.base_amount, tax + line.tax_amount)
    if len(totals) > INVOICE_MAX_TAX_LINES:
        raise ValueError("too many rates")
    return by_rate(
        [TaxLine(rate=r, base_amount=b, tax_amount=t) for r, (b, t) in totals.items()]
    )


def _none_if_unusable(
    value: object, handler: ValidatorFunctionWrapHandler
) -> list[TaxLine] | None:
    if value is None:
        return []
    try:
        return handler(value)
    except ValidationError:
        return None


# The invoice is worth storing without its breakdown, so one that cannot be read is dropped
# (None, which asks for a review) instead of rejecting everything.
_OptionalTaxLines = Annotated[
    list[_ExtractedTaxLine] | None,
    AfterValidator(_add_up_same_rates),
    WrapValidator(_none_if_unusable),
]


class ExtractedInvoice(BaseModel):
    """Contract for what the LLM must return. If it does not validate, nothing
    is saved."""

    # Unknown keys are ignored: the service only reads the fields below.
    model_config = ConfigDict(extra="ignore")

    supplier_name: Str255
    supplier_tax_id: OptionalTaxId = None
    invoice_number: Str100
    issue_date: date
    base_amount: Money
    tax_amount: Money
    # No withholding is by far the common case; if the model leaves it out when
    # the invoice has one, the totals check fails and nothing is saved.
    withholding_amount: Money = Field(default=Decimal(0), validate_default=True)
    total_amount: Money
    # One per tax rate. Empty: the invoice does not print it. None: what the model gave
    # cannot be used, because it does not add up or is not a breakdown.
    tax_lines: _OptionalTaxLines = []
    # Required: a currency is never assumed (a bare "$" could be many).
    currency: Currency
    category_name: Annotated[Str100 | None, BeforeValidator(_none_if_blank)] = None

    @model_validator(mode="after")
    def _totals_match(self) -> Self:
        check_amounts(
            self.base_amount, self.tax_amount, self.withholding_amount, self.total_amount
        )
        if self.tax_lines and not adds_up(self.tax_lines, self.base_amount, self.tax_amount):
            self.tax_lines = None
        return self


InvoiceText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=settings.MAX_INVOICE_TEXT_CHARS
    ),
    AfterValidator(reject_nul),
]


class ExtractionRequest(BaseModel):
    """Body of the extraction endpoint. The size limit bounds the cost of a call."""

    model_config = ConfigDict(extra="forbid")

    text: InvoiceText


class BatchExtractionRequest(BaseModel):
    """Several invoice texts in one request. The count bounds the cost of a call."""

    model_config = ConfigDict(extra="forbid")

    texts: Annotated[
        list[InvoiceText], Field(min_length=1, max_length=settings.MAX_BATCH_ITEMS)
    ]


class BatchItemResult(BaseModel):
    """What happened to one text: the same outcome its own request would have had."""

    index: int
    status_code: int
    replay: bool = False
    invoice: InvoiceRead | None = None
    code: ErrorCode | None = None
    detail: str | None = None


class BatchExtractionResult(BaseModel):
    results: list[BatchItemResult]
