"""Body size limit, security headers and log sanitising: pure ASGI middleware."""

import logging

import pytest
from httpx2 import ASGITransport, AsyncClient
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

from invoice_api.config import Environment, Settings
from invoice_api.main import create_app
from invoice_api.middleware import (
    BodySizeLimitMiddleware,
    RequestLogMiddleware,
    SecurityHeadersMiddleware,
)

LIMIT = 100


async def echo(request: Request):
    body = await request.body()
    return JSONResponse({"size": len(body)})


async def hello(request: Request):
    return PlainTextResponse("hi")


def build(**kwargs) -> AsyncClient:
    app = Starlette(
        routes=[Route("/echo", echo, methods=["POST"]), Route("/big", echo, methods=["POST"])]
    )
    app.add_middleware(
        BodySizeLimitMiddleware, default_limit=LIMIT, limits={"/big": LIMIT * 10}, **kwargs
    )
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_a_body_within_the_limit_is_read():
    async with build() as client:
        response = await client.post("/echo", content=b"x" * LIMIT)

    assert response.json() == {"size": LIMIT}


async def test_a_declared_length_over_the_limit_is_refused_with_413():
    async with build() as client:
        response = await client.post("/echo", content=b"x" * (LIMIT + 1))

    assert response.status_code == 413


async def test_a_chunked_body_over_the_limit_is_refused_while_it_is_read():
    async def chunks():
        for _ in range(LIMIT):  # no Content-Length: the size is only known by counting
            yield b"xx"

    async with build() as client:
        response = await client.post("/echo", content=chunks())

    assert response.status_code == 413


async def test_a_path_can_have_its_own_bigger_limit():
    async with build() as client:
        small = await client.post("/echo", content=b"x" * (LIMIT + 1))
        big = await client.post("/big", content=b"x" * (LIMIT + 1))

    assert (small.status_code, big.status_code) == (413, 200)


async def test_the_real_app_refuses_a_huge_extraction_body(client):
    body = b'{"text": "' + b"a" * 300_000 + b'"}'

    response = await client.post(
        "/api/invoices/extract", content=body, headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 413


def test_the_default_limit_is_above_the_largest_valid_extraction_body():
    # Every character of a text may be escaped as \uXXXX (6 bytes) in the JSON.
    worst = Settings.model_fields["MAX_INVOICE_TEXT_CHARS"].default * 6
    assert Settings.model_fields["MAX_REQUEST_BODY_BYTES"].default > worst


# --- security headers ----------------------------------------------------------------


def headers_app(hsts: bool) -> AsyncClient:
    app = Starlette(
        routes=[Route("/api/ping", hello), Route("/docs", hello), Route("/", hello)]
    )
    app.add_middleware(SecurityHeadersMiddleware, hsts=hsts)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_api_responses_carry_the_hardening_headers():
    async with headers_app(hsts=False) as client:
        response = await client.get("/api/ping")

    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "strict-transport-security" not in response.headers


async def test_docs_are_not_given_the_api_headers():
    async with headers_app(hsts=False) as client:
        response = await client.get("/docs")

    assert "cache-control" not in response.headers


async def test_hsts_is_sent_everywhere_when_enabled():
    async with headers_app(hsts=True) as client:
        api, page = await client.get("/api/ping"), await client.get("/")

    assert "max-age=" in api.headers["strict-transport-security"]
    assert "max-age=" in page.headers["strict-transport-security"]


@pytest.mark.parametrize(
    ("environment", "expected"),
    [(Environment.PRODUCTION, True), (Environment.DEVELOPMENT, False)],
)
async def test_only_production_sends_hsts(environment, expected):
    app = create_app(environment)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        response = await c.get("/api/health")

    assert ("strict-transport-security" in response.headers) is expected
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_the_413_also_has_the_security_headers():
    app = create_app(Environment.DEVELOPMENT)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        response = await c.post("/api/auth/login", content=b"x" * 400_000)

    assert response.status_code == 413
    assert response.headers["cache-control"] == "no-store"


# --- log sanitising ------------------------------------------------------------------


async def test_a_newline_in_the_path_cannot_fake_a_log_line(caplog):
    app = Starlette(routes=[Route("/{rest:path}", hello)])
    app.add_middleware(RequestLogMiddleware)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        with caplog.at_level(logging.INFO, logger="invoice_api.request"):
            await c.get("/a%0aINFO fake line")

    (record,) = [r for r in caplog.records if r.name == "invoice_api.request"]
    assert "\n" not in record.getMessage()
    assert "\\x0a" in record.path
