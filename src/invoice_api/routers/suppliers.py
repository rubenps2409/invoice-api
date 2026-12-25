from fastapi import APIRouter, Response, status
from sqlalchemy import select

from invoice_api.constants import DEFAULT_PAGE_SIZE
from invoice_api.db_helpers import commit_or_conflict
from invoice_api.dependencies import CurrentUserId, DbSession, IdPath, Limit, Skip
from invoice_api.errors import ErrorCode, Problem
from invoice_api.models import Supplier
from invoice_api.models.supplier import SUPPLIER_NAME_UNIQUE, SUPPLIER_TAX_ID_UNIQUE
from invoice_api.ownership import get_owned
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
async def create_supplier(data: SupplierCreate, db: DbSession, user_id: CurrentUserId):
    supplier = Supplier(**data.model_dump(), user_id=user_id)
    db.add(supplier)
    await commit_or_conflict(db, unique=_DUPLICATE, constraints=_CONSTRAINTS)
    return supplier


@router.get("", response_model=list[SupplierRead])
async def list_suppliers(
    db: DbSession,
    user_id: CurrentUserId,
    skip: Skip = 0,
    limit: Limit = DEFAULT_PAGE_SIZE,
):
    stmt = (
        select(Supplier)
        .where(Supplier.user_id == user_id)
        .order_by(Supplier.id)
        .offset(skip)
        .limit(limit)
    )
    return (await db.scalars(stmt)).all()


@router.get("/{supplier_id}", response_model=SupplierRead)
async def get_supplier(supplier_id: IdPath, db: DbSession, user_id: CurrentUserId):
    return await get_owned(db, Supplier, supplier_id, user_id, _NOT_FOUND)


@router.put("/{supplier_id}", response_model=SupplierRead)
async def update_supplier(
    supplier_id: IdPath, data: SupplierUpdate, db: DbSession, user_id: CurrentUserId
):
    supplier = await get_owned(db, Supplier, supplier_id, user_id, _NOT_FOUND)
    supplier.name = data.name
    # Omitted means "leave as is"; an explicit null clears it.
    if "tax_id" in data.model_fields_set:
        supplier.tax_id = data.tax_id
    await commit_or_conflict(db, unique=_DUPLICATE, constraints=_CONSTRAINTS)
    return supplier


@router.delete("/{supplier_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_supplier(supplier_id: IdPath, db: DbSession, user_id: CurrentUserId):
    supplier = await get_owned(db, Supplier, supplier_id, user_id, _NOT_FOUND)
    await db.delete(supplier)
    await commit_or_conflict(db, unique=_IN_USE, foreign_key=_IN_USE)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
