from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from invoice_api.models.base import Base

USER_EMAIL_UNIQUE = "uq_users_email"
USER_EMAIL_MAX_LENGTH = 255
USER_HASHED_PASSWORD_MAX_LENGTH = 255


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(USER_EMAIL_MAX_LENGTH))
    hashed_password: Mapped[str] = mapped_column(String(USER_HASHED_PASSWORD_MAX_LENGTH))
    # Every token carries the version it was issued under. Raising it (log out, change or
    # reset the password) makes all the tokens issued before it stop working at once.
    token_version: Mapped[int] = mapped_column(server_default=text("0"))
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (UniqueConstraint("email", name=USER_EMAIL_UNIQUE),)

    @property
    def email_verified(self) -> bool:
        return self.email_verified_at is not None
