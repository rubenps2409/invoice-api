from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import BackgroundTasks, Depends, Path, Query, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.config import settings
from invoice_api.constants import API_KEY_PREFIX, POSTGRES_INT_MAX
from invoice_api.database import get_db
from invoice_api.errors import ApiError, ErrorCode, Problem, retry_later, unauthorized
from invoice_api.models import ApiKeyScope, User
from invoice_api.security import TokenClaims, decode_access_token
from invoice_api.services.api_keys import authenticate as authenticate_key
from invoice_api.services.concurrency import Slots, TooManyInFlight
from invoice_api.services.devices import client_place
from invoice_api.services.rate_limit import RateLimitExceeded
from invoice_api.services.request_limiter import limiter
from invoice_api.services.sessions import was_ended
from invoice_api.services.webhooks import Notifier, Sender, get_sender

_MAX_PAGE_SIZE = 100

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/v1/auth/login")

# "function": the session is closed before the answer is sent. With the default it would keep
# its connection until the client has read the answer and the background tasks (webhooks,
# emails) have ended, and a few slow ones would leave nobody else a connection.
DbSession = Annotated[AsyncSession, Depends(get_db, scope="function")]

AccessToken = Annotated[str, Depends(oauth2_scheme)]


_READ_ONLY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


_BAD_CREDENTIALS = Problem(ErrorCode.NOT_AUTHENTICATED, "Could not validate credentials")
_TOO_MANY_REQUESTS = Problem(ErrorCode.TOO_MANY_REQUESTS, "Too many requests, slow down")
_TOO_MANY_EXTRACTIONS = Problem(
    ErrorCode.TOO_MANY_EXTRACTIONS, "Too many extractions in a minute, wait a moment"
)


def too_many_extractions(retry_after_seconds: int) -> ApiError:
    return retry_later(
        status.HTTP_429_TOO_MANY_REQUESTS, _TOO_MANY_EXTRACTIONS, retry_after_seconds
    )


def _hit_or_429(key: str, limit: int, problem: Problem) -> None:
    try:
        limiter.hit(key, limit)
    except RateLimitExceeded as exc:
        raise retry_later(
            status.HTTP_429_TOO_MANY_REQUESTS, problem, exc.retry_after_seconds
        ) from exc


def _hit_user_limit(user: User, *, by_key: bool = False) -> None:
    """Keys are counted apart from sessions: whoever holds a leaked key could otherwise use
    up the requests that its owner needs to sign in and revoke it."""
    source = "keys" if by_key else "user"
    _hit_or_429(
        f"{source}:{user.id}", settings.REQUESTS_PER_MINUTE_PER_USER, _TOO_MANY_REQUESTS
    )


async def get_current_user(token: AccessToken, db: DbSession, request: Request) -> User:
    """The user behind a session token or a personal API key (data endpoints)."""
    if not token.startswith(API_KEY_PREFIX):
        return await _session_user(_claims(token), db)
    found = await authenticate_key(db, token)
    if found is None:
        raise unauthorized(_BAD_CREDENTIALS)
    user, key = found
    if key.scope == ApiKeyScope.READ and request.method not in _READ_ONLY_METHODS:
        raise ApiError(
            status.HTTP_403_FORBIDDEN,
            Problem(ErrorCode.READ_ONLY_KEY, "This API key is read-only"),
        )
    _hit_user_limit(user, by_key=True)
    return user


def _claims(token: str) -> TokenClaims:
    claims = decode_access_token(token)
    if claims is None:
        raise unauthorized(_BAD_CREDENTIALS)
    return claims


async def get_session_claims(token: AccessToken) -> TokenClaims:
    """Only a session token: for the account and the keys, never a personal API key."""
    return _claims(token)


SessionClaims = Annotated[TokenClaims, Depends(get_session_claims)]


async def get_session_user(claims: SessionClaims, db: DbSession) -> User:
    return await _session_user(claims, db)


async def _session_user(claims: TokenClaims, db: AsyncSession) -> User:
    # A version that is not the account's current one means that every session was ended;
    # `was_ended`, that this one was.
    user = await db.scalar(
        select(User).where(
            User.id == claims.user_id,
            User.token_version == claims.version,
            ~was_ended(claims.session),
        )
    )
    if user is None:
        raise unauthorized(_BAD_CREDENTIALS)
    _hit_user_limit(user)
    return user


async def lock_account(
    db: AsyncSession, user_id: int, token_version: int, *, deleting: bool = False
) -> None:
    """Hold the account's row until the transaction ends, or answer 401 if the session that
    asked (`token_version`) was ended meanwhile.

    For what changes how the account can be reached. Without it, a request that was already
    running when the owner reset the password could still set another one, or leave a key or
    a webhook behind. It also makes counting and adding (keys, webhooks) one step.
    `deleting` also keeps out new rows that point at the account, which would stop it."""
    current = await db.scalar(
        select(User.token_version)
        .where(User.id == user_id)
        .with_for_update(key_share=not deleting)
    )
    if current != token_version:
        raise unauthorized(_BAD_CREDENTIALS)


CurrentUser = Annotated[User, Depends(get_current_user)]
SessionUser = Annotated[User, Depends(get_session_user)]


async def get_verified_user(user: CurrentUser) -> User:
    """For what costs money: when verification is required, the address must be confirmed."""
    if settings.REQUIRE_EMAIL_VERIFICATION and not user.email_verified:
        raise ApiError(
            status.HTTP_403_FORBIDDEN,
            Problem(
                ErrorCode.EMAIL_NOT_VERIFIED, "Verify your email address to extract invoices"
            ),
        )
    return user


def enforce_extraction_hit(user_id: int) -> None:
    """Count one extraction against the per-minute limit, or answer 429."""
    _hit_or_429(
        f"extract:{user_id}", settings.EXTRACTIONS_PER_MINUTE_PER_USER, _TOO_MANY_EXTRACTIONS
    )


async def enforce_extraction_rate(user: CurrentUser) -> None:
    enforce_extraction_hit(user.id)


async def get_extraction_user_id(
    user: Annotated[User, Depends(get_verified_user)],
    _: Annotated[None, Depends(enforce_extraction_rate)],
) -> int:
    return user.id


ExtractionUserId = Annotated[int, Depends(get_extraction_user_id)]


async def get_current_user_id(user: CurrentUser) -> int:
    return user.id


CurrentUserId = Annotated[int, Depends(get_current_user_id)]


_exports = Slots(running=1)
_EXPORT_RETRY_AFTER_SECONDS = 5


async def one_export_at_a_time(user_id: CurrentUserId) -> AsyncGenerator[None]:
    """A download reads everything the user has: one at a time each."""
    try:
        async with _exports.slot(user_id):
            yield
    except TooManyInFlight as exc:
        raise retry_later(
            status.HTTP_429_TOO_MANY_REQUESTS, _TOO_MANY_REQUESTS, _EXPORT_RETRY_AFTER_SECONDS
        ) from exc


# "function", like the session it needs: over when the file is built, not when it is sent.
OneExport = Depends(one_export_at_a_time, scope="function")


async def get_client_ip(request: Request) -> str:
    """The IP the server sees, as `client_place` groups them. Behind a proxy that is the
    proxy's, unless uvicorn runs with --proxy-headers and --forwarded-allow-ips set to
    the proxy: never read X-Forwarded-For here, any client could forge it."""
    return client_place(request.client.host) if request.client else "unknown"


ClientIp = Annotated[str, Depends(get_client_ip)]

IdPath = Annotated[int, Path(ge=1, le=POSTGRES_INT_MAX)]

Skip = Annotated[int, Query(ge=0, le=POSTGRES_INT_MAX)]
Limit = Annotated[int, Query(ge=1, le=_MAX_PAGE_SIZE)]
AfterId = Annotated[
    int | None,
    Query(
        ge=1,
        le=POSTGRES_INT_MAX,
        description="`X-Next-Cursor` of the previous page; steadier than `skip`",
    ),
]


async def get_notifier(
    db: DbSession, tasks: BackgroundTasks, sender: Annotated[Sender, Depends(get_sender)]
) -> Notifier:
    return Notifier(db, tasks, sender)


NotifierDep = Annotated[Notifier, Depends(get_notifier)]
