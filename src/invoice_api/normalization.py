"""Normalisation of tax ids and supplier names (to recognise the same supplier
written in different ways) and reading of the amounts and dates printed in an invoice."""

import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation

from invoice_api.models.supplier import SUPPLIER_TAX_ID_MAX_LENGTH

_TAX_ID_MIN_LENGTH = 5
_TAX_ID_SEPARATORS = re.compile(r"[\s.\-/]")
# Letters/digits with at least one digit: rejects "N/A", "none", "unknown".
_TAX_ID = re.compile(rf"(?=.*\d)[A-Z0-9]{{{_TAX_ID_MIN_LENGTH},{SUPPLIER_TAX_ID_MAX_LENGTH}}}")
_PUNCTUATION = re.compile(r"[^\w\s]")

# Legal forms. They are only dropped from the END of a name, so a name that
# merely starts with one ("Sa Nostra") keeps it.
_LEGAL_SUFFIXES = frozenset(
    {
        "sl",
        "sa",
        "slu",
        "sau",
        "sll",
        "sc",
        "scp",
        "cb",
        "ltd",
        "llc",
        "inc",
        "corp",
        "gmbh",
        "bv",
    }
)


def normalize_tax_id(value: str | None) -> str | None:
    """Canonical form of a NIF/CIF/VAT number, or None if it does not look like one.

    "ES-B65.432.109" and "b 65432109" both become "B65432109".
    """
    if value is None:
        return None
    cleaned = _TAX_ID_SEPARATORS.sub("", value).upper()
    # Spanish VAT numbers carry an "ES" prefix over the 9-character NIF.
    if len(cleaned) == 11 and cleaned.startswith("ES"):
        cleaned = cleaned[2:]
    return cleaned if _TAX_ID.fullmatch(cleaned) else None


def supplier_name_key(name: str) -> str:
    """Comparison key: "ACME, S.L." and "Acme S.L." give the same key.

    Ignores case, accents, punctuation and a trailing legal form.
    """
    # casefold keeps the Turkish dotless "ı" apart from "i", but "I".upper() meets it halfway.
    # Compatibility forms first (a mathematical "𝐀" is an "A"), then the case.
    folded = unicodedata.normalize("NFKD", name).casefold().replace("ı", "i")
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    # Dots go first so initials stay together ("s.l." -> "sl").
    words = _PUNCTUATION.sub(" ", folded.replace(".", "")).split()
    while len(words) > 1 and words[-1] in _LEGAL_SUFFIXES:
        words.pop()
    # A name made only of punctuation still needs a usable key.
    return " ".join(words) or name.casefold().strip()


# A number as printed: digits with "." "," or a quote between them ("1.512,50",
# "1,512.50", "1'512.50"); or groups of three separated by a space ("1 512,50").
_QUOTES = "'’´"
_NUMBER = re.compile(rf"\d(?:[\d.,{_QUOTES}]*\d)?")
_SPACES = r"[ \u00a0\u2009\u202f]"
# With one group and with two (the most a column holds), found at every position: in
# "27 000 127 000" nothing says where the first number ends, so each reading counts.
_SPACE_GROUPED_NUMBERS = [
    re.compile(
        rf"(?<!\d)(?=(\d{{1,3}}(?:{_SPACES}\d{{3}}){{{groups}}}(?:[.,]\d{{1,2}})?)(?!\d))"
    )
    for groups in (1, 2)
]
# One number and nothing else: plain, or in groups of three.
_ONE_NUMBER = re.compile(
    r"\d+(?:[.,]\d+)?|\d{1,3}(?:(?P<sep>[.,])\d{3})(?:(?P=sep)\d{3})*(?:[.,]\d+)?"
)
_CENT = Decimal("0.01")


def _number_values(token: str) -> set[Decimal]:
    """Every value a printed number can mean (the separator may be ambiguous)."""
    separators = [token.rfind("."), token.rfind(",")]
    last = max(separators)
    if last < 0:
        return {Decimal(token)}

    before, after = token[:last], token[last + 1 :]
    digits_before = re.sub(r"[.,]", "", before)
    as_decimal = Decimal(f"{digits_before}.{after}")  # the last separator is the point
    as_thousands = Decimal(f"{digits_before}{after}")  # ... or it only groups digits

    mixed = "." in token and "," in token
    repeated = token.count(token[last]) > 1
    if mixed:
        return {as_decimal}
    if repeated:
        return {as_thousands}
    return {as_decimal, as_thousands} if len(after) == 3 else {as_decimal}


def printed_amounts(text: str) -> set[Decimal]:
    """The numbers in an invoice text, as 2-decimal values.

    Used to check that an amount returned by the model is really printed there
    and was not worked out by the model.
    """
    tokens: list[str] = []
    for found in _NUMBER.findall(text):
        token = re.sub(rf"[{_QUOTES}]", "", found)
        tokens.append(token)
        if not _ONE_NUMBER.fullmatch(token):
            # Maybe a row of a pasted CSV: "100.00,21.00,121.00" is three numbers.
            tokens += [cell for cell in token.split(",") if _ONE_NUMBER.fullmatch(cell)]
    for grouped in _SPACE_GROUPED_NUMBERS:
        tokens += [re.sub(_SPACES, "", token) for token in grouped.findall(text)]
    amounts: set[Decimal] = set()
    for token in tokens:
        for value in _number_values(token):
            try:
                amounts.add(value.quantize(_CENT))
            except InvalidOperation:
                # Too many digits for the decimal context: no invoice amount looks like this
                # (the columns hold 10 digits), and one such token must not fail the request.
                continue
    return amounts


# What goes between the parts of a date. Bounded, so a long blank costs nothing.
_DASHES = r"\-\u2010-\u2015"
_DATE_SEPARATOR = rf"[\s./{_DASHES}年月]{{1,5}}"
_WORD = r"[^\W\d_]{1,12}"
_WORD_GAP = rf"(?:[^\S\n]|[.,'’/{_DASHES}]){{1,4}}"
_SHORT_MONTH = r"[^\W\d_]{3,5}"


def date_is_printed(text: str, day: date) -> bool:
    """Whether the text has this date, in figures or with the month as a word.

    The parts have to be together: the year alone is often in the invoice number too. In
    figures any usual order counts, and a month in words is not read (it can be in any
    language), so what this finds is a wrong day or a wrong year.
    """
    d, m, long_year = rf"0?{day.day}", rf"0?{day.month}", str(day.year)
    short_year = f"{day.year % 100:02d}"
    year = f"(?:{long_year}|{short_year})"
    sep = _DATE_SEPARATOR
    forms = (
        f"{d}{sep}{m}{sep}{year}",
        f"{m}{sep}{d}{sep}{year}",
        f"{year}{sep}{m}{sep}{d}",
        # "12 de marzo de 2026", "3rd of March 2026", "12-mar-2026"
        f"{d}(?:{_WORD_GAP})?{_WORD}(?:{_WORD_GAP}{_WORD}){{0,3}}(?:{_WORD_GAP})?{long_year}",
        # "05-mar-26", "05 MAR 26"
        f"{d}[{_DASHES}]{_WORD}[{_DASHES}]{short_year}",
        rf"{d} {_SHORT_MONTH} {short_year}(?![.,]\d)",
        # "March 3, 2026", "Mar-03-2026"
        rf"{_WORD}{_WORD_GAP}{d}(?:st|nd|rd|th)?[\s,.]{{1,3}}{long_year}",
        f"{_WORD}[{_DASHES}]{d}[{_DASHES}]{long_year}",
        # "2026-Mar-03", "2026. március 3."
        f"{long_year}[{_DASHES}]{_WORD}[{_DASHES}]{d}",
        rf"{long_year}\. {_WORD} {d}",
        f"{day:%Y%m%d}",
    )
    return re.search(rf"(?<!\d)(?:{'|'.join(forms)})(?!\d)", text) is not None
