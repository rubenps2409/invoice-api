"""The account's audit trail: recorded in the same transaction as what it describes."""

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.models import AuditEvent
from invoice_api.models.audit_event import AUDIT_EVENT_DETAIL_MAX_LENGTH, AuditEventType

# Per user and kind of event: the oldest are dropped beyond this. By kind, so that making and
# deleting webhooks in a loop cannot push a password change out of the list.
KEPT_EVENTS = 200


async def record(
    db: AsyncSession, user_id: int, event: AuditEventType, detail: str | None = None
) -> None:
    """Add the event to the current transaction (the caller commits)."""
    if detail is not None:
        detail = detail[:AUDIT_EVENT_DETAIL_MAX_LENGTH]
    db.add(AuditEvent(user_id=user_id, event=event, detail=detail))
    await db.flush()
    same_kind = (AuditEvent.user_id == user_id, AuditEvent.event == event)
    newest = (
        select(AuditEvent.id)
        .where(*same_kind)
        .order_by(AuditEvent.id.desc())
        .limit(KEPT_EVENTS)
    )
    await db.execute(delete(AuditEvent).where(*same_kind, AuditEvent.id.not_in(newest)))
