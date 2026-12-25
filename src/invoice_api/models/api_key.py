from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from invoice_api.models.base import Base

API_KEY_HASH_UNIQUE = "uq_api_keys_key_hash"
API_KEY_NAME_MAX_LENGTH = 100
API_KEY_HASH_LENGTH = 64  # a hex SHA-256
API_KEY_PREFIX_MAX_LENGTH = 16
API_KEY_SCOPE_MAX_LENGTH = 10


class ApiKeyScope(StrEnum):
    READ = "read"  # only GET and HEAD
    FULL = "full"  # everything the data endpoints allow, never the account or the keys


class ApiKey(Base):
    """A long-lived credential for a script. Only the hash of the key is stored: the key
    itself is shown once, when it is created."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(API_KEY_NAME_MAX_LENGTH))
    # The first characters of the key, to recognise it in a list.
    prefix: Mapped[str] = mapped_column(String(API_KEY_PREFIX_MAX_LENGTH))
    key_hash: Mapped[str] = mapped_column(String(API_KEY_HASH_LENGTH))
    scope: Mapped[ApiKeyScope] = mapped_column(String(API_KEY_SCOPE_MAX_LENGTH))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (UniqueConstraint("key_hash", name=API_KEY_HASH_UNIQUE),)
