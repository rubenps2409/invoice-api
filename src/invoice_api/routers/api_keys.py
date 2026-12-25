from fastapi import APIRouter, Response, status
from sqlalchemy import func, select

from invoice_api.config import settings
from invoice_api.constants import LIST_MAX_ROWS
from invoice_api.dependencies import DbSession, IdPath, SessionUser, lock_account
from invoice_api.errors import ApiError, ErrorCode, Problem
from invoice_api.models import ApiKey, AuditEventType
from invoice_api.ownership import get_owned
from invoice_api.routers.auth import check_current_password
from invoice_api.schemas.api_key import ApiKeyCreate, ApiKeyCreated, ApiKeyRead
from invoice_api.services import audit
from invoice_api.services.api_keys import create_key, forget_old_ones, is_active

router = APIRouter(prefix="/api-keys", tags=["api-keys"])


@router.post(
    "",
    response_model=ApiKeyCreated,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {"description": "The user already has the maximum of active keys"},
        422: {"description": "Invalid data, or a wrong password"},
        429: {"description": "Too many wrong passwords"},
    },
)
async def create_api_key(data: ApiKeyCreate, user: SessionUser, db: DbSession):
    """Create a key for a script. The answer carries the key itself: it is not stored and
    cannot be shown again. Use it as a bearer token. A key never reaches the account or
    the keys (those need a session), and a `read` key only does GET. It outlives the session,
    so it needs the password, and it works for 90 days unless told otherwise."""
    user_id, token_version = user.id, user.token_version
    await check_current_password(db, user, data.password)
    await lock_account(db, user_id, token_version)
    await forget_old_ones(db, user_id)
    active = await db.scalar(
        select(func.count()).select_from(ApiKey).where(ApiKey.user_id == user_id, is_active())
    )
    if (active or 0) >= settings.MAX_API_KEYS_PER_USER:
        raise ApiError(
            status.HTTP_409_CONFLICT,
            Problem(ErrorCode.API_KEY_LIMIT, "Too many active API keys, revoke one first"),
        )
    row, key = await create_key(db, user_id, data.name, data.scope, data.expires_in_days)
    await audit.record(db, user_id, AuditEventType.API_KEY_CREATED, data.name)
    await db.commit()
    return ApiKeyCreated(**ApiKeyRead.model_validate(row).model_dump(), key=key)


@router.get("", response_model=list[ApiKeyRead])
async def list_api_keys(user: SessionUser, db: DbSession):
    """Newest first. When there are too many to list, the active ones come before."""
    listed = (
        select(ApiKey.id)
        .where(ApiKey.user_id == user.id)
        .order_by(is_active().desc(), ApiKey.id.desc())
        .limit(LIST_MAX_ROWS)
    )
    rows = await db.scalars(
        select(ApiKey).where(ApiKey.id.in_(listed)).order_by(ApiKey.id.desc())
    )
    return rows.all()


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(key_id: IdPath, user: SessionUser, db: DbSession):
    """Revoke a key: it stops working at once. It stays in the list as revoked."""
    row = await get_owned(db, ApiKey, key_id, user.id, "API key not found")
    if row.revoked_at is None:
        row.revoked_at = func.now()
        await audit.record(db, user.id, AuditEventType.API_KEY_REVOKED, row.name)
        await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
