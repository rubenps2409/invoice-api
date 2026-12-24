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
)


@event.listens_for(engine.sync_engine, "connect")
def _limit_statement_time(dbapi_connection, connection_record) -> None:
    """No single statement may run longer than DB_STATEMENT_TIMEOUT_MS."""
    if settings.DB_STATEMENT_TIMEOUT_MS:
        # A literal: SET does not take bind parameters, and the value is an int setting.
        with dbapi_connection.cursor() as cursor:
            cursor.execute(f"SET statement_timeout = {int(settings.DB_STATEMENT_TIMEOUT_MS)}")
        dbapi_connection.commit()


SessionLocal = async_sessionmaker(bind=engine, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession]:
    async with SessionLocal() as db:
        yield db
