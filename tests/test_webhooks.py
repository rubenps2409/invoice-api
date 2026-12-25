"""Webhooks: registered per user, signed, safe against reaching the inside, bounded."""

import asyncio
import hashlib
import hmac
import json
from contextlib import asynccontextmanager

import httpx2
import pytest
from sqlalchemy import select

from invoice_api.config import settings
from invoice_api.main import app
from invoice_api.models import Webhook
from invoice_api.services import webhooks
from invoice_api.services.concurrency import Slots
from invoice_api.services.webhooks import (
    HttpSender,
    Target,
    UnsafeUrl,
    check_public,
    get_sender,
)
from tests.conftest import PASSWORD

URL = "/api/webhooks"
HOOK = "https://hooks.example.com/invoices"
PUBLIC_IP = "93.184.216.34"


class FakeSender:
    """No network: names resolve as scripted and every post is remembered."""

    def __init__(self, statuses=(200,), resolves=None):
        self.statuses = list(statuses)
        self.resolves = resolves or {}
        self.posts = []

    async def resolve(self, host, port):
        return self.resolves.get(host, [PUBLIC_IP])

    async def post(self, url, address, headers, body):
        self.posts.append((url, address, headers, body))
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        if isinstance(status, Exception):
            raise status
        return status


@pytest.fixture
def sender(db, monkeypatch):
    fake = FakeSender()
    app.dependency_overrides[get_sender] = lambda: fake

    @asynccontextmanager
    async def same_session():
        yield db  # the bookkeeping of a delivery runs in the test's transaction

    monkeypatch.setattr(webhooks, "_session", same_session)
    monkeypatch.setattr(webhooks, "_RETRY_DELAYS", (0.0, 0.0))
    return fake


@pytest.fixture
async def supplier(headers_a, make_supplier):
    return await make_supplier(headers_a, "Acme S.L.")


async def register(client, headers, url=HOOK, events=("invoice.created",)):
    response = await client.post(
        URL, json={"password": PASSWORD, "url": url, "events": list(events)}, headers=headers
    )
    return response


async def hook(client, headers, **kwargs):
    response = await register(client, headers, **kwargs)
    assert response.status_code == 201, response.text
    return response.json()


# --- registering ---------------------------------------------------------------


async def test_creating_returns_the_secret_once(client, db, headers_a, sender):
    created = await hook(client, headers_a, events=("invoice.updated", "invoice.created"))

    assert created["secret"].startswith("whsec_")
    assert created["events"] == ["invoice.created", "invoice.updated"]
    listed = (await client.get(URL, headers=headers_a)).json()
    assert [w["id"] for w in listed] == [created["id"]] and "secret" not in listed[0]
    stored = (await db.scalars(select(Webhook))).one()
    assert created["secret"] not in {stored.url, stored.salt, *stored.events}


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.example.com/x",
        "ftp://hooks.example.com/x",
        "https://user:pass@hooks.example.com/x",
        "https://",
        "https://hooks.example.com:notaport/x",
        "javascript:alert(1)",
        "hooks.example.com",
    ],
)
async def test_unacceptable_addresses_are_422(client, headers_a, sender, url):
    assert (await register(client, headers_a, url=url)).status_code == 422


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/x",
        "https://localhost/x",
        "https://10.0.0.5/x",
        "https://192.168.1.1/x",
        "https://172.16.0.1/x",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/x",
        "https://[fd00::1]/x",
        "https://0.0.0.0/x",
        "https://100.64.0.1/x",
    ],
)
async def test_addresses_inside_the_network_are_refused(client, headers_a, sender, url):
    sender.resolves["localhost"] = ["127.0.0.1"]

    response = await register(client, headers_a, url=url)

    assert response.status_code == 422
    assert "private or reserved" in response.json()["detail"]


async def test_a_name_that_resolves_inside_is_refused(client, headers_a, sender):
    sender.resolves["evil.example.com"] = [PUBLIC_IP, "10.0.0.1"]

    assert (
        await register(client, headers_a, url="https://evil.example.com/")
    ).status_code == 422


async def test_a_name_that_does_not_resolve_is_refused(client, headers_a, sender):
    sender.resolves["nowhere.example.com"] = []

    assert (
        await register(client, headers_a, url="https://nowhere.example.com/")
    ).status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        {"password": PASSWORD, "url": HOOK, "events": []},
        {"password": PASSWORD, "url": HOOK, "events": ["invoice.exploded"]},
        {"password": PASSWORD, "url": HOOK},
        {"events": ["invoice.created"]},
        {"password": PASSWORD, "url": "x" * 600, "events": ["invoice.created"]},
        {"password": PASSWORD, "url": HOOK, "events": ["invoice.created"], "extra": 1},
    ],
)
async def test_invalid_bodies_are_422(client, headers_a, sender, body):
    assert (await client.post(URL, json=body, headers=headers_a)).status_code == 422


async def test_the_number_of_webhooks_is_limited(client, headers_a, sender, monkeypatch):
    monkeypatch.setattr(settings, "MAX_WEBHOOKS_PER_USER", 1)
    first = await hook(client, headers_a)

    assert (await register(client, headers_a)).status_code == 409
    await client.delete(f"{URL}/{first['id']}", headers=headers_a)
    assert (await register(client, headers_a)).status_code == 201


async def test_webhooks_are_private_and_need_a_session(client, headers_a, headers_b, sender):
    mine = await hook(client, headers_a)

    assert (await client.get(URL, headers=headers_b)).json() == []
    assert (await client.delete(f"{URL}/{mine['id']}", headers=headers_b)).status_code == 404
    assert (
        await client.post(f"{URL}/{mine['id']}/test", headers=headers_b)
    ).status_code == 404
    assert (
        await client.post(f"{URL}/{mine['id']}/enable", headers=headers_b)
    ).status_code == 404
    assert (await client.get(URL)).status_code == 401
    assert (await client.post(URL, json={})).status_code == 401


async def test_an_api_key_cannot_manage_webhooks(client, headers_a, sender):
    body = {"password": PASSWORD, "name": "k", "scope": "full"}
    key = (await client.post("/api/api-keys", json=body, headers=headers_a)).json()["key"]

    response = await client.get(URL, headers={"Authorization": f"Bearer {key}"})

    assert response.status_code == 401


# --- delivering ----------------------------------------------------------------


def verify(created, post):
    _, _, headers, body = post
    timestamp, signature = headers["X-Webhook-Signature"].split(",")
    stamp = timestamp.removeprefix("t=")
    expected = hmac.new(
        created["secret"].encode(), f"{stamp}.".encode() + body, hashlib.sha256
    ).hexdigest()
    return signature == f"v1={expected}"


async def test_creating_an_invoice_calls_the_webhook_signed(
    client, headers_a, supplier, make_invoice, sender
):
    created = await hook(client, headers_a, events=("invoice.created",))

    invoice = await make_invoice(headers_a, supplier["id"], number="W-1")

    (post,) = sender.posts
    url, address, headers, body = post
    assert url == HOOK and address == PUBLIC_IP  # the checked address is the one used
    assert verify(created, post)
    document = json.loads(body)
    assert document["event"] == "invoice.created"
    assert document["data"]["id"] == invoice["id"] and document["data"]["number"] == "W-1"
    assert headers["X-Webhook-Event"] == "invoice.created"
    assert document["id"] and document["created_at"]


async def test_only_the_subscribed_events_are_sent(
    client, headers_a, supplier, make_invoice, sender
):
    await hook(client, headers_a, events=("invoice.deleted",))

    invoice = await make_invoice(headers_a, supplier["id"])
    await client.patch(
        f"/api/invoices/{invoice['id']}", json={"number": "NEW"}, headers=headers_a
    )
    assert sender.posts == []

    await client.delete(f"/api/invoices/{invoice['id']}", headers=headers_a)
    (post,) = sender.posts
    assert json.loads(post[3])["event"] == "invoice.deleted"
    assert json.loads(post[3])["data"]["number"] == "NEW"


async def test_update_and_restore_are_events_too(
    client, headers_a, supplier, make_invoice, sender
):
    await hook(client, headers_a, events=("invoice.created", "invoice.updated"))
    invoice = await make_invoice(headers_a, supplier["id"])
    await client.patch(
        f"/api/invoices/{invoice['id']}", json={"status": "paid"}, headers=headers_a
    )
    await client.delete(f"/api/invoices/{invoice['id']}", headers=headers_a)
    (item,) = (await client.get("/api/invoices/trash", headers=headers_a)).json()
    await client.post(f"/api/invoices/trash/{item['id']}/restore", headers=headers_a)

    events = [json.loads(p[3])["event"] for p in sender.posts]

    assert events == ["invoice.created", "invoice.updated", "invoice.created"]


async def test_nobody_else_hears_about_my_invoices(
    client, headers_a, headers_b, supplier, make_invoice, sender
):
    await hook(client, headers_b, events=("invoice.created",))

    await make_invoice(headers_a, supplier["id"])

    assert sender.posts == []


async def test_a_delivery_is_tried_three_times(
    client, db, headers_a, supplier, make_invoice, sender
):
    sender.statuses = [500, httpx2.ConnectTimeout("slow"), 200]
    await hook(client, headers_a)

    await make_invoice(headers_a, supplier["id"])

    assert len(sender.posts) == 3
    stored = (await db.scalars(select(Webhook))).one()
    await db.refresh(stored)
    assert stored.consecutive_failures == 0 and stored.last_status_code == 200


async def test_a_delivery_gives_up_after_three_attempts(
    client, db, headers_a, supplier, make_invoice, sender
):
    sender.statuses = [503]
    await hook(client, headers_a)

    response_invoice = await make_invoice(headers_a, supplier["id"])

    assert response_invoice["id"]  # the request itself was not affected
    assert len(sender.posts) == 3
    stored = (await db.scalars(select(Webhook))).one()
    await db.refresh(stored)
    assert stored.consecutive_failures == 1 and stored.last_status_code == 503


async def test_too_many_failed_deliveries_switch_it_off_and_it_can_be_switched_on(
    client, db, headers_a, supplier, make_invoice, sender, monkeypatch
):
    monkeypatch.setattr(settings, "WEBHOOK_MAX_CONSECUTIVE_FAILURES", 2)
    sender.statuses = [500]
    created = await hook(client, headers_a)

    await make_invoice(headers_a, supplier["id"], number="1")
    await make_invoice(headers_a, supplier["id"], number="2")
    calls = len(sender.posts)
    await make_invoice(headers_a, supplier["id"], number="3")

    assert len(sender.posts) == calls  # off: nothing more is sent
    listed = (await client.get(URL, headers=headers_a)).json()[0]
    assert listed["disabled_at"] is not None and listed["consecutive_failures"] == 2

    again = await client.post(f"{URL}/{created['id']}/enable", headers=headers_a)
    assert again.status_code == 200
    assert again.json()["disabled_at"] is None and again.json()["consecutive_failures"] == 0
    await make_invoice(headers_a, supplier["id"], number="4")
    assert len(sender.posts) > calls


async def test_a_name_that_changed_to_an_internal_address_is_not_called(
    client, headers_a, supplier, make_invoice, sender
):
    await hook(client, headers_a, url="https://rebind.example.com/x")
    sender.resolves["rebind.example.com"] = ["169.254.169.254"]  # now points inside

    await make_invoice(headers_a, supplier["id"])

    assert sender.posts == []


async def test_the_test_endpoint_sends_a_ping_and_reports(client, headers_a, sender):
    created = await hook(client, headers_a)

    ok = (await client.post(f"{URL}/{created['id']}/test", headers=headers_a)).json()
    sender.statuses = [404]
    nope = (await client.post(f"{URL}/{created['id']}/test", headers=headers_a)).json()

    assert ok == {"delivered": True, "status_code": 200}
    assert nope == {"delivered": False, "status_code": 404}
    assert json.loads(sender.posts[0][3])["event"] == "ping"
    assert verify(created, sender.posts[0])


async def test_deleting_the_account_removes_the_webhooks(client, db, headers_a, sender):
    await hook(client, headers_a)

    response = await client.request(
        "DELETE", "/api/users/me", json={"password": PASSWORD}, headers=headers_a
    )

    assert response.status_code == 204
    assert (await db.scalars(select(Webhook))).all() == []


# --- the pieces ----------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.1.2.3", "192.168.0.9", "169.254.1.1", "::1", "fe80::1", "fc00::1",
     "0.0.0.0", "224.0.0.1", "100.64.0.1", "255.255.255.255", "not-an-ip"],
)  # fmt: skip
def test_non_public_addresses_are_refused(address):
    with pytest.raises(UnsafeUrl):
        check_public([address])


def test_public_addresses_pass_and_one_bad_one_spoils_the_list():
    check_public(["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"])
    with pytest.raises(UnsafeUrl):
        check_public(["93.184.216.34", "127.0.0.1"])
    with pytest.raises(UnsafeUrl):
        check_public([])


def test_the_signature_format_is_stable():
    signature = webhooks.sign("whsec_x", 1700000000, b'{"a":1}')

    expected = hmac.new(b"whsec_x", b'1700000000.{"a":1}', hashlib.sha256).hexdigest()
    assert signature == f"t=1700000000,v1={expected}"


def test_the_secret_depends_on_the_webhook_and_the_salt():
    assert webhooks.secret_for(1, "aa") != webhooks.secret_for(1, "bb")
    assert webhooks.secret_for(1, "aa") != webhooks.secret_for(2, "aa")
    assert webhooks.secret_for(1, "aa") == webhooks.secret_for(1, "aa")


async def test_the_real_sender_pins_the_address_and_does_not_follow_redirects(monkeypatch):
    seen = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["url"] = str(request.url)
        seen["host"] = request.headers["host"]
        seen["sni"] = request.extensions.get("sni_hostname")
        return httpx2.Response(302, headers={"Location": "http://169.254.169.254/"})

    real_client = httpx2.AsyncClient

    def client_with_mock(**kwargs):
        return real_client(transport=httpx2.MockTransport(handler), **kwargs)

    monkeypatch.setattr(webhooks.httpx2, "AsyncClient", client_with_mock)

    status = await HttpSender().post(
        "https://hooks.example.com:8443/x?y=1", PUBLIC_IP, {"X-A": "b"}, b"{}"
    )

    assert status == 302  # the redirect was not followed, and counts as a failure
    assert seen == {
        "url": f"https://{PUBLIC_IP}:8443/x?y=1",
        "host": "hooks.example.com:8443",
        "sni": "hooks.example.com",
    }


async def test_an_ipv6_address_is_bracketed(monkeypatch):
    seen = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["url"] = str(request.url)
        return httpx2.Response(200)

    real_client = httpx2.AsyncClient
    monkeypatch.setattr(
        webhooks.httpx2,
        "AsyncClient",
        lambda **kw: real_client(transport=httpx2.MockTransport(handler), **kw),
    )

    await HttpSender().post("https://hooks.example.com/x", "2606:2800:220:1::1", {}, b"{}")

    assert seen["url"] == "https://[2606:2800:220:1::1]/x"


def test_plain_http_is_never_allowed_in_production(monkeypatch):
    from invoice_api.config import Environment, Settings

    with pytest.raises(ValueError, match="WEBHOOK_ALLOW_HTTP"):
        Settings(
            DATABASE_URL="postgresql+psycopg://u:p@localhost/db",
            SECRET_KEY="x" * 40,
            ENVIRONMENT=Environment.PRODUCTION,
            WEBHOOK_ALLOW_HTTP=True,
            _env_file=None,
        )


@pytest.mark.parametrize(
    "address",
    [
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "64:ff9b::a9fe:a9fe",
        "64:ff9b::7f00:1",
        "::127.0.0.1",
    ],
)
def test_ipv4_hidden_inside_an_ipv6_address_is_still_checked(address):
    with pytest.raises(UnsafeUrl):
        check_public([address])


def test_a_public_ipv4_inside_nat64_is_fine():
    check_public(["64:ff9b::5db8:d822"])  # 93.184.216.34


async def test_the_audit_trail_keeps_only_the_host_of_a_webhook(client, headers_a, sender):
    await hook(
        client, headers_a, url="https://hooks.example.com/services/T000/B000/secret-token"
    )

    trail = (await client.get("/api/users/me/audit", headers=headers_a)).json()

    assert trail[0]["detail"] == "hooks.example.com"
    assert "secret-token" not in str(trail)


async def test_a_test_ping_does_not_hold_the_connection(client, headers_a, sender):
    created = await hook(client, headers_a)

    response = await client.post(f"{URL}/{created['id']}/test", headers=headers_a)

    assert response.status_code == 200


# --- one user cannot take the deliveries of the others --------------------------------------


@pytest.fixture
def few_slots(monkeypatch):
    slots = Slots(running=1, waiting=1)
    monkeypatch.setattr(webhooks, "_per_user", slots)
    return slots


async def test_the_test_endpoint_tries_once(client, headers_a, sender):
    created = await hook(client, headers_a)
    sender.statuses = [500]

    await client.post(f"{URL}/{created['id']}/test", headers=headers_a)

    assert len(sender.posts) == 1


async def test_too_many_tests_at_once_are_429_for_that_user_only(
    client, headers_a, headers_b, sender, few_slots
):
    gate = asyncio.Event()
    fast_post = sender.post

    async def slow_post(url, *args):
        if url == HOOK:
            await gate.wait()
        return await fast_post(url, *args)

    sender.post = slow_post
    mine = await hook(client, headers_a)
    other = await hook(client, headers_b, url="https://other.example.com/x")

    def test(webhook, headers):
        return client.post(f"{URL}/{webhook['id']}/test", headers=headers)

    waiting = []
    for _ in range(2):  # one by one: the tests share a single database session
        waiting.append(asyncio.create_task(test(mine, headers_a)))
        await asyncio.sleep(0.1)
    refused = await test(mine, headers_a)
    unaffected = await test(other, headers_b)
    gate.set()

    assert refused.status_code == 429 and "Retry-After" in refused.headers
    assert unaffected.json()["delivered"] is True
    assert {(await task).status_code for task in waiting} == {200}
    assert len(few_slots) == 0


async def test_an_attempt_has_one_deadline_for_everything(sender, monkeypatch):
    """An address that answers a byte at a time never hits a timeout per read."""
    monkeypatch.setattr(settings, "WEBHOOK_TIMEOUT_SECONDS", 0.05)

    async def endless(*args):
        await asyncio.sleep(30)

    sender.post = endless
    target = Target(1, HOOK, "0" * 32, 1)

    assert await asyncio.wait_for(webhooks.ping(sender, target), timeout=5) is None


async def test_a_webhook_deleted_while_its_delivery_waited_is_not_called(
    client, db, headers_a, sender
):
    created = await hook(client, headers_a)
    row = (await db.scalars(select(Webhook))).one()
    target = Target(row.id, row.url, row.salt, row.user_id)
    await client.delete(f"{URL}/{created['id']}", headers=headers_a)

    await webhooks.deliver_all(sender, [target], webhooks.CREATED, {})

    assert sender.posts == []


async def test_deliveries_that_do_not_fit_are_dropped_and_said(
    client, db, headers_a, sender, monkeypatch, caplog
):
    await hook(client, headers_a)
    row = (await db.scalars(select(Webhook))).one()
    target = Target(row.id, row.url, row.salt, row.user_id)
    monkeypatch.setattr(webhooks, "_per_user", Slots(running=0))

    await webhooks.deliver_all(sender, [target], webhooks.CREATED, {})

    assert sender.posts == []
    assert "a delivery was dropped" in caplog.text


async def test_a_host_name_too_long_for_dns_does_not_resolve():
    assert await HttpSender().resolve("a" * 70 + ".example.com", 443) == []


async def test_a_webhook_needs_the_password_before_anything_is_looked_up(
    client, db, headers_a, sender
):
    """It copies every invoice out for as long as it lives."""
    looked_up = []
    real = sender.resolve

    async def resolve(host, port):
        looked_up.append(host)
        return await real(host, port)

    sender.resolve = resolve
    body = {"url": HOOK, "events": ["invoice.created"]}

    without = await client.post(URL, json=body, headers=headers_a)
    wrong = await client.post(URL, json={**body, "password": "guess"}, headers=headers_a)

    assert without.status_code == wrong.status_code == 422
    assert wrong.json()["code"] == "wrong_password"
    assert looked_up == []
    assert (await db.scalars(select(Webhook))).all() == []


async def test_guessing_the_password_with_webhooks_is_limited(client, headers_a, monkeypatch):
    monkeypatch.setattr(settings, "PASSWORD_CHECK_MAX_FAILURES", 1)
    body = {"password": "guess", "url": HOOK, "events": ["invoice.created"]}

    statuses = [
        (await client.post(URL, json=body, headers=headers_a)).status_code for _ in range(2)
    ]

    assert statuses == [422, 429]


@pytest.mark.parametrize(
    "url",
    [
        "https://[notanip]/x",
        "https://[abc/",
        "https://exa\u2100mple.com/",
        "https://hooks.example.com/\0",
        "https://hooks.example.com/a b",
        "https://hooks.example.com:70000/",
        "https://hooks.example.com\\@127.0.0.1/",
    ],
)
async def test_an_address_that_cannot_be_read_is_422(client, headers_a, sender, url):
    sender.resolves = {"%5Babc": []}
    response = await register(client, headers_a, url=url)

    assert response.status_code == 422
    assert response.json()["code"] == "webhook_url_refused"


async def test_a_name_in_other_letters_is_looked_up_and_told_in_ascii(monkeypatch):
    seen = {}

    def answer(request):
        seen["url"] = str(request.url)
        seen["host"] = request.headers["host"]
        seen["sni"] = request.extensions["sni_hostname"]
        return httpx2.Response(204)

    real = httpx2.AsyncClient
    monkeypatch.setattr(
        webhooks.httpx2,
        "AsyncClient",
        lambda **kwargs: real(transport=httpx2.MockTransport(answer), **kwargs),
    )
    url = "https://münchen.example:8443/añadir?q=1"

    assert webhooks.check_url_shape(url) == ("xn--mnchen-3ya.example", 8443)
    assert await HttpSender().post(url, "2606:4700::1", {}, b"{}") == 204
    assert seen == {
        "url": "https://[2606:4700::1]:8443/a%C3%B1adir?q=1",
        "host": "xn--mnchen-3ya.example:8443",
        "sni": "xn--mnchen-3ya.example",
    }


async def test_the_addresses_keep_the_order_of_the_system(monkeypatch):
    def found(*args, **kwargs):
        return [(0, 0, 0, "", (a, 443)) for a in ("34.120.5.6", "2600:1901::1", "34.120.5.6")]

    monkeypatch.setattr(webhooks.socket, "getaddrinfo", found)

    assert await HttpSender().resolve("example.com", 443) == ["34.120.5.6", "2600:1901::1"]


async def test_the_next_address_is_tried_when_one_cannot_be_reached(client, headers_a, sender):
    sender.resolves = {"hooks.example.com": ["2600:1901::1", PUBLIC_IP]}
    created = await hook(client, headers_a)
    sender.statuses = [httpx2.ConnectError("no route"), 204]

    response = await client.post(f"{URL}/{created['id']}/test", headers=headers_a)

    assert response.json() == {"delivered": True, "status_code": 204}
    assert [address for _, address, _, _ in sender.posts] == ["2600:1901::1", PUBLIC_IP]


async def test_a_delivery_that_may_have_arrived_is_not_sent_to_the_next_address(
    client, headers_a, sender
):
    sender.resolves = {"hooks.example.com": ["2600:1901::1", PUBLIC_IP]}
    created = await hook(client, headers_a)
    sender.statuses = [httpx2.ReadTimeout("slow"), 204]

    response = await client.post(f"{URL}/{created['id']}/test", headers=headers_a)

    assert response.json()["delivered"] is False
    assert len(sender.posts) == 1
