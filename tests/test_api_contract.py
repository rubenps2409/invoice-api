"""Guards on the shape of the whole API, so a new route cannot quietly skip a rule."""

import pytest

from invoice_api.config import Environment
from invoice_api.main import create_app

# Routes that are public on purpose. Anything else must declare a security requirement.
PUBLIC = {
    ("POST", "/api/v1/auth/register"),
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/forgot-password"),
    ("POST", "/api/v1/auth/reset-password"),
    ("POST", "/api/v1/auth/verify-email"),
    ("GET", "/api/v1/health"),
    ("GET", "/api/v1/health/live"),
    ("GET", "/api/v1/health/ready"),
    ("GET", "/api/v1/features"),
}
METHODS = {"get", "post", "put", "patch", "delete"}


@pytest.fixture(scope="module")
def schema():
    return create_app(Environment.DEVELOPMENT, enable_docs=True).openapi()


def operations(schema):
    for path, item in schema["paths"].items():
        for method, operation in item.items():
            if method in METHODS:
                yield method.upper(), path, operation


def test_every_route_but_the_public_ones_requires_a_token(schema):
    open_routes = {
        (method, path)
        for method, path, operation in operations(schema)
        if not operation.get("security")
    }

    assert open_routes == PUBLIC


async def test_the_unversioned_path_answers_like_v1(client):
    old = await client.get("/api/features")
    new = await client.get("/api/v1/features")

    assert old.status_code == new.status_code == 200
    assert old.json() == new.json()


def test_only_v1_is_documented(schema):
    assert all(path.startswith("/api/v1/") for path in schema["paths"])


def test_every_operation_has_a_tag_and_a_unique_id(schema):
    ops = list(operations(schema))
    ids = [operation["operationId"] for _, _, operation in ops]

    assert all(operation.get("tags") for _, _, operation in ops)
    assert len(ids) == len(set(ids))


def test_every_list_endpoint_bounds_its_page_size(schema):
    unbounded = []
    for method, path, operation in operations(schema):
        if method != "GET":
            continue
        for param in operation.get("parameters", []):
            if param["name"] == "limit" and "maximum" not in param["schema"]:
                unbounded.append(path)

    assert unbounded == []


def test_the_api_describes_itself(schema):
    assert schema["info"]["title"] == "Invoice API"
    assert schema["info"]["license"]["name"] == "MIT"
    assert {tag["name"] for tag in schema["tags"]} >= {"auth", "invoices", "health"}


async def test_an_unexpected_error_is_a_json_500_without_details():
    from httpx import ASGITransport, AsyncClient

    app = create_app(Environment.DEVELOPMENT)

    @app.get("/boom")
    async def boom():
        raise RuntimeError("secret internal detail")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/boom", headers={"X-Request-ID": "trace-0123456789"})

    assert response.status_code == 500
    body = response.json()
    assert body["detail"] == "Internal server error"
    assert body["request_id"] == "trace-0123456789"
    assert "secret" not in response.text
    assert response.headers["x-request-id"] == "trace-0123456789"


# --- RFC 9457 problem details, only when asked for --------------------------------------


async def test_errors_keep_the_detail_shape_by_default(client):
    response = await client.get("/api/invoices/1")

    assert response.status_code == 401
    assert response.headers["content-type"] == "application/json"
    assert "detail" in response.json()
    assert "type" not in response.json()


async def test_a_client_can_ask_for_problem_details(client):
    response = await client.get(
        "/api/invoices/1", headers={"Accept": "application/problem+json"}
    )

    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["status"] == 401
    assert body["title"] == "Unauthorized"
    assert body["instance"] == "/api/invoices/1"
    assert response.headers["www-authenticate"] == "Bearer"


async def test_validation_problems_list_the_fields_without_echoing_input(client):
    response = await client.post(
        "/api/auth/login",
        data={"username": "someone@example.com"},
        headers={"Accept": "application/problem+json"},
    )

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["errors"][0]["loc"]
    assert all("input" not in error for error in response.json()["errors"])
