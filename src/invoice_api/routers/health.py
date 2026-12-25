from fastapi import APIRouter, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from invoice_api.dependencies import DbSession
from invoice_api.errors import ApiError, ErrorCode, Problem
from invoice_api.schemas.health import HealthRead

router = APIRouter(prefix="/health", tags=["health"])


@router.get(
    "",
    response_model=HealthRead,
    responses={503: {"description": "The database does not answer"}},
)
async def read_health(db: DbSession):
    """Liveness plus database reachability. Public, and it never calls the model."""
    try:
        await db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            Problem(ErrorCode.DATABASE_UNAVAILABLE, "Database unavailable"),
        ) from exc
    return HealthRead(status="ok")


@router.get("/live", response_model=HealthRead)
async def read_liveness():
    """The process is up. No database: a restart cannot fix a database outage."""
    return HealthRead(status="ok")


@router.get(
    "/ready",
    response_model=HealthRead,
    responses={503: {"description": "The database does not answer"}},
)
async def read_readiness(db: DbSession):
    """Ready for traffic: the same check as /api/health, under the name probes expect."""
    return await read_health(db)
