from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Self, cast

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from invoice_api.models.invoice import INVOICE_MAX_TAGS, INVOICE_TAG_MAX_LENGTH, InvoiceStatus
from invoice_api.schemas.common import (
    TOTALS_TOLERANCE,
    Currency,
    DbId,
    Money,
    Str100,
    reject_nul,
)
from invoice_api.schemas.tax_line import TaxLine, TaxLines, check_tax_lines

_NULLABLE = {"category_id", "due_date"}
_DEFAULT_CURRENCY = "EUR"


def normalize_tag(tag: str) -> str:
    return " ".join(tag.casefold().split())


def _stored_tag(tag: str) -> str:
    # Lower case can be longer ("ß" is "ss"), and PostgreSQL would cut it without a word.
    stored = normalize_tag(reject_nul(tag))
    if len(stored) > INVOICE_TAG_MAX_LENGTH:
        raise ValueError(f"must have at most {INVOICE_TAG_MAX_LENGTH} characters")
    return stored


Tag = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=INVOICE_TAG_MAX_LENGTH),
    AfterValidator(_stored_tag),
]


def _unique_tags(tags: list[str]) -> list[str]:
    return sorted(set(tags))


Tags = Annotated[list[Tag], Field(max_length=INVOICE_MAX_TAGS), AfterValidator(_unique_tags)]


def check_amounts(base: Decimal, tax: Decimal, withholding: Decimal, total: Decimal) -> None:
    """Raise ValueError unless the amounts are coherent.

    A credit note reverses EVERY amount, so base, tax and withholding are either
    all positive or all negative. Without this, a negative withholding would let
    any unmodelled extra amount (say, 45 of non-taxable expenses) be absorbed
    and still add up.
    """
    signs = {(amount > 0) - (amount < 0) for amount in (base, tax, withholding)} - {0}
    if len(signs) > 1:
        raise ValueError(
            "base_amount, tax_amount and withholding_amount must all be positive "
            "or all negative"
        )
    if abs(base + tax - withholding - total) > TOTALS_TOLERANCE:
        raise ValueError(
            "total_amount must equal base_amount + tax_amount - withholding_amount"
        )


def check_due_date(issue_date: date, due_date: date | None) -> None:
    """Raise ValueError if the invoice falls due before it was issued."""
    if due_date is not None and due_date < issue_date:
        raise ValueError("due_date cannot be before issue_date")


class InvoiceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    number: Str100
    supplier_id: DbId
    category_id: DbId | None = None
    base_amount: Money
    tax_amount: Money
    withholding_amount: Money = Field(default=Decimal(0), validate_default=True)
    total_amount: Money
    currency: Currency = _DEFAULT_CURRENCY
    issue_date: date
    due_date: date | None = None
    status: InvoiceStatus = InvoiceStatus.PENDING
    tags: Tags = []
    tax_lines: TaxLines = []  # the tax by rate, if known: it has to add up

    @model_validator(mode="after")
    def _totals_match(self) -> Self:
        check_amounts(
            self.base_amount, self.tax_amount, self.withholding_amount, self.total_amount
        )
        check_tax_lines(self.tax_lines, self.base_amount, self.tax_amount)
        check_due_date(self.issue_date, self.due_date)
        return self


class InvoiceUpdate(BaseModel):
    """PATCH payload: only the fields sent are updated."""

    model_config = ConfigDict(extra="forbid")

    number: Str100 | None = None
    supplier_id: DbId | None = None
    category_id: DbId | None = None  # explicit null clears the category
    base_amount: Money | None = None
    tax_amount: Money | None = None
    withholding_amount: Money | None = None
    total_amount: Money | None = None
    currency: Currency | None = None
    issue_date: date | None = None
    due_date: date | None = None  # explicit null clears it
    status: InvoiceStatus | None = None
    tags: Tags | None = None  # replaces all the tags
    # Replaces the whole breakdown. Left out, the stored one stays, unless the new amounts
    # no longer match it: then it is removed.
    tax_lines: TaxLines | None = None

    @model_validator(mode="after")
    def _validate_patch(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("at least one field must be provided")
        for name in self.model_fields_set - _NULLABLE:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        amounts = (
            self.base_amount,
            self.tax_amount,
            self.withholding_amount,
            self.total_amount,
        )
        # With a partial payload, the router checks against the stored values.
        if None not in amounts:
            check_amounts(*cast(tuple[Decimal, Decimal, Decimal, Decimal], amounts))
        if self.tax_lines and self.base_amount is not None and self.tax_amount is not None:
            check_tax_lines(self.tax_lines, self.base_amount, self.tax_amount)
        if self.issue_date is not None:
            check_due_date(self.issue_date, self.due_date)
        return self


class InvoiceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    number: str
    supplier_id: int
    category_id: int | None
    base_amount: Money
    tax_amount: Money
    withholding_amount: Money
    total_amount: Money
    currency: str
    issue_date: date
    due_date: date | None = None
    paid_at: datetime | None = None
    tags: list[str] = []
    # The tax by rate, highest first. Empty: the breakdown is not known.
    tax_lines: list[TaxLine] = []
    status: InvoiceStatus
    created_at: datetime
    updated_at: datetime
    # Came from an extraction, and whether a person still has to confirm it (and why).
    extracted: bool = False
    needs_review: bool = False
    review_reasons: list[str] = []
    reviewed_at: datetime | None = None


class DuplicateCandidates(BaseModel):
    """Two invoices that look like the same one entered twice."""

    first: InvoiceRead
    second: InvoiceRead


class TrashedInvoice(BaseModel):
    """What a deleted invoice looked like, and until when it can be restored."""

    id: int
    number: str
    supplier_id: int
    total_amount: Money
    currency: str
    issue_date: date
    deleted_at: datetime
    expires_at: datetime


class InvoiceChangeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    field: str
    old_value: str | None
    new_value: str | None
    created_at: datetime


class TagCount(BaseModel):
    tag: str
    count: int
