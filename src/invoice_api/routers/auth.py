from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Form, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.config import settings
from invoice_api.db_helpers import commit_or_conflict
from invoice_api.dependencies import (
    ClientIp,
    DbSession,
    SessionClaims,
    SessionUser,
    lock_account,
)
from invoice_api.errors import ApiError, ErrorCode, Problem, retry_later, unauthorized
from invoice_api.models import ApiKey, AuditEventType, TokenPurpose, User
from invoice_api.schemas.message import Message
from invoice_api.schemas.token import Token
from invoice_api.schemas.user import (
    PASSWORD_IS_EMAIL_DETAIL,
    EmailToken,
    ForgotPassword,
    PasswordChange,
    ResetPassword,
    UserCreate,
    UserRead,
    is_the_email,
    stored_email,
)
from invoice_api.security import (
    SessionInfo,
    create_access_token,
    hash_password,
    hash_password_async,
    verify_password_async,
)
from invoice_api.services import (
    audit,
    devices,
    one_time_tokens,
    sessions,
    two_factor,
    webhooks,
)
from invoice_api.services.email import (
    Mailer,
    get_mailer,
    lockout_email,
    new_sign_in_email,
    password_reset_email,
    verification_email,
)
from invoice_api.services.passwords import BREACHED_PASSWORD_DETAIL, is_breached
from invoice_api.services.rate_limit import (
    Limit,
    RateLimitAction,
    RateLimitExceeded,
    allowed,
    check,
    hash_key,
    release,
    reserve,
)

router = APIRouter(prefix="/auth", tags=["auth"])

_EMAIL_TAKEN = Problem(ErrorCode.EMAIL_TAKEN, "A user with this email already exists")
_INVALID_CREDENTIALS = Problem(ErrorCode.INVALID_CREDENTIALS, "Incorrect email or password")
_TOO_MANY_ATTEMPTS = Problem(ErrorCode.TOO_MANY_ATTEMPTS, "Too many attempts, try again later")
_INVALID_LINK = Problem(ErrorCode.INVALID_LINK, "This link is invalid or has expired")
_WRONG_PASSWORD = Problem(ErrorCode.WRONG_PASSWORD, "Incorrect password")
WRONG_CODE = Problem(ErrorCode.WRONG_CODE, "Incorrect code")
_SAME_AS_EMAIL = Problem(ErrorCode.VALIDATION_ERROR, PASSWORD_IS_EMAIL_DETAIL)
_SECOND_FACTOR_REQUIRED = Problem(ErrorCode.SECOND_FACTOR_REQUIRED, "Two-factor code required")
_INVALID_SECOND_FACTOR = Problem(ErrorCode.SECOND_FACTOR_INVALID, "Invalid two-factor code")
_UNPROCESSABLE = status.HTTP_422_UNPROCESSABLE_CONTENT


def _now_if_unset() -> ColumnElement[datetime]:
    """SQL that keeps an existing verification date and otherwise sets it to now."""
    return func.coalesce(User.email_verified_at, func.now())


# Verified when the email is unknown, so both login failures take the same time.
_DUMMY_HASH = hash_password("not-a-real-password")

MailerDep = Annotated[Mailer, Depends(get_mailer)]


def _minutes(minutes: int) -> timedelta:
    return timedelta(minutes=minutes)


# A flood of these would bury the one that matters. The audit trail keeps them all.
_MAX_SIGN_IN_NOTICES_A_DAY = 3
_ONE_DAY = timedelta(days=1)


def token_for(user_id: int, version: int, session: SessionInfo | None = None) -> Token:
    """The answer with a token of this session, or of a new one."""
    token = create_access_token(user_id, version, session)
    return Token(access_token=token.value, expires_in=token.expires_in)


async def _may_email(db: AsyncSession, kind: TokenPurpose, email: str) -> bool:
    """Whether this mailbox can get another email of this kind. Whoever asks can change
    their IP or their account, but not the mailbox they want to flood."""
    limit = Limit(
        hash_key("mailbox", kind, email.lower()),
        settings.EMAIL_MAX_PER_ADDRESS,
        _minutes(settings.EMAIL_WINDOW_MINUTES),
    )
    return await allowed(db, RateLimitAction.EMAIL_REQUESTED, limit)


async def reserve_or_429(
    db: AsyncSession, action: RateLimitAction, *limits: Limit
) -> list[int]:
    """Count the attempt (see `reserve`) and commit at once, or answer 429."""
    try:
        ids = await reserve(db, action, *limits)
    except RateLimitExceeded as exc:
        await db.rollback()
        raise retry_later(
            status.HTTP_429_TOO_MANY_REQUESTS, _TOO_MANY_ATTEMPTS, exc.retry_after_seconds
        ) from exc
    await db.commit()
    return ids


async def check_current_password(
    db: AsyncSession, user: User, password: str, second_factor: str | None = None
) -> None:
    """The password again and, if given, a two-factor code. Wrong ones are counted per user:
    whoever is typing already holds a valid token, so locking this account's checks cannot
    lock anybody else out."""
    user_id, hashed = user.id, user.hashed_password
    window = _minutes(settings.PASSWORD_CHECK_WINDOW_MINUTES)
    ids = await reserve_or_429(
        db,
        RateLimitAction.PASSWORD_FAILED,
        Limit(hash_key("user", str(user_id)), settings.PASSWORD_CHECK_MAX_FAILURES, window),
    )
    if not await verify_password_async(password, hashed):
        raise ApiError(_UNPROCESSABLE, _WRONG_PASSWORD)
    if second_factor is not None and not await two_factor.check_second_factor(
        db, user, second_factor
    ):
        await db.rollback()
        raise ApiError(_UNPROCESSABLE, WRONG_CODE)
    await release(db, ids)
    await db.commit()


def _ensure_not_the_email(password: str, email: str) -> None:
    if is_the_email(password, email):
        raise ApiError(_UNPROCESSABLE, _SAME_AS_EMAIL)


async def ensure_not_breached(password: str) -> None:
    if await is_breached(password):
        raise ApiError(
            _UNPROCESSABLE, Problem(ErrorCode.BREACHED_PASSWORD, BREACHED_PASSWORD_DETAIL)
        )


async def _send_verification(
    db: AsyncSession, mailer: MailerDep, tasks: BackgroundTasks, user_id: int, email: str
) -> None:
    if not await _may_email(db, TokenPurpose.VERIFY_EMAIL, email):
        return
    secret = await one_time_tokens.issue(
        db,
        user_id,
        TokenPurpose.VERIFY_EMAIL,
        timedelta(hours=settings.EMAIL_VERIFICATION_EXPIRE_HOURS),
    )
    await db.commit()
    # After the response: an SMTP server that is slow must not slow the request down.
    tasks.add_task(mailer.send, verification_email(email, secret))


@router.post(
    "/register",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
    responses={429: {"description": "Too many registrations from this IP"}},
)
async def register(
    data: UserCreate, db: DbSession, ip: ClientIp, mailer: MailerDep, tasks: BackgroundTasks
) -> User:
    # Counted before creating the user and committed on its own, so an attempt
    # that is rejected (say, an email already taken) still counts.
    await reserve_or_429(
        db,
        RateLimitAction.REGISTER,
        Limit(
            hash_key(ip),
            settings.REGISTER_MAX_PER_IP,
            _minutes(settings.REGISTER_WINDOW_MINUTES),
        ),
    )
    await ensure_not_breached(data.password)

    user = User(email=data.email, hashed_password=await hash_password_async(data.password))
    db.add(user)
    await commit_or_conflict(db, unique=_EMAIL_TAKEN)
    await _send_verification(db, mailer, tasks, user.id, user.email)
    return user


async def _lockout_notice(
    db: AsyncSession,
    mailer: Mailer,
    email: str,
    failures: Limit,
    *,
    has_account: bool,
    password_known: bool,
) -> BackgroundTasks | None:
    """An email to the owner if this failure was the one that locks the client out. The
    database does the same work whether the account exists or not, so the time the answer
    takes does not tell, and the email goes out after it."""
    try:
        await check(db, RateLimitAction.LOGIN_FAILED, failures)
        return None
    except RateLimitExceeded:
        pass
    # Once a day per account, or failing on purpose would be a way to flood a mailbox.
    once_a_day = Limit(hash_key("lockout", email), 1, _ONE_DAY)
    if not await allowed(db, RateLimitAction.LOCKOUT_NOTICE, once_a_day):
        return None
    if not has_account or not settings.LOCKOUT_EMAIL:
        return None
    tasks = BackgroundTasks()
    message = lockout_email(email, datetime.now(UTC), password_known=password_known)
    tasks.add_task(mailer.send, message)
    return tasks


@router.post(
    "/login",
    responses={429: {"description": "Too many failed attempts"}},
)
async def login(
    form: Annotated[OAuth2PasswordRequestForm, Depends()],
    db: DbSession,
    ip: ClientIp,
    mailer: MailerDep,
    tasks: BackgroundTasks,
    otp: Annotated[
        str | None,
        Form(max_length=20, description="Two-factor code, if the account has one"),
    ] = None,
) -> Token:
    email = stored_email(form.username)
    # Failures are counted per IP+email and per IP. Counting by email alone would
    # let anyone lock somebody else out by failing on purpose with their email.
    window = _minutes(settings.LOGIN_WINDOW_MINUTES)
    # This count is never given back: a right password costs the same hash as a wrong one.
    await reserve_or_429(
        db,
        RateLimitAction.LOGIN_ATTEMPT,
        Limit(hash_key("login", ip), settings.LOGIN_MAX_PER_IP, window),
    )
    # Counted BEFORE the password is checked, and atomically, so a burst of parallel
    # guesses cannot all slip under the limit; a success takes its count back. A locked-out
    # client also never costs an Argon2 hash.
    failures = Limit(hash_key(ip, email), settings.LOGIN_MAX_FAILURES_PER_IP_AND_EMAIL, window)
    ids = await reserve_or_429(
        db,
        RateLimitAction.LOGIN_FAILED,
        failures,
        Limit(hash_key(ip), settings.LOGIN_MAX_FAILURES_PER_IP, window),
    )

    # PostgreSQL refuses a text with NUL, so nobody has such an address.
    user = None
    if "\x00" not in email:
        user = await db.scalar(select(User).where(User.email == email))

    hashed_password = user.hashed_password if user else _DUMMY_HASH
    # The hash may wait for its turn: do not hold a database connection meanwhile.
    await db.commit()
    password_ok = await verify_password_async(form.password, hashed_password)
    if user is None or not password_ok:
        notice = await _lockout_notice(
            db,
            mailer,
            email,
            failures,
            has_account=user is not None,
            password_known=False,
        )
        raise unauthorized(_INVALID_CREDENTIALS, notice)
    if user.totp_enabled_at is not None:
        # The password was right: asking for the code is not a failed attempt.
        if not otp:
            await release(db, ids)
            await db.commit()
            raise unauthorized(_SECOND_FACTOR_REQUIRED)
        if not await two_factor.check_second_factor(db, user, otp):
            await db.rollback()
            notice = await _lockout_notice(
                db, mailer, email, failures, has_account=True, password_known=True
            )
            raise unauthorized(_INVALID_SECOND_FACTOR, notice)
    token = token_for(user.id, user.token_version)
    user_id, email = user.id, user.email
    new_place = settings.NEW_SIGN_IN_EMAIL and await devices.register_sign_in(db, user.id, ip)
    if new_place:
        await audit.record(db, user.id, AuditEventType.SIGN_IN_NEW_PLACE)
    await release(db, ids)
    await db.commit()
    if new_place and await allowed(
        db,
        RateLimitAction.SIGN_IN_NOTICE,
        Limit(hash_key("sign-in", str(user_id)), _MAX_SIGN_IN_NOTICES_A_DAY, _ONE_DAY),
    ):
        tasks.add_task(mailer.send, new_sign_in_email(email, datetime.now(UTC)))
    return token


@router.post("/refresh")
async def refresh(user: SessionUser, claims: SessionClaims) -> Token:
    """A fresh token for a signed-in user, so an active session does not end abruptly. The
    session still ends some hours after the sign-in, however often it is renewed."""
    return token_for(user.id, user.token_version, claims.session)


@router.post("/sign-out", status_code=status.HTTP_204_NO_CONTENT)
async def sign_out(user: SessionUser, claims: SessionClaims, db: DbSession) -> None:
    """End this session: its tokens stop working. The other ones go on (see `/logout`)."""
    await sessions.end(db, claims.session)
    await db.commit()


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(user: SessionUser, db: DbSession) -> None:
    """End every session of this account, for somebody who fears that one is not theirs:
    the tokens issued so far stop working and the webhooks are switched off."""
    await db.execute(
        update(User).where(User.id == user.id).values(token_version=User.token_version + 1)
    )
    await webhooks.disable_all(db, user.id)
    await audit.record(db, user.id, AuditEventType.SESSIONS_ENDED)
    await db.commit()


@router.post(
    "/change-password",
    responses={422: {"description": "Wrong current password, or a leaked new one"}},
)
async def change_password(
    data: PasswordChange, user: SessionUser, claims: SessionClaims, db: DbSession
) -> Token:
    """Sets a new password, ends every other session and switches the webhooks off: the
    owner enables again the ones they recognise. The answer carries a token for this
    session, so the caller stays signed in."""
    user_id, token_version = user.id, user.token_version
    _ensure_not_the_email(data.new_password, user.email)
    await check_current_password(db, user, data.current_password)
    await ensure_not_breached(data.new_password)
    hashed = await hash_password_async(data.new_password)
    # All of that took a while: a reset by the owner in between must win.
    await lock_account(db, user_id, token_version)
    result = await db.execute(
        update(User)
        .where(User.id == user_id)
        .values(hashed_password=hashed, token_version=User.token_version + 1)
        .returning(User.token_version)
    )
    version = result.scalar_one()
    await webhooks.disable_all(db, user_id)
    # A reset link that is still in the mailbox would undo this change.
    await one_time_tokens.revoke(db, user_id, TokenPurpose.RESET_PASSWORD)
    await audit.record(db, user_id, AuditEventType.PASSWORD_CHANGED)
    await db.commit()
    return token_for(user_id, version, claims.session)


@router.post(
    "/forgot-password",
    status_code=status.HTTP_202_ACCEPTED,
    responses={429: {"description": "Too many requests from this IP"}},
)
async def forgot_password(
    data: ForgotPassword,
    db: DbSession,
    ip: ClientIp,
    mailer: MailerDep,
    tasks: BackgroundTasks,
) -> Message:
    """Always answers 202, whether the address has an account or not, so it cannot be used
    to find out who is registered."""
    await reserve_or_429(
        db,
        RateLimitAction.EMAIL_REQUESTED,
        Limit(
            hash_key("forgot", ip),
            settings.EMAIL_MAX_PER_IP,
            _minutes(settings.EMAIL_WINDOW_MINUTES),
        ),
    )
    # Counted whether it has an account or not, so the time of the answer does not tell.
    may_send = await _may_email(db, TokenPurpose.RESET_PASSWORD, data.email)
    user = await db.scalar(select(User).where(User.email == data.email))
    if user is not None and may_send:
        secret = await one_time_tokens.issue(
            db,
            user.id,
            TokenPurpose.RESET_PASSWORD,
            _minutes(settings.PASSWORD_RESET_EXPIRE_MINUTES),
        )
        await db.commit()
        tasks.add_task(mailer.send, password_reset_email(data.email, secret))
    return Message(detail="If the address has an account, an email is on its way")


@router.post(
    "/reset-password",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        422: {"description": "The link is invalid or expired"},
        429: {"description": "Too many invalid links from this IP"},
    },
)
async def reset_password(data: ResetPassword, db: DbSession, ip: ClientIp) -> None:
    """Sets a new password with the link of an email, and closes every other way in:
    sessions, API keys and webhooks. If the address had never been verified, two-factor
    sign-in is turned off too, because whoever turned it on had not proven it was theirs."""
    ids = await reserve_or_429(
        db,
        RateLimitAction.RESET_FAILED,
        Limit(
            hash_key("reset", ip),
            settings.LOGIN_MAX_FAILURES_PER_IP,
            _minutes(settings.LOGIN_WINDOW_MINUTES),
        ),
    )
    # Looked at before the slow work, so a made-up link costs no hash; spent after it.
    owner_id = await one_time_tokens.owner(db, data.token, TokenPurpose.RESET_PASSWORD)
    owner = await db.get(User, owner_id) if owner_id is not None else None
    if owner is None:
        raise ApiError(_UNPROCESSABLE, _INVALID_LINK)
    was_verified = owner.email_verified
    email = owner.email
    await release(db, ids)
    await db.commit()

    _ensure_not_the_email(data.new_password, email)
    await ensure_not_breached(data.new_password)
    hashed = await hash_password_async(data.new_password)
    user_id = await one_time_tokens.consume(db, data.token, TokenPurpose.RESET_PASSWORD)
    if user_id is None:
        await db.rollback()
        raise ApiError(_UNPROCESSABLE, _INVALID_LINK)
    # Whoever opened the link controls the mailbox, so the address is proven too. Every
    # session opened with the old password ends.
    await db.execute(
        update(User)
        .where(User.id == user_id)
        .values(
            hashed_password=hashed,
            token_version=User.token_version + 1,
            email_verified_at=_now_if_unset(),
        )
    )
    # Whoever had the old password may have made a key: they all stop working.
    await db.execute(
        update(ApiKey)
        .where(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
        .values(revoked_at=func.now())
    )
    await webhooks.disable_all(db, user_id)
    await one_time_tokens.revoke(db, user_id, TokenPurpose.RESET_PASSWORD)
    if not was_verified:
        await two_factor.disable(db, user_id)
    await devices.forget_all(db, user_id)
    await audit.record(db, user_id, AuditEventType.PASSWORD_RESET)
    await db.commit()


@router.post(
    "/verify-email",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={422: {"description": "The link is invalid or expired"}},
)
async def verify_email(data: EmailToken, db: DbSession) -> None:
    user_id = await one_time_tokens.consume(db, data.token, TokenPurpose.VERIFY_EMAIL)
    if user_id is None:
        await db.rollback()
        raise ApiError(_UNPROCESSABLE, _INVALID_LINK)
    await db.execute(
        update(User).where(User.id == user_id).values(email_verified_at=_now_if_unset())
    )
    await db.commit()


@router.post(
    "/resend-verification",
    status_code=status.HTTP_202_ACCEPTED,
    responses={429: {"description": "Too many emails asked for"}},
)
async def resend_verification(
    user: SessionUser, db: DbSession, mailer: MailerDep, tasks: BackgroundTasks
) -> Message:
    if user.email_verified:
        return Message(detail="Your email address is already verified")
    user_id, email = user.id, user.email
    await reserve_or_429(
        db,
        RateLimitAction.EMAIL_REQUESTED,
        Limit(
            hash_key("verify", str(user_id)),
            settings.EMAIL_MAX_PER_IP,
            _minutes(settings.EMAIL_WINDOW_MINUTES),
        ),
    )
    await _send_verification(db, mailer, tasks, user_id, email)
    return Message(detail="A new email is on its way")
