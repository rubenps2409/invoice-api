"""Read-only views over the user's invoices: tags, duplicates, totals and exports."""

import asyncio
import csv
import io
import json
import re
from collections.abc import Sequence

from fastapi import APIRouter, Response
from sqlalchemy import Row

from invoice_api.constants import LIST_MAX_ROWS
from invoice_api.dependencies import CurrentUserId, DbSession, OneExport
from invoice_api.routers.invoice_params import Filters, Order, Sort
from invoice_api.schemas.invoice import DuplicateCandidates, InvoiceRead, TagCount
from invoice_api.schemas.summary import InvoiceSummary
from invoice_api.services import invoice_queries, tax_lines
from invoice_api.services.duplicates import find_pairs
from invoice_api.services.invoice_queries import SortField, SortOrder

router = APIRouter(prefix="/invoices", tags=["invoices"])


@router.get("/tags")
async def list_tags(db: DbSession, user_id: CurrentUserId) -> list[TagCount]:
    """Every tag the user has used, with how many invoices carry it."""
    rows = await invoice_queries.tag_counts(db, user_id, LIST_MAX_ROWS)
    return [TagCount(tag=tag, count=count) for tag, count in rows]


@router.get("/duplicates")
async def list_possible_duplicates(
    db: DbSession, user_id: CurrentUserId
) -> list[DuplicateCandidates]:
    """Pairs of invoices with the same supplier, currency and total, issued within 7 days of
    each other under different numbers. Cancelled invoices are ignored. At most 100 pairs."""
    pairs = await find_pairs(db, user_id)
    return [DuplicateCandidates(first=a, second=b) for a, b in pairs]


@router.get("/summary")
async def summarize_invoices(
    db: DbSession, user_id: CurrentUserId, filters: Filters
) -> InvoiceSummary:
    """Totals per currency (never mixed), per category, month of issue and tax rate."""
    return await invoice_queries.summarize(db, user_id, filters)


_CSV_COLUMNS = (
    "number",
    "issue_date",
    "supplier",
    "supplier_tax_id",
    "category",
    "currency",
    "base_amount",
    "tax_amount",
    "withholding_amount",
    "total_amount",
    "status",
    "needs_review",
    "due_date",
    "paid_at",
    "tags",
    "tax_breakdown",
)
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
# Where a spreadsheet may start another cell inside this one. In Spain and much of Europe it
# splits a CSV at the semicolons, so "Acme;=1+1" is a formula in a cell of its own there.
_CELL_INSIDE = re.compile(r"([;\t\r\n])(?=[\s\"]*[=+\-@])")


def _csv_text(value: str | None) -> str:
    """A text cell that a spreadsheet will not run as a formula (CSV injection): a supplier
    called "=HYPERLINK(...)" must stay text when the file is opened."""
    if not value:
        return ""
    value = _CELL_INSIDE.sub(r"\1'", value)
    return f"'{value}" if value.startswith(_FORMULA_STARTS) else value


def _download(content: str, media_type: str, filename: str) -> Response:
    return Response(
        content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _as_csv(rows: Sequence[Row]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(_CSV_COLUMNS)
    for invoice, supplier_name, tax_id, category_name in rows:
        writer.writerow(
            [
                _csv_text(invoice.number),
                invoice.issue_date.isoformat(),
                _csv_text(supplier_name),
                _csv_text(tax_id),
                _csv_text(category_name),
                invoice.currency,
                invoice.base_amount,
                invoice.tax_amount,
                invoice.withholding_amount,
                invoice.total_amount,
                invoice.status.value,
                "yes" if invoice.needs_review else "no",
                invoice.due_date.isoformat() if invoice.due_date else "",
                invoice.paid_at.isoformat() if invoice.paid_at else "",
                _csv_text(" ".join(invoice.tags)),
                tax_lines.as_text(tax_lines.lines_of(invoice)),
            ]
        )
    # A byte-order mark so a spreadsheet reads the accents as UTF-8.
    return "\ufeff" + out.getvalue()


def _as_json(rows: Sequence[Row]) -> str:
    items = []
    for invoice, supplier_name, tax_id, category_name in rows:
        item = InvoiceRead.model_validate(invoice).model_dump(
            mode="json", exclude={"extracted", "review_reasons"}
        )
        item.update(supplier=supplier_name, supplier_tax_id=tax_id, category=category_name)
        items.append(item)
    return json.dumps(items, ensure_ascii=False, indent=2)


@router.get("/export.csv", response_class=Response, dependencies=[OneExport])
async def export_invoices_csv(
    db: DbSession,
    user_id: CurrentUserId,
    filters: Filters,
    sort: Sort = SortField.ISSUE_DATE,
    order: Order = SortOrder.DESC,
) -> Response:
    """The matching invoices as a CSV file (at most 10 000 rows), for a spreadsheet."""
    rows = await invoice_queries.export_rows(db, user_id, filters, sort, order)
    content = await asyncio.to_thread(_as_csv, rows)
    return _download(content, "text/csv; charset=utf-8", "invoices.csv")


@router.get("/export.json", response_class=Response, dependencies=[OneExport])
async def export_invoices_json(
    db: DbSession,
    user_id: CurrentUserId,
    filters: Filters,
    sort: Sort = SortField.ISSUE_DATE,
    order: Order = SortOrder.DESC,
) -> Response:
    """The matching invoices as a JSON file (at most 10 000), amounts as exact strings."""
    rows = await invoice_queries.export_rows(db, user_id, filters, sort, order)
    content = await asyncio.to_thread(_as_json, rows)
    return _download(content, "application/json", "invoices.json")
