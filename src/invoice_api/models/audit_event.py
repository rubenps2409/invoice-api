from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from invoice_api.models.base import Base

AUDIT_EVENT_USER_INDEX = "ix_audit_events_user_id_id"
AUDIT_EVENT_TYPE_MAX_LENGTH = 40
AUDIT_EVENT_DETAIL_MAX_LENGTH = 100


class AuditEventType(StrEnum):
    PASSWORD_CHANGED = "password_changed"
    PASSWORD_RESET = "password_reset"
    SIGN_IN_NEW_PLACE = "sign_in_new_place"
    TWO_FACTOR_ENABLED = "two_factor_enabled"
    TWO_FACTOR_DISABLED = "two_factor_disabled"
    RECOVERY_CODES_RENEWED = "recovery_codes_renewed"
    API_KEY_CREATED = "api_key_created"
    API_KEY_REVOKED = "api_key_revoked"
    WEBHOOK_CREATED = "webhook_created"
    WEBHOOK_DELETED = "webhook_deleted"
    SESSIONS_ENDED = "sessions_ended"


class AuditEvent(Base):
    """Something sensitive that happened to the account: for its owner to review. No
    address, no user agent and no secret is recorded."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    event: Mapped[AuditEventType] = mapped_column(String(AUDIT_EVENT_TYPE_MAX_LENGTH))
    # Which key or webhook, by its name or id: never a secret.
    detail: Mapped[str | None] = mapped_column(String(AUDIT_EVENT_DETAIL_MAX_LENGTH))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (Index(AUDIT_EVENT_USER_INDEX, "user_id", "id"),)
