"""Webhooks: tell a user's address when an invoice changes, signed, bounded and safe.

Safe means the address cannot be used to reach the server's own network: the host must
resolve only to public addresses, the connection goes to the address that was checked (not
to a second lookup), redirects are not followed and the answer's body is never read.
Bounded means three attempts a delivery, a deadline each, a share of the deliveries per user
and a switch-off after enough failed ones in a row. They run after the response, in the same
process.
"""

import asyncio
import base64
import functools
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

import httpx2
from fastapi import BackgroundTasks
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.config import settings
from invoice_api.database import SessionLocal
from invoice_api.models import Invoice, Webhook
from invoice_api.schemas.invoice import InvoiceRead
from invoice_api.services.concurrency import Slots, TooManyInFlight

logger = logging.getLogger(__name__)

CREATED = "invoice.created"
UPDATED = "invoice.updated"
DELETED = "invoice.deleted"
EVENTS = (CREATED, UPDATED, DELETED)
PING = "ping"
SIGNATURE_HEADER = "X-Webhook-Signature"
# Seconds to wait before the second and the third attempt of a delivery.
_RETRY_DELAYS = (1.0, 5.0)

# Attempts in flight at once in this process, and deliveries per user: one that only has slow
# addresses must not take everybody's turn. What does not fit in a user's line is dropped.
_IN_FLIGHT = asyncio.Semaphore(20)
_per_user = Slots(running=4, waiting=100)
# Names are looked up in threads of their own. A lookup cannot be cancelled, and the threads
# that asyncio would use also hash passwords and find the address of the model.
_lookups = ThreadPoolExecutor(8, thread_name_prefix="webhook-dns")


class UnsafeUrl(ValueError):
    """The address cannot be used for a webhook (the message says why)."""


@dataclass(frozen=True)
class Target:
    """What a delivery needs, copied out of the database row."""

    id: int
    url: str
    salt: str
    user_id: int


def new_salt() -> str:
    return secrets.token_hex(16)


def secret_for(webhook_id: int, salt: str) -> str:
    material = f"webhook:{webhook_id}:{salt}".encode()
    digest = hmac.new(settings.SECRET_KEY.encode(), material, hashlib.sha256).digest()
    return "whsec_" + base64.urlsafe_b64encode(digest).decode().rstrip("=")


def sign(secret: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return f"t={timestamp},v1={mac.hexdigest()}"


_MAX_PORT = 65_535
_NOT_FOUND = "The host does not resolve"


def check_url_shape(url: str) -> tuple[str, int]:
    """The host and port of an acceptable address, or UnsafeUrl. Read by the client that will
    connect, so that what is checked is where it goes, and the host is in its ASCII form."""
    if not url.isprintable() or " " in url:
        raise UnsafeUrl("The address has a character that is not allowed")
    try:
        parts = httpx2.URL(url)
    except httpx2.InvalidURL as exc:
        raise UnsafeUrl("The address is not valid") from exc
    allowed = {"https", "http"} if settings.WEBHOOK_ALLOW_HTTP else {"https"}
    if parts.scheme not in allowed:
        raise UnsafeUrl("The address must start with https://")
    if not parts.host or parts.userinfo:
        raise UnsafeUrl("The address needs a host and no user or password")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port > _MAX_PORT:
        raise UnsafeUrl("The port is not valid")
    return parts.raw_host.decode(), port


_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")


def _embedded_ipv4(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv6 one carries (mapped, NAT64 or compatible), which is where
    a packet may really end up."""
    if not isinstance(ip, ipaddress.IPv6Address):
        return None
    if ip.ipv4_mapped:
        return ip.ipv4_mapped
    if ip in _NAT64 or ip in _IPV4_COMPATIBLE:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def check_public(addresses: list[str]) -> None:
    if not addresses:
        raise UnsafeUrl(_NOT_FOUND)
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise UnsafeUrl("The host did not resolve to an IP address") from exc
        embedded = _embedded_ipv4(ip)
        # is_global is false for private, loopback, link-local, reserved and shared ranges.
        for candidate in (ip, embedded) if embedded else (ip,):
            if not candidate.is_global or candidate.is_multicast:
                raise UnsafeUrl("The address points to a private or reserved network")


class Sender(Protocol):
    async def resolve(self, host: str, port: int) -> list[str]: ...

    async def post(
        self, url: str, address: str, headers: dict[str, str], body: bytes
    ) -> int: ...


class HttpSender:
    async def resolve(self, host: str, port: int) -> list[str]:
        look_up = functools.partial(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
        try:
            infos = await asyncio.get_running_loop().run_in_executor(_lookups, look_up)
        except (OSError, UnicodeError):  # UnicodeError: a label too long for DNS
            return []
        # In the order the system prefers: it knows whether this machine has IPv6.
        return list(dict.fromkeys(str(info[4][0]) for info in infos))

    async def post(self, url: str, address: str, headers: dict[str, str], body: bytes) -> int:
        named = httpx2.URL(url)
        # The connection goes to the address that was checked; the name is still what the
        # certificate is checked against and what the server is told.
        request_headers = {**headers, "Host": named.netloc.decode()}
        async with httpx2.AsyncClient(
            timeout=settings.WEBHOOK_TIMEOUT_SECONDS, follow_redirects=False, trust_env=False
        ) as client:
            request = client.build_request(
                "POST",
                named.copy_with(host=address),
                content=body,
                headers=request_headers,
                extensions={"sni_hostname": named.raw_host.decode()},
            )
            response = await client.send(request, stream=True)
            await response.aclose()
            return response.status_code


def get_sender() -> Sender:
    """FastAPI dependency; tests replace it with one that records what it was given."""
    return HttpSender()


async def validate_url(sender: Sender, url: str) -> None:
    host, port = check_url_shape(url)
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            async with asyncio.timeout(settings.WEBHOOK_TIMEOUT_SECONDS):
                addresses = await sender.resolve(host, port)
        except TimeoutError as exc:
            raise UnsafeUrl(_NOT_FOUND) from exc
    if settings.WEBHOOK_ALLOW_HTTP:
        return  # local trials need loopback addresses
    check_public(addresses)


async def targets_for(db: AsyncSession, user_id: int, event: str) -> list[Target]:
    rows = await db.scalars(
        select(Webhook).where(
            Webhook.user_id == user_id,
            Webhook.disabled_at.is_(None),
            Webhook.events.contains([event]),
        )
    )
    return [Target(w.id, w.url, w.salt, w.user_id) for w in rows.all()]


async def disable_all(db: AsyncSession, user_id: int) -> None:
    """Stop telling anybody about this account's invoices. The owner can switch back on the
    addresses they recognise. The caller commits."""
    await db.execute(
        update(Webhook)
        .where(Webhook.user_id == user_id, Webhook.disabled_at.is_(None))
        .values(disabled_at=datetime.now(UTC))
    )


def build_body(event: str, data: dict) -> bytes:
    document = {
        "id": str(uuid.uuid4()),
        "event": event,
        "created_at": datetime.now(UTC).isoformat(),
        "data": data,
    }
    return json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode()


async def _attempt(sender: Sender, target: Target, event: str, body: bytes) -> int | None:
    """The status the address answered with, or None if the delivery could not be made."""
    host, port = check_url_shape(target.url)
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        addresses = await sender.resolve(host, port)
    if not addresses:
        raise UnsafeUrl(_NOT_FOUND)
    if not settings.WEBHOOK_ALLOW_HTTP:
        check_public(addresses)  # checked again: a name can change what it points to
    timestamp = int(time.time())
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "invoice-api-webhooks",
        "X-Webhook-Event": event,
        SIGNATURE_HEADER: sign(secret_for(target.id, target.salt), timestamp, body),
    }
    for address in addresses[:-1]:
        try:
            return await sender.post(target.url, address, headers, body)
        except httpx2.ConnectError:
            continue  # nothing was sent: the host may have another address that answers
    return await sender.post(target.url, addresses[-1], headers, body)


async def ping(sender: Sender, target: Target) -> int | None:
    """One attempt, now. `TooManyInFlight` when this user has a full line."""
    async with _per_user.slot(target.user_id):
        return await _deliver(sender, target, PING, build_body(PING, {}), retry_delays=())


async def _deliver(
    sender: Sender,
    target: Target,
    event: str,
    body: bytes,
    *,
    retry_delays: tuple[float, ...],
) -> int | None:
    """Returns the last status (None if no attempt reached the address)."""
    status_code: int | None = None
    for attempt, delay in enumerate((0.0, *retry_delays)):
        if delay:
            await asyncio.sleep(delay)
        try:
            async with _IN_FLIGHT, asyncio.timeout(settings.WEBHOOK_TIMEOUT_SECONDS):
                status_code = await _attempt(sender, target, event, body)
        except (UnsafeUrl, httpx2.HTTPError, OSError) as exc:
            status_code = None
            logger.info(
                "webhook %s attempt %s failed: %s", target.id, attempt + 1, type(exc).__name__
            )
            continue
        if status_code is not None and 200 <= status_code < 300:
            return status_code
    return status_code


def _session() -> AbstractAsyncContextManager[AsyncSession]:
    return SessionLocal()


async def _still_wanted(webhook_id: int) -> bool:
    """It may have been deleted or switched off while the delivery waited in line."""
    async with _session() as db:
        found = await db.scalar(
            select(Webhook.id).where(Webhook.id == webhook_id, Webhook.disabled_at.is_(None))
        )
    return found is not None


async def record_result(webhook_id: int, status_code: int | None) -> None:
    ok = status_code is not None and 200 <= status_code < 300
    now = datetime.now(UTC)
    values: dict = {"last_delivery_at": now, "last_status_code": status_code}
    async with _session() as db:
        if ok:
            values["consecutive_failures"] = 0
        else:
            values["consecutive_failures"] = Webhook.consecutive_failures + 1
        await db.execute(update(Webhook).where(Webhook.id == webhook_id).values(**values))
        if not ok:
            await db.execute(
                update(Webhook)
                .where(
                    Webhook.id == webhook_id,
                    Webhook.consecutive_failures >= settings.WEBHOOK_MAX_CONSECUTIVE_FAILURES,
                    Webhook.disabled_at.is_(None),
                )
                .values(disabled_at=now)
            )
        await db.commit()


async def deliver_all(sender: Sender, targets: list[Target], event: str, data: dict) -> None:
    """Background task: every target gets the same body, one after another."""
    body = build_body(event, data)
    for target in targets:
        try:
            async with _per_user.slot(target.user_id):
                if not await _still_wanted(target.id):
                    continue
                status_code = await _deliver(
                    sender, target, event, body, retry_delays=_RETRY_DELAYS
                )
            await record_result(target.id, status_code)
        except TooManyInFlight:
            logger.warning("webhook %s: a delivery was dropped, too many waiting", target.id)
        except Exception:
            logger.exception("webhook %s delivery crashed", target.id)


class Notifier:
    """What a request uses to tell the user's webhooks about an invoice. The delivery is
    queued as a background task: the response does not wait for it."""

    def __init__(self, db: AsyncSession, tasks: BackgroundTasks, sender: Sender) -> None:
        self._db = db
        self._tasks = tasks
        self._sender = sender

    async def invoice(self, event: str, user_id: int, invoice: Invoice) -> None:
        targets = await targets_for(self._db, user_id, event)
        if targets:
            data = InvoiceRead.model_validate(invoice).model_dump(mode="json")
            self._tasks.add_task(deliver_all, self._sender, targets, event, data)
