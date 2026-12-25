from collections.abc import Sequence

from fastapi import APIRouter, Response, status

from invoice_api.constants import DEFAULT_PAGE_SIZE, NEXT_CURSOR_HEADER
from invoice_api.db_helpers import commit_or_conflict
from invoice_api.dependencies import AfterId, CurrentUserId, DbSession, IdPath, Limit, Skip
from invoice_api.errors import ErrorCode, Problem
from invoice_api.models import Category
from invoice_api.ownership import get_owned, list_owned
from invoice_api.quotas import ensure_room_for_category
from invoice_api.schemas.category import CategoryCreate, CategoryRead, CategoryUpdate

router = APIRouter(prefix="/categories", tags=["categories"])

_NOT_FOUND = "Category not found"
_DUPLICATE = Problem(ErrorCode.DUPLICATE_CATEGORY, "A category with this name already exists")
_IN_USE = Problem(ErrorCode.IN_USE, "Category is used by invoices and cannot be deleted")


@router.post("", response_model=CategoryRead, status_code=status.HTTP_201_CREATED)
async def create_category(
    data: CategoryCreate, db: DbSession, user_id: CurrentUserId
) -> Category:
    await ensure_room_for_category(db, user_id)
    category = Category(**data.model_dump(), user_id=user_id)
    db.add(category)
    await commit_or_conflict(db, unique=_DUPLICATE)
    return category


@router.get(
    "",
    response_model=list[CategoryRead],
    responses={200: {"headers": {NEXT_CURSOR_HEADER: {"schema": {"type": "integer"}}}}},
)
async def list_categories(
    response: Response,
    db: DbSession,
    user_id: CurrentUserId,
    skip: Skip = 0,
    limit: Limit = DEFAULT_PAGE_SIZE,
    after: AfterId = None,
) -> Sequence[Category]:
    rows = await list_owned(db, Category, user_id, skip=skip, limit=limit, after=after)
    if len(rows) == limit:
        response.headers[NEXT_CURSOR_HEADER] = str(rows[-1].id)
    return rows


@router.get("/{category_id}", response_model=CategoryRead)
async def get_category(category_id: IdPath, db: DbSession, user_id: CurrentUserId) -> Category:
    return await get_owned(db, Category, category_id, user_id, _NOT_FOUND)


@router.put("/{category_id}", response_model=CategoryRead)
async def update_category(
    category_id: IdPath, data: CategoryUpdate, db: DbSession, user_id: CurrentUserId
) -> Category:
    category = await get_owned(db, Category, category_id, user_id, _NOT_FOUND, lock=True)
    category.name = data.name
    await commit_or_conflict(db, unique=_DUPLICATE)
    return category


@router.delete("/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_category(category_id: IdPath, db: DbSession, user_id: CurrentUserId) -> None:
    category = await get_owned(db, Category, category_id, user_id, _NOT_FOUND, lock=True)
    await db.delete(category)
    await commit_or_conflict(db, unique=_IN_USE, foreign_key=_IN_USE)
