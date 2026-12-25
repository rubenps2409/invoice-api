"""Turn an extracted invoice into stored rows for one user."""

import itertools
from collections.abc import Sequence

from psycopg.errors import ForeignKeyViolation, UniqueViolation
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.models import Category, Invoice, InvoiceStatus, Supplier
from invoice_api.models.invoice import INVOICE_NUMBER_UNIQUE
from invoice_api.models.supplier import SUPPLIER_NAME_MAX_LENGTH
from invoice_api.normalization import supplier_name_key
from invoice_api.ownership import find_owned
from invoice_api.schemas.extraction import ExtractedInvoice
from invoice_api.services.duplicates import find_similar
from invoice_api.services.review import ReviewReason
from invoice_api.services.tax_lines import new_rows


class DuplicateInvoiceError(Exception):
    """This user already has an invoice with that number for that supplier."""


async def _find_supplier(
    db: AsyncSession, user_id: int, name: str, tax_id: str | None
) -> Supplier | None:
    """The user's supplier that this name / tax id refers to, if there is one.

    1. Same tax id: the same company, whatever the name says.
    2. Same normalised name ("ACME, S.L." is "Acme S.L."). If both sides have a
       tax id and they differ, they are different companies that share a name.
    """
    if tax_id is not None:
        by_tax_id = await db.scalar(
            select(Supplier).where(Supplier.user_id == user_id, Supplier.tax_id == tax_id)
        )
        if by_tax_id is not None:
            return by_tax_id

    # The name key is computed in Python (see supplier_name_key), so names are compared here.
    result = await db.scalars(
        select(Supplier).where(Supplier.user_id == user_id).order_by(Supplier.id)
    )
    suppliers = result.all()

    key = supplier_name_key(name)
    for supplier in suppliers:
        if supplier_name_key(supplier.name) != key:
            continue
        if tax_id is not None and supplier.tax_id not in (None, tax_id):
            continue
        return supplier
    return None


async def _free_name(db: AsyncSession, user_id: int, name: str, tax_id: str | None) -> str:
    """Supplier names are unique per user. A different company (other tax id) with
    exactly the same name gets its tax id appended so both can exist, and a number too if
    somebody is already called that."""
    candidate = name
    for number in itertools.count(1):
        taken = await db.scalar(
            select(Supplier.id).where(Supplier.user_id == user_id, Supplier.name == candidate)
        )
        if taken is None or tax_id is None:
            break
        suffix = f" ({tax_id})" if number == 1 else f" ({tax_id}) {number}"
        candidate = name[: SUPPLIER_NAME_MAX_LENGTH - len(suffix)] + suffix
    return candidate


# Each new try sees what the one before collided with, so the second is nearly always enough.
_CREATE_ATTEMPTS = 3


async def _create_supplier(
    db: AsyncSession, user_id: int, name: str, tax_id: str | None
) -> Supplier:
    attempts = 0
    while True:
        attempts += 1
        try:
            # A savepoint, so a lost race only undoes this insert, not the request.
            async with db.begin_nested():
                supplier = Supplier(
                    name=await _free_name(db, user_id, name, tax_id),
                    tax_id=tax_id,
                    user_id=user_id,
                )
                db.add(supplier)
            return supplier
        except IntegrityError:
            # Another request created it between our SELECT and INSERT: reuse it. If it is
            # not there, that was another company with the same name: this one needs a new one.
            existing = await _find_supplier(db, user_id, name, tax_id)
            if existing is not None:
                return existing
            if attempts == _CREATE_ATTEMPTS:
                raise


async def _learn_tax_id(db: AsyncSession, supplier: Supplier, tax_id: str) -> Supplier:
    """A supplier we only knew by name has now shown its tax id: remember it."""
    # Read now: the rollback below expires the supplier, and an expired attribute
    # cannot be reloaded implicitly in async code.
    supplier_id, user_id, name = supplier.id, supplier.user_id, supplier.name
    try:
        async with db.begin_nested():
            supplier.tax_id = tax_id
    except IntegrityError:
        # Lost a race: another request gave that tax id to another supplier.
        existing = await _find_supplier(db, user_id, name, tax_id)
        if existing is None or existing.id == supplier_id:
            raise
        return existing
    return supplier


async def _get_or_create_supplier(
    db: AsyncSession, user_id: int, name: str, tax_id: str | None
) -> tuple[Supplier, bool]:
    """The supplier, and whether this invoice gave a tax id to one that had none."""
    while True:
        supplier = await _find_supplier(db, user_id, name, tax_id)
        if supplier is None:
            return await _create_supplier(db, user_id, name, tax_id), False
        if tax_id is None or supplier.tax_id is not None:
            return supplier, False
        # Locked and read again: meanwhile another invoice may have given it the tax id of
        # another company, and then it is not this one. Look again.
        locked = await find_owned(db, Supplier, supplier.id, user_id, lock=True)
        if locked is not None and locked.tax_id is None:
            return await _learn_tax_id(db, locked, tax_id), True


async def _find_category_id(db: AsyncSession, user_id: int, name: str | None) -> int | None:
    if name is None:
        return None
    return await db.scalar(
        select(Category.id).where(Category.user_id == user_id, Category.name == name)
    )


async def create_invoice_from_extraction(
    db: AsyncSession,
    user_id: int,
    extracted: ExtractedInvoice,
    *,
    source_hash: str | None = None,
    review_reasons: Sequence[str] = (),
) -> Invoice:
    """Store the invoice (and its supplier, if new) in ONE transaction.

    Raises DuplicateInvoiceError if the number already exists for the supplier.
    """
    try:
        return await _store(db, user_id, extracted, source_hash, review_reasons)
    except IntegrityError as exc:
        if not isinstance(exc.orig, ForeignKeyViolation):
            raise
        # Its supplier or category was deleted after it was found. The model has been paid
        # for, so look for them again instead of losing what it read.
        return await _store(db, user_id, extracted, source_hash, review_reasons)


async def _store(
    db: AsyncSession,
    user_id: int,
    extracted: ExtractedInvoice,
    source_hash: str | None,
    review_reasons: Sequence[str],
) -> Invoice:
    supplier, learned_tax_id = await _get_or_create_supplier(
        db, user_id, extracted.supplier_name, extracted.supplier_tax_id
    )
    reasons = list(review_reasons)
    if learned_tax_id:
        # From now on that tax id decides whose invoice it is: somebody should look at it.
        reasons.append(ReviewReason.TAX_ID_LEARNED.value)
    if await find_similar(
        db,
        user_id,
        supplier_id=supplier.id,
        currency=extracted.currency,
        total_amount=extracted.total_amount,
        issue_date=extracted.issue_date,
    ):
        reasons.append(ReviewReason.POSSIBLE_DUPLICATE.value)
    invoice = Invoice(
        user_id=user_id,
        supplier_id=supplier.id,
        category_id=await _find_category_id(db, user_id, extracted.category_name),
        number=extracted.invoice_number,
        issue_date=extracted.issue_date,
        base_amount=extracted.base_amount,
        tax_amount=extracted.tax_amount,
        withholding_amount=extracted.withholding_amount,
        total_amount=extracted.total_amount,
        tax_lines=new_rows(extracted.tax_lines or []),
        currency=extracted.currency,
        status=InvoiceStatus.PENDING,
        source_hash=source_hash,
        extracted=True,
        needs_review=bool(reasons),
        review_reasons=reasons,
    )
    db.add(invoice)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        cause = exc.orig
        if (
            isinstance(cause, UniqueViolation)
            and cause.diag.constraint_name == INVOICE_NUMBER_UNIQUE
        ):
            raise DuplicateInvoiceError from exc
        raise
    return invoice
