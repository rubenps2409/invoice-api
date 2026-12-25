from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from invoice_api.models.base import Base

LOGIN_DEVICE_UNIQUE = "uq_login_devices_user_fingerprint"
LOGIN_DEVICE_FINGERPRINT_LENGTH = 64  # a hex HMAC-SHA256


class LoginDevice(Base):
    """A network a user has signed in from. Only a keyed hash is kept, never the address:
    it is enough to tell whether a sign-in is new."""

    __tablename__ = "login_devices"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    fingerprint: Mapped[str] = mapped_column(String(LOGIN_DEVICE_FINGERPRINT_LENGTH))
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (UniqueConstraint("user_id", "fingerprint", name=LOGIN_DEVICE_UNIQUE),)
