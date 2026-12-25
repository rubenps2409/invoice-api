"""The breakdown of a stored invoice's tax: its rows, and what they look like outside."""

from collections.abc import Sequence

from invoice_api.models import Invoice, InvoiceTaxLine
from invoice_api.schemas.tax_line import TaxLine, rate_text


def new_rows(lines: Sequence[TaxLine]) -> list[InvoiceTaxLine]:
    return [
        InvoiceTaxLine(
            rate=line.rate, base_amount=line.base_amount, tax_amount=line.tax_amount
        )
        for line in lines
    ]


def lines_of(invoice: Invoice) -> list[TaxLine]:
    return [TaxLine.model_validate(row) for row in invoice.tax_lines]


def replace(invoice: Invoice, lines: Sequence[TaxLine]) -> None:
    """A rate that stays keeps its row: a new one with the same key would be inserted before
    the old one is deleted."""
    kept = {row.rate: row for row in invoice.tax_lines}
    rows = []
    for new in new_rows(lines):
        row = kept.get(new.rate, new)
        row.base_amount, row.tax_amount = new.base_amount, new.tax_amount
        rows.append(row)
    invoice.tax_lines = rows


def as_text(lines: Sequence[TaxLine]) -> str:
    """For a cell or the history: "21% 100.00 + 21.00 | 10% 50.00 + 5.00"."""
    return " | ".join(
        f"{rate_text(line.rate)}% {line.base_amount} + {line.tax_amount}" for line in lines
    )
