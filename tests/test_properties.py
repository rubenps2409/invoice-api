"""Property-based tests (Hypothesis): the rules hold for inputs nobody thought of."""

import base64
import contextlib
import json
from decimal import Decimal
from typing import cast

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from invoice_api.models import Invoice
from invoice_api.normalization import normalize_tax_id, printed_amounts, supplier_name_key
from invoice_api.schemas.invoice import check_amounts
from invoice_api.services.invoice_queries import (
    InvalidCursor,
    SortField,
    SortOrder,
    decode_cursor,
    encode_cursor,
)

# Amounts as the API stores them: two decimals, within NUMERIC(10, 2).
cents = st.integers(min_value=-99_999_999, max_value=99_999_999).map(
    lambda n: Decimal(n) / 100
)
positive_cents = st.integers(min_value=0, max_value=99_999_999).map(lambda n: Decimal(n) / 100)


def accepts(*amounts) -> bool:
    try:
        check_amounts(*amounts)
    except ValueError:
        return False
    return True


# --- amounts ----------------------------------------------------------------------------


@given(base=positive_cents, tax=positive_cents, withholding=positive_cents)
def test_amounts_that_add_up_exactly_are_accepted(base, tax, withholding):
    assert accepts(base, tax, withholding, base + tax - withholding)


@given(base=positive_cents, tax=positive_cents, withholding=positive_cents)
def test_one_cent_of_difference_is_tolerated_and_two_are_not(base, tax, withholding):
    total = base + tax - withholding
    assert accepts(base, tax, withholding, total + Decimal("0.01"))
    assert not accepts(base, tax, withholding, total + Decimal("0.02"))


@given(base=positive_cents, tax=positive_cents, withholding=positive_cents)
def test_a_credit_note_reverses_every_amount_or_none(base, tax, withholding):
    total = base + tax - withholding
    assert accepts(-base, -tax, -withholding, -total)


@given(base=st.integers(1, 99_999_999), tax=st.integers(1, 99_999_999))
def test_mixed_signs_are_refused_even_when_the_sum_works(base, tax):
    base, tax = Decimal(base) / 100, Decimal(tax) / 100
    assert not accepts(base, -tax, Decimal(0), base - tax)


@given(a=cents, b=cents, c=cents, d=cents)
def test_the_check_never_raises_anything_but_value_error(a, b, c, d):
    accepts(a, b, c, d)


# --- normalisation -----------------------------------------------------------------------


@given(st.text(max_size=80))
def test_a_tax_id_is_normalised_to_a_fixed_point_or_rejected(value):
    once = normalize_tax_id(value)
    if once is not None:
        assert normalize_tax_id(once) == once
        assert once == once.upper()
        assert not any(ch in once for ch in " .-/")


@given(st.text(max_size=80))
def test_a_supplier_key_is_stable(value):
    key = supplier_name_key(value)
    assert supplier_name_key(key) == key


@given(st.text(alphabet=st.characters(whitelist_categories=("L",)), min_size=1, max_size=20))
def test_case_and_surrounding_spaces_do_not_change_the_key(name):
    assert supplier_name_key(name) == supplier_name_key(f"  {name.upper()} ")


@given(st.text(max_size=300))
def test_reading_amounts_never_crashes_and_gives_two_decimals(text):
    for amount in printed_amounts(text):
        assert amount == amount.quantize(Decimal("0.01"))


@given(amount=st.integers(1, 99_999_999))
def test_a_printed_amount_is_found_in_every_common_notation(amount):
    value = Decimal(amount) / 100
    whole, _, frac = f"{value:.2f}".partition(".")
    grouped = f"{int(whole):,}"
    for text in (
        f"Total {whole}.{frac} EUR",
        f"Total {whole},{frac} EUR",
        f"Total {grouped}.{frac}",
        f"Total {grouped.replace(',', '.')},{frac}",
    ):
        assert value in printed_amounts(text), text


# --- the pagination cursor ----------------------------------------------------------------


def _decodes_or_is_refused(cursor: str, sort=SortField.ISSUE_DATE, order=SortOrder.DESC):
    with contextlib.suppress(InvalidCursor):  # anything else would be a 500
        decode_cursor(cursor, sort, order)


@settings(suppress_health_check=[HealthCheck.too_slow])
@given(st.text(max_size=200))
def test_a_random_cursor_is_never_a_server_error(cursor):
    _decodes_or_is_refused(cursor)


@given(st.binary(max_size=100))
def test_a_random_base64_cursor_is_never_a_server_error(raw):
    _decodes_or_is_refused(base64.urlsafe_b64encode(raw).decode().rstrip("="))


@given(
    value=st.one_of(
        st.none(), st.integers(), st.text(max_size=30), st.lists(st.integers(), max_size=3)
    ),
    last_id=st.one_of(
        st.none(),
        st.integers(),
        st.text(max_size=5),
        st.floats(allow_nan=False, allow_infinity=False),
    ),
    sort=st.sampled_from(["issue_date", "created_at", "total_amount", "number", "other"]),
)
def test_a_well_formed_but_wrong_cursor_is_a_422(value, last_id, sort):
    raw = json.dumps([sort, "desc", value, last_id], allow_nan=False, default=str)
    cursor = base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")
    _decodes_or_is_refused(cursor)


@pytest.mark.parametrize("sort", list(SortField))
def test_a_valid_cursor_round_trips(sort):
    from datetime import UTC, date, datetime
    from types import SimpleNamespace

    invoice = SimpleNamespace(
        id=7,
        issue_date=date(2026, 1, 2),
        created_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        total_amount=Decimal("12.50"),
        number="A-1",
    )

    value, last_id = decode_cursor(
        encode_cursor(sort, SortOrder.ASC, cast(Invoice, invoice)), sort, SortOrder.ASC
    )

    assert last_id == 7
    assert value == getattr(invoice, sort)


def test_a_huge_number_in_the_text_is_ignored_not_a_crash():
    """Found by Hypothesis: 27 digits used to raise decimal.InvalidOperation (a 500)."""
    assert Decimal("1.00") in printed_amounts("100000000000000000000000000 and 1,00")
