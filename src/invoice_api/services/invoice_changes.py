"""The rules for editing a stored invoice, and the record of what was changed."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.constants import LIST_MAX_ROWS
from invoice_api.models import Invoice, InvoiceChange, InvoiceCorrection, InvoiceStatus
from invoice_api.models.invoice import STATUS_TRANSITIONS
from invoice_api.schemas.invoice import check_amounts, check_due_date
from invoice_api.schemas.tax_line import TaxLine, adds_up, check_tax_lines
from invoice_api.services import tax_lines

# Fields the model never extracts: changing them says nothing about its accuracy.
_NOT_EXTRACTED = frozenset({"status", "paid_at", "tags", "due_date"})


class InvalidStatusChange(Exception):
    def __init__(self, old: InvoiceStatus, new: InvoiceStatus):
        super().__init__(f"An invoice cannot go from {old.value} to {new.value}")


class InvalidAmounts(ValueError):
    """The amounts would not add up once the change is applied."""


class InvalidTaxLines(ValueError):
    """The breakdown sent is not that of the amounts the invoice would have."""


class InvalidDueDate(ValueError):
    """The due date would be before the issue date once the change is applied."""


def check_status_change(invoice: Invoice, changes: dict[str, Any]) -> None:
    new = changes.get("status")
    if (
        new is not None
        and new != invoice.status
        and new not in STATUS_TRANSITIONS[invoice.status]
    ):
        raise InvalidStatusChange(invoice.status, new)


def _base_and_tax(invoice: Invoice, changes: dict[str, Any]) -> tuple[Decimal, Decimal]:
    return (
        changes.get("base_amount", invoice.base_amount),
        changes.get("tax_amount", invoice.tax_amount),
    )


def _value(invoice: Invoice, field: str) -> Any:
    return tax_lines.lines_of(invoice) if field == "tax_lines" else getattr(invoice, field)


def check_merged(invoice: Invoice, changes: dict[str, Any]) -> None:
    """The request schema only sees the request's own fields: check them together with the
    ones the invoice keeps."""
    try:
        check_amounts(
            changes.get("base_amount", invoice.base_amount),
            changes.get("tax_amount", invoice.tax_amount),
            changes.get("withholding_amount", invoice.withholding_amount),
            changes.get("total_amount", invoice.total_amount),
        )
    except ValueError as exc:
        raise InvalidAmounts(str(exc)) from exc
    if "tax_lines" in changes:
        try:
            check_tax_lines(changes["tax_lines"], *_base_and_tax(invoice, changes))
        except ValueError as exc:
            raise InvalidTaxLines(str(exc)) from exc
    try:
        check_due_date(
            changes.get("issue_date", invoice.issue_date),
            changes.get("due_date", invoice.due_date),
        )
    except ValueError as exc:
        raise InvalidDueDate(str(exc)) from exc


def mark_reviewed(invoice: Invoice) -> None:
    invoice.needs_review = False
    invoice.reviewed_at = datetime.now(UTC)


def apply_changes(db: AsyncSession, invoice: Invoice, changes: dict[str, Any]) -> None:
    """Set the fields and record what changed, in the caller's transaction."""
    new_status = changes.get("status")
    if new_status is not None and new_status != invoice.status:
        paid = new_status is InvoiceStatus.PAID
        changes = {**changes, "paid_at": datetime.now(UTC) if paid else None}

    if invoice.extracted:
        # What the owner had to fix is what the model got wrong (the field names only).
        corrected = [
            field
            for field, value in changes.items()
            if field not in _NOT_EXTRACTED and _value(invoice, field) != value
        ]
        db.add_all(InvoiceCorrection(invoice_id=invoice.id, field=f) for f in corrected)
        if corrected and invoice.needs_review:
            mark_reviewed(invoice)

    if "tax_lines" not in changes and not adds_up(
        tax_lines.lines_of(invoice), *_base_and_tax(invoice, changes)
    ):
        # Whoever changed the amounts said nothing of the breakdown: a wrong one is worse
        # than none.
        changes = {**changes, "tax_lines": []}
    for field, value in changes.items():
        old = _value(invoice, field)
        if field != "paid_at" and old != value:
            db.add(
                InvoiceChange(
                    invoice_id=invoice.id,
                    field=field,
                    old_value=_history_text(old),
                    new_value=_history_text(value),
                )
            )
        if field != "tax_lines":
            setattr(invoice, field, value)
        elif old != value:
            tax_lines.replace(invoice, value)
            # The rows are in another table: on their own they would not move this.
            invoice.updated_at = func.clock_timestamp()


def confirm(db: AsyncSession, invoice: Invoice) -> None:
    """The owner says the extraction is right."""
    mark_reviewed(invoice)
    db.add(
        InvoiceChange(
            invoice_id=invoice.id, field="needs_review", old_value="True", new_value="False"
        )
    )


async def forget_old_changes(db: AsyncSession, invoice: Invoice) -> None:
    """Keep what the history shows, the newest changes of an invoice: editing one in a loop
    must not fill the table. Called before adding new ones, in the same transaction."""
    for model in (InvoiceChange, InvoiceCorrection):
        same_invoice = model.invoice_id == invoice.id
        oldest = (
            select(model.id)
            .where(same_invoice)
            .order_by(model.id.desc())
            .offset(LIST_MAX_ROWS)
        )
        await db.execute(delete(model).where(same_invoice, model.id.in_(oldest)))


def _history_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, list):
        if value and isinstance(value[0], TaxLine):
            return tax_lines.as_text(value)
        return ", ".join(value) or None
    return str(value)
