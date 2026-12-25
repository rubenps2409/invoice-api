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
from decimal import Decimal
from enum import StrEnum

from invoice_api.normalization import date_is_printed, printed_amounts
from invoice_api.schemas.extraction import ExtractedInvoice
from invoice_api.schemas.tax_line import TaxLine

# Nothing in this API predates it, and a date a day or two ahead is a time-zone slip.
_EARLIEST_PLAUSIBLE = date(2000, 1, 1)
_FUTURE_TOLERANCE = timedelta(days=2)
# A tax worked out item by item drifts a few cents from the rate of the whole base.
_RATE_TOLERANCE = Decimal("0.05")
_CENT = Decimal("0.01")


class ReviewReason(StrEnum):
    # The model needed a second try: its first answer was invalid.
    RETRIED = "retried"
    # The file was a scan: there is no text to check the figures against.
    SCANNED = "scanned"
    NUMBER_NOT_PRINTED = "number_not_printed"
    TAX_ID_NOT_PRINTED = "tax_id_not_printed"
    # The amount is not among the figures printed in the text: the model added or computed it
    # (mixed tax rates summed, say). The total itself is already required to be printed.
    BASE_NOT_PRINTED = "base_not_printed"
    TAX_NOT_PRINTED = "tax_not_printed"
    WITHHOLDING_NOT_PRINTED = "withholding_not_printed"
    # The breakdown by tax rate was not usable and is not stored, or a tax is not its rate
    # of its base.
    TAX_BREAKDOWN_INCONSISTENT = "tax_breakdown_inconsistent"
    # A rate, or a figure of an invoice with several, is not in the text.
    TAX_BREAKDOWN_NOT_PRINTED = "tax_breakdown_not_printed"
    DATE_NOT_PRINTED = "date_not_printed"
    DATE_IMPLAUSIBLE = "date_implausible"
    # The text names a currency (a code or a symbol) and it is not the one returned.
    CURRENCY_MISMATCH = "currency_mismatch"
    # Another live invoice of the same supplier has the same total a few days apart.
    # Added when the invoice is stored (it needs the database), not by review_reasons().
    POSSIBLE_DUPLICATE = "possible_duplicate"
    # The supplier had no tax id and got the one of this invoice. Same as above.
    TAX_ID_LEARNED = "tax_id_learned"


_SYMBOL_CURRENCIES = {
    "€": {"EUR"},
    "£": {"GBP"},
    "¥": {"JPY", "CNY"},
    # A bare dollar sign is not enough to tell the dollars apart.
    "$": {"USD", "CAD", "AUD", "NZD", "MXN", "ARS", "CLP", "COP", "SGD", "HKD"},
}
_CODES = (
    "EUR USD GBP CHF JPY CNY CAD AUD NZD SEK NOK DKK PLN CZK HUF RON BGN MXN BRL ARS CLP "
    "COP INR TRY ZAR AED SGD HKD"
).split()
_CODE_PATTERN = re.compile(rf"(?<![A-Za-z])({'|'.join(_CODES)})(?![A-Za-z])")


def _has_symbol(text: str, symbol: str) -> bool:
    """A bare sign: not the tail of R$, NT$, US$ and the like."""
    return re.search(rf"(?<![A-Za-z]){re.escape(symbol)}", text) is not None


def currency_contradicts(text: str, currency: str) -> bool:
    """True if the text names currencies and the returned one is not among them. A text
    that names none says nothing: it is not a contradiction."""
    if any(
        meant == {currency} and _has_symbol(text, symbol)
        for symbol, meant in _SYMBOL_CURRENCIES.items()
    ):
        return False  # its own sign is there; a code can also be a word (RON, CAD, COP)
    codes = set(_CODE_PATTERN.findall(text))
    if not codes and re.search(r"R\$", text):
        codes = {"BRL"}
    if codes:
        return currency not in codes
    named = set().union(
        *(c for symbol, c in _SYMBOL_CURRENCIES.items() if _has_symbol(text, symbol))
    )
    return bool(named) and currency not in named


def _alphanumeric(value: str) -> str:
    """Letters and digits only, upper case: "A-2026/0153" and "a 2026 0153" match."""
    return re.sub(r"[\W_]+", "", value).upper()


def _is_its_rate(line: TaxLine) -> bool:
    return abs(line.base_amount * line.rate / 100 - line.tax_amount) <= _RATE_TOLERANCE


def _lines_are_printed(lines: Sequence[TaxLine], figures: set[Decimal]) -> bool:
    """With one rate its amounts are the base and the tax, which are checked on their own.
    An exempt base may be printed without saying "0%"."""
    wanted = {line.rate.quantize(_CENT) for line in lines if line.rate}
    if len(lines) > 1:
        wanted |= {abs(a) for line in lines for a in (line.base_amount, line.tax_amount) if a}
    return wanted <= figures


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
        if not date_is_printed(text, invoice.issue_date):
            reasons.append(ReviewReason.DATE_NOT_PRINTED)
        if currency_contradicts(text, invoice.currency):
            reasons.append(ReviewReason.CURRENCY_MISMATCH)
        figures = printed_amounts(text)
        lines = invoice.tax_lines or []
        lines_printed = _lines_are_printed(lines, figures)
        for reason, amount in (
            (ReviewReason.BASE_NOT_PRINTED, invoice.base_amount),
            (ReviewReason.TAX_NOT_PRINTED, invoice.tax_amount),
            (ReviewReason.WITHHOLDING_NOT_PRINTED, invoice.withholding_amount),
        ):
            # A base or a tax that is the sum of the printed ones of each rate is explained.
            explained = (
                len(lines) > 1
                and lines_printed
                and reason is not ReviewReason.WITHHOLDING_NOT_PRINTED
            )
            if amount and abs(amount) not in figures and not explained:
                reasons.append(reason)
        if not lines_printed:
            reasons.append(ReviewReason.TAX_BREAKDOWN_NOT_PRINTED)
    if invoice.tax_lines is None or not all(map(_is_its_rate, invoice.tax_lines)):
        reasons.append(ReviewReason.TAX_BREAKDOWN_INCONSISTENT)
    if not _EARLIEST_PLAUSIBLE <= invoice.issue_date <= today + _FUTURE_TOLERANCE:
        reasons.append(ReviewReason.DATE_IMPLAUSIBLE)
    return [reason.value for reason in reasons]


def describe(reasons: Sequence[str]) -> str:
    return ", ".join(reasons) if reasons else "none"
