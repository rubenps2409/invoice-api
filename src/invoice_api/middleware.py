import json
import logging
import re
import time
import uuid

from starlette import status
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from invoice_api.errors import ErrorCode
from invoice_api.services.metrics import metrics

logger = logging.getLogger("invoice_api.request")

# Polled every few seconds by whatever watches the service: not worth an INFO line.
_QUIET_PATHS = frozenset(
    f"{prefix}/health{suffix}"
    for prefix in ("/api", "/api/v1")
    for suffix in ("", "/live", "/ready")
)

REQUEST_ID_HEADER = "X-Request-ID"
# A caller's id is kept only if it is short and harmless to write into a log line.
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")

# A path can carry a decoded newline (%0a): in a text log it would start a fake line.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def _printable(path: str) -> str:
    return _CONTROL_CHARS.sub(lambda m: f"\\x{ord(m.group()):02x}", path)


class RequestLogMiddleware:
    """One log line per HTTP request: method, path, status and duration.

    Pure ASGI on purpose: BaseHTTPMiddleware runs the app in another task, which
    complicates cancellation and costs more per request. It never logs the query
    string, the headers, the body or the client IP. Every response carries an
    X-Request-ID (the caller's own if it is a safe value, a new one otherwise) that
    is also in the log line, so a report can be matched with its log.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        # What the client gets if the app fails before answering.
        status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
        supplied = MutableHeaders(scope=scope).get(REQUEST_ID_HEADER)
        request_id = (
            supplied if supplied and _SAFE_REQUEST_ID.match(supplied) else uuid.uuid4().hex
        )

        scope["request_id"] = request_id  # for the handler that answers an unexpected 500

        async def send_and_remember_status(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_and_remember_status)
        finally:
            elapsed = time.perf_counter() - started
            duration_ms = round(elapsed * 1000, 1)
            route = getattr(scope.get("route"), "path", None)
            metrics.observe(scope["method"], route or "(unmatched)", status_code, elapsed)
            method, path = scope["method"], _printable(scope["path"])
            level = logging.DEBUG if path in _QUIET_PATHS else logging.INFO
            logger.log(
                level,
                "%s %s %d %.1fms",
                method,
                path,
                status_code,
                duration_ms,
                extra={
                    "request_id": request_id,
                    "method": method,
                    "path": path,
                    "status": status_code,
                    "duration_ms": duration_ms,
                },
            )


class _BodyTooLarge(HTTPException):
    """An HTTP error, because FastAPI turns any other one raised while it reads a body into
    a 400."""

    def __init__(self, limit: int):
        super().__init__(
            status.HTTP_413_CONTENT_TOO_LARGE,
            _too_large(limit),
            headers={"Connection": "close"},
        )


def _too_large(limit: int) -> str:
    return f"Request body is larger than {limit} bytes"


class BodySizeLimitMiddleware:
    """Answers 413 to a request body bigger than its limit, before it is all read.

    FastAPI parses a whole JSON body before the schema can say it is too long, so
    without this a body of hundreds of megabytes is loaded into memory first. The
    declared Content-Length is checked up front, and the bytes actually received are
    counted too, because a client can lie or send the body in chunks.
    `limits` maps an exact path to its own limit (a file upload needs a bigger one).
    """

    def __init__(
        self, app: ASGIApp, *, default_limit: int, limits: dict[str, int] | None = None
    ):
        self.app = app
        self.default_limit = default_limit
        self.limits = limits or {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = self.limits.get(scope["path"], self.default_limit)
        declared = MutableHeaders(scope=scope).get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            await self._reject(send, limit)
            return

        received = 0
        started = False

        async def counting_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLarge(limit)
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _BodyTooLarge:
            if started:
                raise
            await self._reject(send, limit)

    @staticmethod
    async def _reject(send: Send, limit: int) -> None:
        body = json.dumps(
            {
                "detail": _too_large(limit),
                "code": ErrorCode.REQUEST_TOO_LARGE,
            }
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status.HTTP_413_CONTENT_TOO_LARGE,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"connection", b"close"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


_API_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    # Tokens and invoices must not be kept by a browser or a proxy cache.
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}
_HSTS = {"Strict-Transport-Security": "max-age=31536000; includeSubDomains"}


def security_headers(*, hsts: bool) -> dict[str, str]:
    """What every answer of the API carries."""
    return {**_API_HEADERS, **(_HSTS if hsts else {})}


class SecurityHeadersMiddleware:
    """Hardening headers on every /api response, and HSTS on everything when asked.

    The web page and /static get their own (stricter) headers from main.py, and /docs
    is left alone because Swagger UI needs to load its scripts.
    """

    def __init__(self, app: ASGIApp, *, hsts: bool = False):
        self.app = app
        self.hsts = hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        is_api = scope["path"] == "/api" or scope["path"].startswith("/api/")

        ours = security_headers(hsts=self.hsts) if is_api else _HSTS if self.hsts else {}

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in ours.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)
