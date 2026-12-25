"""Second factor of the sign-in: an authenticator app code, or a recovery code."""

import hashlib
import hmac
import secrets
from datetime import UTC, datetime

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.config import settings
from invoice_api.models import RecoveryCode, User
from invoice_api.services import totp

RECOVERY_CODES_PER_SET = 8
_RECOVERY_BYTES = 5  # 40 bits, shown as ten hex characters: enough for a single-use code
_RECOVERY_GROUP = 5


def _normalize(code: str) -> str:
    return code.strip().lower().replace("-", "").replace(" ", "")


def _hash(code: str) -> str:
    """Made with the server's secret: with only 40 bits in a code, a copy of the database
    would be enough to find it from a plain hash."""
    material = f"recovery:{_normalize(code)}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), material, hashlib.sha256).hexdigest()


def _plain_hash(code: str) -> str:
    """How older codes are stored. They work until the user gets new ones."""
    return hashlib.sha256(_normalize(code).encode()).hexdigest()


def new_recovery_code() -> str:
    raw = secrets.token_hex(_RECOVERY_BYTES)
    return f"{raw[:_RECOVERY_GROUP]}-{raw[_RECOVERY_GROUP:]}"


async def start_setup(db: AsyncSession, user: User) -> bytes:
    """A new secret for an account that has not enabled the second factor yet."""
    salt = totp.new_salt()
    user.totp_salt = salt
    await db.flush()
    return totp.secret_for(user.id, salt)


async def verify_totp(db: AsyncSession, user: User, code: str) -> bool:
    """True once per code: the step is recorded atomically, so a code seen (or stolen
    over a shoulder) cannot be replayed."""
    if user.totp_salt is None:
        return False
    step = totp.matching_step(totp.secret_for(user.id, user.totp_salt), code.strip())
    if step is None:
        return False
    result = await db.execute(
        update(User)
        .where(
            User.id == user.id,
            or_(User.totp_last_step.is_(None), User.totp_last_step < step),
        )
        .values(totp_last_step=step)
        .returning(User.id)
    )
    return result.scalar_one_or_none() is not None


async def use_recovery_code(db: AsyncSession, user_id: int, code: str) -> bool:
    result = await db.execute(
        update(RecoveryCode)
        .where(
            RecoveryCode.user_id == user_id,
            RecoveryCode.code_hash.in_((_hash(code), _plain_hash(code))),
            RecoveryCode.used_at.is_(None),
        )
        .values(used_at=datetime.now(UTC))
        .returning(RecoveryCode.id)
    )
    return result.scalar_one_or_none() is not None


async def check_second_factor(db: AsyncSession, user: User, code: str) -> bool:
    """An app code (six digits) or a recovery code, whichever it looks like."""
    if await verify_totp(db, user, code):
        return True
    return await use_recovery_code(db, user.id, code)


async def issue_recovery_codes(db: AsyncSession, user_id: int) -> list[str]:
    """Replace the user's recovery codes by a fresh set. The codes are returned once."""
    await db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user_id))
    codes = [new_recovery_code() for _ in range(RECOVERY_CODES_PER_SET)]
    db.add_all(RecoveryCode(user_id=user_id, code_hash=_hash(code)) for code in codes)
    return codes


async def recovery_codes_left(db: AsyncSession, user_id: int) -> int:
    count = await db.scalar(
        select(func.count())
        .select_from(RecoveryCode)
        .where(RecoveryCode.user_id == user_id, RecoveryCode.used_at.is_(None))
    )
    return count or 0


async def disable(db: AsyncSession, user_id: int) -> None:
    await db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user_id))
    await db.execute(
        update(User)
        .where(User.id == user_id)
        .values(totp_salt=None, totp_enabled_at=None, totp_last_step=None)
    )
