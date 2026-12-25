from fastapi import APIRouter, Response, status
from sqlalchemy import select

from invoice_api.constants import DEFAULT_PAGE_SIZE
from invoice_api.db_helpers import commit_or_conflict
from invoice_api.dependencies import CurrentUserId, DbSession, IdPath, Limit, Skip
from invoice_api.errors import ErrorCode, Problem
from invoice_api.models import Category
from invoice_api.ownership import get_owned
from invoice_api.schemas.category import CategoryCreate, CategoryRead, CategoryUpdate

router = APIRouter(prefix="/categories", tags=["categories"])

_NOT_FOUND = "Category not found"
_DUPLICATE = Problem(ErrorCode.DUPLICATE_CATEGORY, "A category with this name already exists")
_IN_USE = Problem(ErrorCode.IN_USE, "Category is used by invoices and cannot be deleted")


@router.post("", response_model=CategoryRead, status_code=status.HTTP_201_CREATED)
async def create_category(data: CategoryCreate, db: DbSession, user_id: CurrentUserId):
    category = Category(**data.model_dump(), user_id=user_id)
    db.add(category)
    await commit_or_conflict(db, unique=_DUPLICATE)
    return category


@router.get("", response_model=list[CategoryRead])
async def list_categories(
    db: DbSession,
    user_id: CurrentUserId,
    skip: Skip = 0,
    limit: Limit = DEFAULT_PAGE_SIZE,
):
    stmt = (
        select(Category)
        .where(Category.user_id == user_id)
        .order_by(Category.id)
        .offset(skip)
        .limit(limit)
    )
    return (await db.scalars(stmt)).all()


@router.get("/{category_id}", response_model=CategoryRead)
async def get_category(category_id: IdPath, db: DbSession, user_id: CurrentUserId):
    return await get_owned(db, Category, category_id, user_id, _NOT_FOUND)


@router.put("/{category_id}", response_model=CategoryRead)
async def update_category(
    category_id: IdPath, data: CategoryUpdate, db: DbSession, user_id: CurrentUserId
):
    category = await get_owned(db, Category, category_id, user_id, _NOT_FOUND)
    category.name = data.name
    await commit_or_conflict(db, unique=_DUPLICATE)
    return category


@router.delete("/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_category(category_id: IdPath, db: DbSession, user_id: CurrentUserId):
    category = await get_owned(db, Category, category_id, user_id, _NOT_FOUND)
    await db.delete(category)
    await commit_or_conflict(db, unique=_IN_USE, foreign_key=_IN_USE)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
