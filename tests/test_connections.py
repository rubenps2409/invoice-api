"""No slow step holds a database connection.

There are 15 of them for everybody. A request that keeps one while it waits for something that
a user controls (a host name, an upload, a webhook) lets that user stop the service.
"""

import asyncio

import pytest

from invoice_api.config import settings
from invoice_api.database import get_db
from invoice_api.main import app
from invoice_api.routers import extraction as extraction_router
from invoice_api.services.extraction import get_extractor
from invoice_api.services.webhooks import get_sender
from tests.conftest import PASSWORD, create_user, login_headers
from tests.pdf_factory import INVOICE_LINES, make_pdf
from tests.test_concurrency import GatedExtractor, in_line
from tests.test_extract_endpoint import TEXT, succeed
from tests.test_webhooks import HOOK, FakeSender, hook
from tests.test_webhooks import sender as sender  # the fixture

EXTRACT = "/api/invoices/extract"
EXTRACT_FILE = "/api/invoices/extract-file"


async def test_the_session_is_closed_before_the_webhooks_are_called(
    client, db, headers_a, make_supplier, sender
):
    supplier = await make_supplier(headers_a)
    await hook(client, headers_a)
    order = []

    async def recorded_db():
        yield db
        order.append("session closed")

    async def post(*args):
        order.append("webhook called")
        return 200

    app.dependency_overrides[get_db] = recorded_db
    sender.post = post
    invoice = {
        "number": "N-1",
        "supplier_id": supplier["id"],
        "base_amount": "100.00",
        "tax_amount": "21.00",
        "total_amount": "121.00",
        "issue_date": "2026-03-15",
    }

    response = await client.post("/api/invoices", json=invoice, headers=headers_a)

    assert response.status_code == 201
    assert order == ["session closed", "webhook called"]


async def test_the_session_is_closed_before_the_answer_is_sent(db):
    """A client that does not read its answer must not keep a connection."""
    order = []

    async def recorded_db():
        yield db
        order.append("session closed")

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        order.append(message["type"])

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "path": "/api/health",
        "raw_path": b"/api/health",
        "query_string": b"",
        "headers": [],
        "client": ("203.0.113.1", 1),
        "server": ("test", 80),
        "scheme": "http",
        "root_path": "",
    }
    app.dependency_overrides[get_db] = recorded_db
    try:
        await app(scope, receive, send)
    finally:
        app.dependency_overrides.pop(get_db)

    assert order[0] == "session closed"
    assert "http.response.start" in order


async def test_no_connection_is_held_while_a_webhook_host_is_looked_up(client, db, headers_a):
    held = []

    class Watching(FakeSender):
        async def resolve(self, host, port):
            held.append(db.in_transaction())
            return await super().resolve(host, port)

    app.dependency_overrides[get_sender] = Watching

    await hook(client, headers_a)

    assert held == [False]


async def test_a_host_that_takes_too_long_to_be_found_is_refused(
    client, headers_a, monkeypatch
):
    monkeypatch.setattr(settings, "WEBHOOK_TIMEOUT_SECONDS", 0.05)

    class Stuck(FakeSender):
        async def resolve(self, host, port):
            await asyncio.sleep(30)
            return []

    app.dependency_overrides[get_sender] = Stuck

    response = await client.post(
        "/api/webhooks",
        json={"password": PASSWORD, "url": HOOK, "events": ["invoice.created"]},
        headers=headers_a,
    )

    assert response.status_code == 422
    assert response.json()["code"] == "webhook_url_refused"


async def test_no_connection_is_held_while_a_file_arrives(client, db, headers_a, monkeypatch):
    held = []
    real = extraction_router._read_upload

    async def watching(request):
        held.append(db.in_transaction())
        return await real(request)

    monkeypatch.setattr(extraction_router, "_read_upload", watching)
    app.dependency_overrides[get_extractor] = lambda: GatedExtractor(succeed())

    files = {"file": ("a.pdf", b"not a pdf", "application/pdf")}
    response = await client.post(EXTRACT_FILE, files=files, headers=headers_a)

    assert response.status_code == 415
    assert held == [False]


async def test_a_file_that_never_finishes_arriving_is_408(client, headers_a, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_TIMEOUT_SECONDS", 0.05)
    app.dependency_overrides[get_extractor] = lambda: GatedExtractor(succeed())
    head = b'--x\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n\r\n%PDF-'

    async def slow_body():
        yield head
        await asyncio.sleep(1)
        yield b"\r\n--x--\r\n"

    response = await client.post(
        EXTRACT_FILE,
        content=slow_body(),
        headers={**headers_a, "Content-Type": "multipart/form-data; boundary=x"},
    )

    assert response.status_code == 408
    assert response.json()["code"] == "upload_timeout"
    assert response.headers["connection"] == "close"


async def test_whoever_waits_for_the_same_extraction_holds_no_connection(
    client, db, headers_a
):
    extractor = GatedExtractor(succeed())
    app.dependency_overrides[get_extractor] = lambda: extractor
    first = asyncio.create_task(client.post(EXTRACT, json={"text": TEXT}, headers=headers_a))
    await extractor.entered.wait()
    second = asyncio.create_task(client.post(EXTRACT, json={"text": TEXT}, headers=headers_a))
    await in_line(2)

    assert not db.in_transaction()

    extractor.gate.set()
    assert {(await first).status_code, (await second).status_code} == {201, 200}


async def test_too_many_of_the_same_extraction_are_refused(client, headers_a):
    extractor = GatedExtractor(succeed())
    app.dependency_overrides[get_extractor] = lambda: extractor

    async def one():
        return await client.post(EXTRACT, json={"text": TEXT}, headers=headers_a)

    waiting = []
    for n in range(6):  # the one being served and five in line
        waiting.append(asyncio.create_task(one()))
        await in_line(n + 1)
        await extractor.entered.wait()
    refused = await one()
    extractor.gate.set()
    answers = [response.status_code for response in await asyncio.gather(*waiting)]

    assert refused.status_code == 429
    assert refused.json()["code"] == "too_many_extractions"
    assert "Retry-After" in refused.headers
    assert sorted(answers) == [200, 200, 200, 200, 200, 201]


async def test_no_connection_is_held_while_a_password_is_checked(client, db, monkeypatch):
    from invoice_api.routers import auth

    await create_user(client, "slow@example.com")
    held = []
    real = auth.verify_password_async

    async def watching(password, hashed):
        held.append(db.in_transaction())
        return await real(password, hashed)

    monkeypatch.setattr(auth, "verify_password_async", watching)

    await login_headers(client, "slow@example.com", PASSWORD)

    assert held == [False]


@pytest.mark.parametrize("busy", [True, False])
async def test_a_busy_pdf_reader_is_a_503(client, headers_a, monkeypatch, busy):
    from invoice_api.services.concurrency import TooManyInFlight

    async def full(user_id, data):
        raise TooManyInFlight

    if busy:
        monkeypatch.setattr(extraction_router, "read_pdf_async", full)
    extractor = GatedExtractor(succeed())
    extractor.gate.set()
    app.dependency_overrides[get_extractor] = lambda: extractor
    files = {"file": ("a.pdf", make_pdf([INVOICE_LINES]), "application/pdf")}

    response = await client.post(EXTRACT_FILE, files=files, headers=headers_a)

    assert response.status_code == (503 if busy else 201)
    if busy:
        assert "Retry-After" in response.headers


def test_the_database_gives_back_a_connection_that_nobody_uses():
    from invoice_api.database import _limit_session_time

    executed = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        execute = executed.append

    class Connection:
        cursor = Cursor

        def commit(self):
            executed.append("commit")

    _limit_session_time(Connection(), None)

    assert executed == [
        f"SET statement_timeout = {settings.DB_STATEMENT_TIMEOUT_MS}",
        f"SET idle_in_transaction_session_timeout = "
        f"{settings.DB_IDLE_IN_TRANSACTION_TIMEOUT_MS}",
        "commit",
    ]


async def test_the_answer_of_a_webhook_lookup_uses_its_own_threads(monkeypatch):
    """The threads of asyncio also hash passwords: slow names must not fill them."""
    import threading

    from invoice_api.services import webhooks

    used = []

    def look_up(host, port, **kwargs):
        used.append(threading.current_thread().name)
        return [(None, None, None, "", ("93.184.216.34", port))]

    monkeypatch.setattr(webhooks.socket, "getaddrinfo", look_up)

    assert await webhooks.HttpSender().resolve("hooks.example.com", 443) == ["93.184.216.34"]
    assert used[0].startswith("webhook-dns")
