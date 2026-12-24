"""Signals that an extraction deserves a second look from a person.

A model can return a well-formed, arithmetically consistent invoice that is still
wrong, and nothing in the sum check will say so. These checks do not reject anything:
they only compare what the model returned with the text it was given (is the number it
reports really printed there?) and with common sense (is the date plausible?), and
flag what does not match. The reasons are stable codes, so a client can translate them.
"""

import re
from collections.abc import Sequence
from datetime import date, timedelta
from enum import StrEnum

from invoice_api.schemas.extraction import ExtractedInvoice

# Nothing in this API predates it, and a date a day or two ahead is a time-zone slip.
_EARLIEST_PLAUSIBLE = date(2000, 1, 1)
_FUTURE_TOLERANCE = timedelta(days=2)


class ReviewReason(StrEnum):
    # The model needed a second try: its first answer was invalid.
    RETRIED = "retried"
    # The file was a scan: there is no text to check the figures against.
    SCANNED = "scanned"
    NUMBER_NOT_PRINTED = "number_not_printed"
    TAX_ID_NOT_PRINTED = "tax_id_not_printed"
    DATE_IMPLAUSIBLE = "date_implausible"


def _alphanumeric(value: str) -> str:
    """Letters and digits only, upper case: "A-2026/0153" and "a 2026 0153" match."""
    return re.sub(r"[\W_]+", "", value).upper()


def review_reasons(
    invoice: ExtractedInvoice,
    *,
    text: str | None,
    retried: bool,
    today: date,
) -> list[str]:
    """Why this extraction should be confirmed by a person (empty: nothing odd)."""
    reasons: list[ReviewReason] = []
    if retried:
        reasons.append(ReviewReason.RETRIED)
    if text is None:
        reasons.append(ReviewReason.SCANNED)
    else:
        printed = _alphanumeric(text)
        if _alphanumeric(invoice.invoice_number) not in printed:
            reasons.append(ReviewReason.NUMBER_NOT_PRINTED)
        if invoice.supplier_tax_id and _alphanumeric(invoice.supplier_tax_id) not in printed:
            reasons.append(ReviewReason.TAX_ID_NOT_PRINTED)
    if not _EARLIEST_PLAUSIBLE <= invoice.issue_date <= today + _FUTURE_TOLERANCE:
        reasons.append(ReviewReason.DATE_IMPLAUSIBLE)
    return [reason.value for reason in reasons]


def describe(reasons: Sequence[str]) -> str:
    return ", ".join(reasons) if reasons else "none"
