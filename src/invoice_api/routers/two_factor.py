from datetime import UTC, datetime

from fastapi import APIRouter, Response, status

from invoice_api.dependencies import DbSession, SessionUser
from invoice_api.errors import ApiError, ErrorCode, Problem
from invoice_api.models import AuditEventType
from invoice_api.routers.auth import check_current_password
from invoice_api.schemas.two_factor import (
    RecoveryCodes,
    RecoveryCodesRequest,
    TwoFactorDisable,
    TwoFactorEnable,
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
_WRONG_CODE = Problem(ErrorCode.WRONG_CODE, "Incorrect code")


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
    if user.totp_enabled_at is not None:
        raise ApiError(status.HTTP_409_CONFLICT, _ALREADY_ENABLED)
    email = user.email
    secret = await two_factor.start_setup(db, user)
    await db.commit()
    return TwoFactorSetup(
        secret=totp.secret_base32(secret), otpauth_uri=totp.provisioning_uri(secret, email)
    )


@router.post(
    "/enable",
    response_model=RecoveryCodes,
    responses={
        409: {"description": "Already enabled"},
        422: {"description": "No setup in progress, or the code is wrong"},
    },
)
async def enable(data: TwoFactorEnable, user: SessionUser, db: DbSession):
    """Confirm the app works by sending a code from it. Returns the recovery codes, once."""
    if user.totp_enabled_at is not None:
        raise ApiError(status.HTTP_409_CONFLICT, _ALREADY_ENABLED)
    user_id = user.id
    if user.totp_salt is None or not await two_factor.verify_totp(db, user, data.code):
        raise ApiError(_UNPROCESSABLE, _WRONG_CODE)
    user.totp_enabled_at = datetime.now(UTC)
    codes = await two_factor.issue_recovery_codes(db, user_id)
    await audit.record(db, user_id, AuditEventType.TWO_FACTOR_ENABLED)
    await db.commit()
    return RecoveryCodes(recovery_codes=codes)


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
    user_id = user.id
    await check_current_password(db, user, data.password)
    if not await two_factor.check_second_factor(db, user, data.code):
        await db.rollback()
        raise ApiError(_UNPROCESSABLE, _WRONG_CODE)
    await two_factor.disable(db, user_id)
    await audit.record(db, user_id, AuditEventType.TWO_FACTOR_DISABLED)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/recovery-codes", response_model=RecoveryCodes)
async def new_recovery_codes(data: RecoveryCodesRequest, user: SessionUser, db: DbSession):
    """A new set of recovery codes: the old ones stop working."""
    if user.totp_enabled_at is None:
        raise ApiError(status.HTTP_409_CONFLICT, _NOT_ENABLED)
    user_id = user.id
    await check_current_password(db, user, data.password)
    codes = await two_factor.issue_recovery_codes(db, user_id)
    await audit.record(db, user_id, AuditEventType.RECOVERY_CODES_RENEWED)
    await db.commit()
    return RecoveryCodes(recovery_codes=codes)
