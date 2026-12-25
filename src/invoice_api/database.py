from collections.abc import AsyncGenerator

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from invoice_api.config import settings

engine = create_async_engine(
    settings.DATABASE_URL,
    pool_pre_ping=True,
    # A burst waits for a connection at most this long, then fails, instead of piling up.
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_MAX_OVERFLOW,
    pool_timeout=settings.DB_POOL_TIMEOUT_SECONDS,
    # An error that reaches the log must not carry the row: emails, amounts, hashes.
    hide_parameters=True,
)


@event.listens_for(engine.sync_engine, "connect")
def _limit_session_time(dbapi_connection, connection_record) -> None:
    """How long one statement may run, and how long a transaction may sit unused."""
    limits = {
        "statement_timeout": settings.DB_STATEMENT_TIMEOUT_MS,
        "idle_in_transaction_session_timeout": settings.DB_IDLE_IN_TRANSACTION_TIMEOUT_MS,
    }
    with dbapi_connection.cursor() as cursor:
        for name, milliseconds in limits.items():
            if milliseconds:
                # A literal: SET does not take bind parameters, and it is an int setting.
                cursor.execute(f"SET {name} = {int(milliseconds)}")
    dbapi_connection.commit()


SessionLocal = async_sessionmaker(bind=engine, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession]:
    async with SessionLocal() as db:
        yield db
