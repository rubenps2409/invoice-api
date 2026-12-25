from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from invoice_api.models.base import Base

USER_EMAIL_UNIQUE = "uq_users_email"
USER_EMAIL_MAX_LENGTH = 255
USER_HASHED_PASSWORD_MAX_LENGTH = 255
USER_TOTP_SALT_LENGTH = 32  # 16 random bytes in hex
RECOVERY_CODE_HASH_LENGTH = 64  # a hex SHA-256
RECOVERY_CODE_HASH_UNIQUE = "uq_recovery_codes_code_hash"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(USER_EMAIL_MAX_LENGTH))
    hashed_password: Mapped[str] = mapped_column(String(USER_HASHED_PASSWORD_MAX_LENGTH))
    # Every token carries the version it was issued under. Raising it (log out, change or
    # reset the password) makes all the tokens issued before it stop working at once.
    token_version: Mapped[int] = mapped_column(server_default=text("0"))
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Two-factor sign-in. The salt exists from the moment the setup starts; the second
    # factor counts only once enabled_at is set. last_step stops a code being used twice.
    totp_salt: Mapped[str | None] = mapped_column(String(USER_TOTP_SALT_LENGTH))
    totp_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (UniqueConstraint("email", name=USER_EMAIL_UNIQUE),)

    @property
    def email_verified(self) -> bool:
        return self.email_verified_at is not None


class RecoveryCode(Base):
    """A single-use code that replaces the authenticator app. Only its hash is stored."""

    __tablename__ = "recovery_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    code_hash: Mapped[str] = mapped_column(String(RECOVERY_CODE_HASH_LENGTH))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (UniqueConstraint("code_hash", name=RECOVERY_CODE_HASH_UNIQUE),)

    @property
    def is_used(self) -> bool:
        return self.used_at is not None
