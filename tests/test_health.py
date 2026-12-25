"""GET /api/health: public, checks that the database answers."""

from collections.abc import Generator
from unittest.mock import MagicMock

from fastapi.routing import APIRoute
from sqlalchemy.exc import OperationalError

from invoice_api.database import get_db
from invoice_api.main import app

URL = "/api/health"


async def test_is_public_and_reports_ok(client):
    response = await client.get(URL)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_answers_503_when_the_database_is_down(client):
    broken = MagicMock()
    broken.execute.side_effect = OperationalError("SELECT 1", {}, Exception("down"))

    def broken_db() -> Generator[MagicMock]:
        yield broken

    app.dependency_overrides[get_db] = broken_db

    response = await client.get(URL)

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Database unavailable",
        "code": "database_unavailable",
    }


def test_every_route_is_registered_once():
    routes = [
        (route.path, tuple(sorted(route.methods or ())))
        for route in app.routes
        if isinstance(route, APIRoute)
    ]

    assert len(routes) == len(set(routes))


async def test_liveness_does_not_touch_the_database(client):
    broken = MagicMock()
    broken.execute.side_effect = OperationalError("SELECT 1", {}, Exception("down"))

    def broken_db() -> Generator[MagicMock]:
        yield broken

    app.dependency_overrides[get_db] = broken_db
    try:
        response = await client.get("/api/health/live")
        ready = await client.get("/api/health/ready")
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert ready.status_code == 503


async def test_readiness_is_ok_when_the_database_answers(client):
    response = await client.get("/api/health/ready")

    assert response.status_code == 200
