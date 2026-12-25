"""The rules of the invoice schemas at their exact boundaries (no database)."""

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from invoice_api.models import InvoiceStatus
from invoice_api.schemas.invoice import (
    InvoiceCreate,
    InvoiceUpdate,
    check_amounts,
    check_due_date,
)

VALID = {
    "number": "A-1",
    "supplier_id": 1,
    "base_amount": "100.00",
    "tax_amount": "21.00",
    "total_amount": "121.00",
    "issue_date": "2026-03-15",
}


def amounts(*values: str) -> list[Decimal]:
    return [Decimal(v) for v in values]


@pytest.mark.parametrize(
    "values",
    [
        ("100", "21", "0", "121"),
        ("100", "21", "15", "106"),
        ("100", "21", "0", "121.01"),  # exactly one cent apart, either way
        ("100", "21", "0", "120.99"),
        ("-100", "-21", "-15", "-106"),  # a credit note reverses everything
        ("0", "0", "0", "0"),
        ("0.01", "0", "0", "0.01"),
    ],
)
def test_coherent_amounts_are_accepted(values):
    base, tax, withholding, total = amounts(*values)

    check_amounts(base, tax, withholding, total)


@pytest.mark.parametrize(
    ("values", "message"),
    [
        (("100", "21", "0", "121.02"), "must equal"),
        (("100", "21", "0", "120.98"), "must equal"),
        (("100", "21", "15", "136"), "must equal"),  # the withholding is subtracted
        (("100", "-21", "0", "79"), "all be positive"),
        (("100", "21", "-45", "166"), "all be positive"),
        (("-0.01", "1", "0", "0.99"), "all be positive"),
    ],
)
def test_incoherent_amounts_are_refused(values, message):
    base, tax, withholding, total = amounts(*values)

    with pytest.raises(ValueError, match=message):
        check_amounts(base, tax, withholding, total)


def test_an_invoice_may_fall_due_the_day_it_is_issued_but_not_before():
    issued = date(2026, 3, 15)

    check_due_date(issued, issued)
    check_due_date(issued, None)
    with pytest.raises(ValueError, match="due_date"):
        check_due_date(issued, date(2026, 3, 14))


def test_a_new_invoice_has_these_defaults():
    invoice = InvoiceCreate.model_validate(VALID)

    assert invoice.withholding_amount == 0
    assert invoice.currency == "EUR"
    assert invoice.status is InvoiceStatus.PENDING
    assert (invoice.category_id, invoice.due_date, invoice.tags) == (None, None, [])


@pytest.mark.parametrize(
    "change",
    [{"total_amount": "122.00"}, {"due_date": "2026-03-14"}, {"unknown": 1}, {"number": " "}],
)
def test_a_new_invoice_is_checked_as_a_whole(change):
    with pytest.raises(ValidationError):
        InvoiceCreate.model_validate(VALID | change)


def test_tags_are_folded_sorted_and_not_repeated():
    invoice = InvoiceCreate.model_validate(
        VALID | {"tags": ["Travel", " OFFICE  supplies ", "travel"]}
    )

    assert invoice.tags == ["office supplies", "travel"]


@pytest.mark.parametrize("count", [10, 11])
def test_the_number_of_tags_is_capped(count):
    payload = VALID | {"tags": [f"t{n}" for n in range(count)]}

    if count == 10:
        assert len(InvoiceCreate.model_validate(payload).tags) == 10
    else:
        with pytest.raises(ValidationError):
            InvoiceCreate.model_validate(payload)


@pytest.mark.parametrize("field", ["category_id", "due_date"])
def test_only_these_fields_can_be_cleared(field):
    assert InvoiceUpdate.model_validate({field: None}).model_fields_set == {field}


@pytest.mark.parametrize(
    "field",
    sorted(set(InvoiceUpdate.model_fields) - {"category_id", "due_date"}),
)
def test_no_other_field_accepts_null(field):
    with pytest.raises(ValidationError, match="cannot be null"):
        InvoiceUpdate.model_validate({field: None})


def test_an_empty_patch_is_refused():
    with pytest.raises(ValidationError, match="at least one field"):
        InvoiceUpdate.model_validate({})


def test_a_patch_with_every_amount_must_add_up():
    complete = {
        "base_amount": "1.00",
        "tax_amount": "1.00",
        "withholding_amount": "0.00",
        "total_amount": "5.00",
    }

    with pytest.raises(ValidationError, match="must equal"):
        InvoiceUpdate.model_validate(complete)
    # Without one of them only the stored invoice can tell.
    InvoiceUpdate.model_validate({k: v for k, v in complete.items() if k != "tax_amount"})


def test_a_patch_with_both_dates_checks_them():
    with pytest.raises(ValidationError, match="due_date"):
        InvoiceUpdate.model_validate({"issue_date": "2026-03-15", "due_date": "2026-03-14"})
    InvoiceUpdate.model_validate({"due_date": "2020-01-01"})


def test_the_default_withholding_has_the_scale_of_the_column():
    assert str(InvoiceCreate.model_validate(VALID).withholding_amount) == "0.00"


def test_a_tag_can_be_one_letter_and_not_blank():
    assert InvoiceCreate.model_validate({**VALID, "tags": ["A"]}).tags == ["a"]
    with pytest.raises(ValidationError):
        InvoiceCreate.model_validate({**VALID, "tags": ["   "]})
