from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from invoice_api.models.base import Base

ONE_TIME_TOKEN_HASH_UNIQUE = "uq_one_time_tokens_token_hash"
ONE_TIME_TOKEN_PURPOSE_MAX_LENGTH = 20
ONE_TIME_TOKEN_HASH_LENGTH = 64  # a hex SHA-256


class TokenPurpose(StrEnum):
    VERIFY_EMAIL = "verify_email"
    RESET_PASSWORD = "reset_password"


class OneTimeToken(Base):
    """A secret sent by email (verify the address, reset the password), used once.

    Only the SHA-256 of the secret is stored: a leaked table cannot be used to take
    over an account. The secret has 256 bits, so a fast hash is enough.
    """

    __tablename__ = "one_time_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    purpose: Mapped[str] = mapped_column(String(ONE_TIME_TOKEN_PURPOSE_MAX_LENGTH))
    token_hash: Mapped[str] = mapped_column(String(ONE_TIME_TOKEN_HASH_LENGTH))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (UniqueConstraint("token_hash", name=ONE_TIME_TOKEN_HASH_UNIQUE),)
