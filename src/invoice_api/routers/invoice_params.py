"""The query parameters that the invoice list, the summary and the exports share."""

from datetime import date
from typing import Annotated

from fastapi import Depends, Query, status

from invoice_api.errors import ApiError, ErrorCode, Problem
from invoice_api.models import InvoiceStatus
from invoice_api.models.invoice import INVOICE_MAX_TAGS
from invoice_api.schemas.common import DbId, Money, NoNul
from invoice_api.schemas.invoice import normalize_tag
from invoice_api.services.invoice_queries import InvoiceFilter, SortField, SortOrder

_SEARCH_MAX_LENGTH = 100


def _invalid(detail: str) -> ApiError:
    return ApiError(
        status.HTTP_422_UNPROCESSABLE_CONTENT, Problem(ErrorCode.INVALID_FILTER, detail)
    )


def _filters(
    supplier_id: DbId | None = None,
    category_id: DbId | None = None,
    status_: Annotated[
        list[InvoiceStatus] | None,
        Query(alias="status", description="Repeat it to accept several statuses"),
    ] = None,
    needs_review: bool | None = None,
    tag: Annotated[
        list[NoNul] | None,
        Query(max_length=INVOICE_MAX_TAGS, description="Repeat it to require several tags"),
    ] = None,
    overdue: Annotated[
        bool | None,
        Query(description="True: past its due date and not paid or cancelled"),
    ] = None,
    date_from: date | None = None,
    date_to: date | None = None,
    min_total: Annotated[Money | None, Query(description="total_amount >= this")] = None,
    max_total: Annotated[Money | None, Query(description="total_amount <= this")] = None,
    q: Annotated[
        NoNul | None,
        Query(max_length=_SEARCH_MAX_LENGTH, description="Number or supplier name"),
    ] = None,
) -> InvoiceFilter:
    if date_from and date_to and date_from > date_to:
        raise _invalid("date_from must be <= date_to")
    if min_total is not None and max_total is not None and min_total > max_total:
        raise _invalid("min_total must be <= max_total")
    return InvoiceFilter(
        supplier_id=supplier_id,
        category_id=category_id,
        statuses=status_,
        needs_review=needs_review,
        tags=sorted({normalize_tag(t) for t in tag}) if tag else None,
        overdue=overdue,
        date_from=date_from,
        date_to=date_to,
        min_total=min_total,
        max_total=max_total,
        q=q.strip() if q else None,
    )


Filters = Annotated[InvoiceFilter, Depends(_filters)]
Sort = Annotated[SortField, Query()]
Order = Annotated[SortOrder, Query()]
