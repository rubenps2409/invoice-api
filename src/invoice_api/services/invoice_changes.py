"""The rules for editing a stored invoice, and the record of what was changed."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.constants import LIST_MAX_ROWS
from invoice_api.models import Invoice, InvoiceChange, InvoiceCorrection, InvoiceStatus
from invoice_api.models.invoice import STATUS_TRANSITIONS
from invoice_api.schemas.invoice import check_amounts, check_due_date

# Fields the model never extracts: changing them says nothing about its accuracy.
_NOT_EXTRACTED = frozenset({"status", "paid_at", "tags", "due_date"})


class InvalidStatusChange(Exception):
    def __init__(self, old: InvoiceStatus, new: InvoiceStatus):
        super().__init__(f"An invoice cannot go from {old.value} to {new.value}")


class InvalidAmounts(ValueError):
    """The amounts would not add up once the change is applied."""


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
            if field not in _NOT_EXTRACTED and getattr(invoice, field) != value
        ]
        db.add_all(InvoiceCorrection(invoice_id=invoice.id, field=f) for f in corrected)
        if corrected and invoice.needs_review:
            mark_reviewed(invoice)

    for field, value in changes.items():
        old = getattr(invoice, field)
        if field != "paid_at" and old != value:
            db.add(
                InvoiceChange(
                    invoice_id=invoice.id,
                    field=field,
                    old_value=_history_text(old),
                    new_value=_history_text(value),
                )
            )
        setattr(invoice, field, value)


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
        return ", ".join(value) or None
    return str(value)
