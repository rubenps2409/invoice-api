from collections.abc import Sequence

from fastapi import APIRouter, Response, status

from invoice_api.constants import DEFAULT_PAGE_SIZE, NEXT_CURSOR_HEADER
from invoice_api.db_helpers import commit_or_conflict
from invoice_api.dependencies import AfterId, CurrentUserId, DbSession, IdPath, Limit, Skip
from invoice_api.errors import ErrorCode, Problem
from invoice_api.models import Supplier
from invoice_api.models.supplier import SUPPLIER_NAME_UNIQUE, SUPPLIER_TAX_ID_UNIQUE
from invoice_api.ownership import get_owned, list_owned
from invoice_api.quotas import ensure_room_for_supplier
from invoice_api.schemas.supplier import SupplierCreate, SupplierRead, SupplierUpdate

router = APIRouter(prefix="/suppliers", tags=["suppliers"])

_NOT_FOUND = "Supplier not found"
_DUPLICATE = Problem(ErrorCode.DUPLICATE_SUPPLIER, "A supplier with this name already exists")
_DUPLICATE_TAX_ID = Problem(
    ErrorCode.DUPLICATE_TAX_ID, "A supplier with this tax id already exists"
)
_IN_USE = Problem(ErrorCode.IN_USE, "Supplier is used by invoices and cannot be deleted")

# Suppliers have two unique constraints; each one gets its own message.
_CONSTRAINTS = {
    SUPPLIER_NAME_UNIQUE: _DUPLICATE,
    SUPPLIER_TAX_ID_UNIQUE: _DUPLICATE_TAX_ID,
}


@router.post("", response_model=SupplierRead, status_code=status.HTTP_201_CREATED)
async def create_supplier(
    data: SupplierCreate, db: DbSession, user_id: CurrentUserId
) -> Supplier:
    await ensure_room_for_supplier(db, user_id)
    supplier = Supplier(**data.model_dump(), user_id=user_id)
    db.add(supplier)
    await commit_or_conflict(db, unique=_DUPLICATE, constraints=_CONSTRAINTS)
    return supplier


@router.get(
    "",
    response_model=list[SupplierRead],
    responses={200: {"headers": {NEXT_CURSOR_HEADER: {"schema": {"type": "integer"}}}}},
)
async def list_suppliers(
    response: Response,
    db: DbSession,
    user_id: CurrentUserId,
    skip: Skip = 0,
    limit: Limit = DEFAULT_PAGE_SIZE,
    after: AfterId = None,
) -> Sequence[Supplier]:
    rows = await list_owned(db, Supplier, user_id, skip=skip, limit=limit, after=after)
    if len(rows) == limit:
        response.headers[NEXT_CURSOR_HEADER] = str(rows[-1].id)
    return rows


@router.get("/{supplier_id}", response_model=SupplierRead)
async def get_supplier(supplier_id: IdPath, db: DbSession, user_id: CurrentUserId) -> Supplier:
    return await get_owned(db, Supplier, supplier_id, user_id, _NOT_FOUND)


@router.put("/{supplier_id}", response_model=SupplierRead)
async def update_supplier(
    supplier_id: IdPath, data: SupplierUpdate, db: DbSession, user_id: CurrentUserId
) -> Supplier:
    supplier = await get_owned(db, Supplier, supplier_id, user_id, _NOT_FOUND, lock=True)
    supplier.name = data.name
    # Omitted means "leave as is"; an explicit null clears it.
    if "tax_id" in data.model_fields_set:
        supplier.tax_id = data.tax_id
    await commit_or_conflict(db, unique=_DUPLICATE, constraints=_CONSTRAINTS)
    return supplier


@router.delete("/{supplier_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_supplier(supplier_id: IdPath, db: DbSession, user_id: CurrentUserId) -> None:
    supplier = await get_owned(db, Supplier, supplier_id, user_id, _NOT_FOUND, lock=True)
    await db.delete(supplier)
    await commit_or_conflict(db, unique=_IN_USE, foreign_key=_IN_USE)
