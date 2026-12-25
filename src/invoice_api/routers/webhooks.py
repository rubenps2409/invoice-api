import math
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import func, select, update

from invoice_api.config import settings
from invoice_api.dependencies import DbSession, IdPath, SessionUser, lock_account
from invoice_api.errors import ApiError, ErrorCode, Problem, retry_later
from invoice_api.models import AuditEventType, Webhook
from invoice_api.ownership import get_owned
from invoice_api.routers.auth import check_current_password
from invoice_api.schemas.webhook import WebhookCreate, WebhookCreated, WebhookRead, WebhookTest
from invoice_api.services import audit, webhooks
from invoice_api.services.concurrency import TooManyInFlight
from invoice_api.services.webhooks import Sender, Target, UnsafeUrl

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

_NOT_FOUND = "Webhook not found"
_TOO_MANY_DELIVERIES = Problem(
    ErrorCode.TOO_MANY_REQUESTS, "Too many deliveries are waiting, try again in a moment"
)
_UNPROCESSABLE = status.HTTP_422_UNPROCESSABLE_CONTENT
SenderDep = Annotated[Sender, Depends(webhooks.get_sender)]


def _host_of(url: str) -> str:
    """Only the host goes in the audit trail: the path and query often hold a secret."""
    return urlsplit(url).hostname or ""


@router.post(
    "",
    response_model=WebhookCreated,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {"description": "The user already has the maximum number of webhooks"},
        422: {
            "description": "The address is not acceptable (not https, or not public), or the "
            "password is wrong"
        },
        429: {"description": "Too many wrong passwords"},
    },
)
async def create_webhook(
    data: WebhookCreate, user: SessionUser, db: DbSession, sender: SenderDep
):
    """Register an address to be called (POST, JSON) when an invoice is created, updated or
    deleted. Each call is signed: `X-Webhook-Signature: t=<unix time>,v1=<hex>`, where the
    hex is HMAC-SHA256 of `<t>.<body>` with the secret this answer returns, once. It is a
    lasting copy of the invoices, so it needs the password."""
    user_id, token_version = user.id, user.token_version
    await check_current_password(db, user, data.password)
    # The host may take seconds to be found. No database connection is held meanwhile: checking
    # the password ended with a commit.
    try:
        await webhooks.validate_url(sender, data.url)
    except UnsafeUrl as exc:
        raise ApiError(
            _UNPROCESSABLE, Problem(ErrorCode.WEBHOOK_URL_REFUSED, str(exc))
        ) from exc
    await lock_account(db, user_id, token_version)
    count = await db.scalar(
        select(func.count()).select_from(Webhook).where(Webhook.user_id == user_id)
    )
    if (count or 0) >= settings.MAX_WEBHOOKS_PER_USER:
        raise ApiError(
            status.HTTP_409_CONFLICT,
            Problem(ErrorCode.WEBHOOK_LIMIT, "Too many webhooks, delete one first"),
        )
    row = Webhook(user_id=user_id, url=data.url, events=data.events, salt=webhooks.new_salt())
    db.add(row)
    await audit.record(db, user_id, AuditEventType.WEBHOOK_CREATED, _host_of(data.url))
    await db.commit()
    return WebhookCreated(
        **WebhookRead.model_validate(row).model_dump(),
        secret=webhooks.secret_for(row.id, row.salt),
    )


@router.get("", response_model=list[WebhookRead])
async def list_webhooks(user: SessionUser, db: DbSession):
    rows = await db.scalars(
        select(Webhook).where(Webhook.user_id == user.id).order_by(Webhook.id)
    )
    return rows.all()


@router.delete("/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_webhook(webhook_id: IdPath, user: SessionUser, db: DbSession):
    row = await get_owned(db, Webhook, webhook_id, user.id, _NOT_FOUND)
    await db.delete(row)
    await audit.record(db, user.id, AuditEventType.WEBHOOK_DELETED, _host_of(row.url))
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{webhook_id}/enable", response_model=WebhookRead)
async def enable_webhook(webhook_id: IdPath, user: SessionUser, db: DbSession):
    """Switch a webhook back on after it was disabled for failing too often."""
    row = await get_owned(db, Webhook, webhook_id, user.id, _NOT_FOUND)
    await db.execute(
        update(Webhook)
        .where(Webhook.id == row.id)
        .values(disabled_at=None, consecutive_failures=0)
    )
    await db.commit()
    await db.refresh(row)
    return row


@router.post(
    "/{webhook_id}/test",
    response_model=WebhookTest,
    responses={429: {"description": "Too many deliveries of this user are waiting"}},
)
async def test_webhook(
    webhook_id: IdPath, user: SessionUser, db: DbSession, sender: SenderDep
):
    """Send a `ping` now, once, and say how the address answered. The webhook's failure
    count is not touched."""
    row = await get_owned(db, Webhook, webhook_id, user.id, _NOT_FOUND)
    target = Target(row.id, row.url, row.salt, row.user_id)
    # The delivery can take many seconds: do not hold a database connection meanwhile.
    await db.rollback()
    try:
        status_code = await webhooks.ping(sender, target)
    except TooManyInFlight as exc:
        raise retry_later(
            status.HTTP_429_TOO_MANY_REQUESTS,
            _TOO_MANY_DELIVERIES,
            math.ceil(settings.WEBHOOK_TIMEOUT_SECONDS),
        ) from exc
    return WebhookTest(
        delivered=status_code is not None and 200 <= status_code < 300,
        status_code=status_code,
    )
