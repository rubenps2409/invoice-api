from datetime import UTC, datetime

from fastapi import APIRouter, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.dependencies import DbSession, SessionClaims, SessionUser, lock_account
from invoice_api.errors import ApiError, ErrorCode, Problem
from invoice_api.models import AuditEventType, User
from invoice_api.routers.auth import WRONG_CODE, check_current_password, token_for
from invoice_api.schemas.two_factor import (
    RecoveryCodes,
    RecoveryCodesRequest,
    TwoFactorDisable,
    TwoFactorEnable,
    TwoFactorEnabled,
    TwoFactorSetup,
    TwoFactorStatus,
)
from invoice_api.services import audit, totp, two_factor

router = APIRouter(prefix="/auth/2fa", tags=["auth"])

_UNPROCESSABLE = status.HTTP_422_UNPROCESSABLE_CONTENT
_ALREADY_ENABLED = Problem(
    ErrorCode.SECOND_FACTOR_ENABLED, "Two-factor authentication is already enabled"
)
_NOT_ENABLED = Problem(
    ErrorCode.SECOND_FACTOR_NOT_ENABLED, "Two-factor authentication is not enabled"
)


async def _lock_for_setup(db: AsyncSession, user: User) -> None:
    """Hold the account's row and read it again: of two requests at once, neither may
    change the secret of a second factor that the other has just turned on."""
    await lock_account(db, user.id, user.token_version)
    await db.refresh(user)
    if user.totp_enabled_at is not None:
        raise ApiError(status.HTTP_409_CONFLICT, _ALREADY_ENABLED)


@router.get("", response_model=TwoFactorStatus)
async def two_factor_status(user: SessionUser, db: DbSession):
    enabled = user.totp_enabled_at is not None
    return TwoFactorStatus(
        enabled=enabled,
        recovery_codes_left=await two_factor.recovery_codes_left(db, user.id)
        if enabled
        else 0,
    )


@router.post(
    "/setup",
    response_model=TwoFactorSetup,
    responses={409: {"description": "Two-factor authentication is already enabled"}},
)
async def setup(user: SessionUser, db: DbSession):
    """Start enabling the second factor: returns the secret for an authenticator app. It
    only counts once a code from the app is confirmed with `/enable`. Calling this again
    before that replaces the secret."""
    await _lock_for_setup(db, user)
    email = user.email
    secret = await two_factor.start_setup(db, user)
    await db.commit()
    return TwoFactorSetup(
        secret=totp.secret_base32(secret), otpauth_uri=totp.provisioning_uri(secret, email)
    )


@router.post(
    "/enable",
    response_model=TwoFactorEnabled,
    responses={
        409: {"description": "Already enabled"},
        422: {"description": "No setup in progress, or the password or code is wrong"},
    },
)
async def enable(
    data: TwoFactorEnable, user: SessionUser, claims: SessionClaims, db: DbSession
):
    """Confirm the app works by sending a code from it. Returns the recovery codes, once.
    Needs the password, so a stolen session alone cannot lock the owner out. Every other
    session ends, as they were opened without a code; the answer carries a token for this
    one."""
    user_id = user.id
    await check_current_password(db, user, data.password)
    await _lock_for_setup(db, user)
    if user.totp_salt is None or not await two_factor.verify_totp(db, user, data.code):
        raise ApiError(_UNPROCESSABLE, WRONG_CODE)
    user.totp_enabled_at = datetime.now(UTC)
    user.token_version += 1
    codes = await two_factor.issue_recovery_codes(db, user_id)
    await audit.record(db, user_id, AuditEventType.TWO_FACTOR_ENABLED)
    await db.commit()
    token = token_for(user_id, user.token_version, claims.session)
    return TwoFactorEnabled(recovery_codes=codes, **token.model_dump())


@router.post(
    "/disable",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={422: {"description": "Wrong password or code"}},
)
async def disable(data: TwoFactorDisable, user: SessionUser, db: DbSession):
    """Turn the second factor off. Needs the password and a current code (or a recovery
    code), so a stolen session alone cannot remove it."""
    if user.totp_enabled_at is None:
        raise ApiError(status.HTTP_409_CONFLICT, _NOT_ENABLED)
    user_id, token_version = user.id, user.token_version
    await check_current_password(db, user, data.password, data.code)
    await lock_account(db, user_id, token_version)
    await two_factor.disable(db, user_id)
    await audit.record(db, user_id, AuditEventType.TWO_FACTOR_DISABLED)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/recovery-codes",
    response_model=RecoveryCodes,
    responses={422: {"description": "Wrong password or code"}},
)
async def new_recovery_codes(data: RecoveryCodesRequest, user: SessionUser, db: DbSession):
    """A new set of recovery codes: the old ones stop working. Needs a current code (or a
    recovery code) too, or the password alone would be enough to get a second factor."""
    if user.totp_enabled_at is None:
        raise ApiError(status.HTTP_409_CONFLICT, _NOT_ENABLED)
    user_id, token_version = user.id, user.token_version
    await check_current_password(db, user, data.password, data.code)
    await lock_account(db, user_id, token_version)
    codes = await two_factor.issue_recovery_codes(db, user_id)
    await audit.record(db, user_id, AuditEventType.RECOVERY_CODES_RENEWED)
    await db.commit()
    return RecoveryCodes(recovery_codes=codes)
