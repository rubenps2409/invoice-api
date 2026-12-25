from typing import Annotated

from fastapi import BackgroundTasks, Depends, Path, Query, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.config import settings
from invoice_api.constants import API_KEY_PREFIX, BEARER_SCHEME, POSTGRES_INT_MAX
from invoice_api.database import get_db
from invoice_api.errors import ApiError, ErrorCode, Problem, retry_later
from invoice_api.models import ApiKeyScope, User
from invoice_api.security import decode_access_token
from invoice_api.services.api_keys import authenticate as authenticate_key
from invoice_api.services.rate_limit import RateLimitExceeded
from invoice_api.services.request_limiter import limiter
from invoice_api.services.webhooks import Notifier, Sender, get_sender

_MAX_PAGE_SIZE = 100

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/v1/auth/login")

DbSession = Annotated[AsyncSession, Depends(get_db)]

AccessToken = Annotated[str, Depends(oauth2_scheme)]


_READ_ONLY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _unauthorized() -> ApiError:
    return ApiError(
        status.HTTP_401_UNAUTHORIZED,
        Problem(ErrorCode.NOT_AUTHENTICATED, "Could not validate credentials"),
        headers={"WWW-Authenticate": BEARER_SCHEME},
    )


def _hit_user_limit(user: User) -> None:
    try:
        limiter.hit(f"user:{user.id}", settings.REQUESTS_PER_MINUTE_PER_USER)
    except RateLimitExceeded as exc:
        raise retry_later(
            status.HTTP_429_TOO_MANY_REQUESTS,
            Problem(ErrorCode.TOO_MANY_REQUESTS, "Too many requests, slow down"),
            exc.retry_after_seconds,
        ) from exc


async def get_current_user(token: AccessToken, db: DbSession, request: Request) -> User:
    """The user behind a session token or a personal API key (data endpoints)."""
    if not token.startswith(API_KEY_PREFIX):
        return await _session_user(token, db)
    found = await authenticate_key(db, token)
    if found is None:
        raise _unauthorized()
    user, key = found
    if key.scope == ApiKeyScope.READ and request.method not in _READ_ONLY_METHODS:
        raise ApiError(
            status.HTTP_403_FORBIDDEN,
            Problem(ErrorCode.READ_ONLY_KEY, "This API key is read-only"),
        )
    _hit_user_limit(user)
    return user


async def get_session_user(token: AccessToken, db: DbSession) -> User:
    """Only a session token: for the account and the keys, never a personal API key."""
    return await _session_user(token, db)


async def _session_user(token: str, db: AsyncSession) -> User:
    claims = decode_access_token(token)
    user = await db.get(User, claims.user_id) if claims is not None else None
    # A version that is not the account's current one means the token was revoked.
    if user is None or claims is None or claims.version != user.token_version:
        raise _unauthorized()
    _hit_user_limit(user)
    return user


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
    try:
        limiter.hit(f"extract:{user_id}", settings.EXTRACTIONS_PER_MINUTE_PER_USER)
    except RateLimitExceeded as exc:
        raise retry_later(
            status.HTTP_429_TOO_MANY_REQUESTS,
            Problem(
                ErrorCode.TOO_MANY_EXTRACTIONS,
                "Too many extractions in a minute, wait a moment",
            ),
            exc.retry_after_seconds,
        ) from exc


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


async def get_client_ip(request: Request) -> str:
    """The IP the server sees. Behind a proxy that is the proxy's, unless uvicorn
    runs with --proxy-headers and --forwarded-allow-ips set to the proxy: never
    read X-Forwarded-For here, any client could forge it."""
    return request.client.host if request.client else "unknown"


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
