import importlib.metadata
import logging
import secrets
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from invoice_api.config import Environment, settings
from invoice_api.constants import BEARER_SCHEME
from invoice_api.database import engine
from invoice_api.errors import ApiError, ErrorBody, ErrorCode, Problem, code_of, unauthorized
from invoice_api.logging_config import configure_logging
from invoice_api.middleware import (
    BodySizeLimitMiddleware,
    RequestLogMiddleware,
    SecurityHeadersMiddleware,
    security_headers,
)
from invoice_api.routers import (
    api_keys,
    auth,
    categories,
    csp_report,
    extraction,
    features,
    health,
    invoice_reports,
    invoice_trash,
    invoices,
    suppliers,
    two_factor,
    usage,
    users,
    webhooks,
)
from invoice_api.services.extraction import ExtractionNotConfigured, close_client
from invoice_api.services.metrics import metrics

API_PREFIX = "/api/v1"
# The same routes also answer under /api (the unversioned name used before v1 existed). Kept so
# existing clients keep working; only /api/v1 is in the OpenAPI schema.
LEGACY_API_PREFIX = "/api"
UPLOAD_PATHS = (
    f"{API_PREFIX}/invoices/extract-file",
    f"{LEGACY_API_PREFIX}/invoices/extract-file",
)
UPLOAD_OVERHEAD_BYTES = 64 * 1024
# The JSON that anybody can send without an account: an address, a password or a code.
# With the general limit, a body of tens of thousands of wrong fields would keep the server
# busy listing its errors.
_PUBLIC_FORMS = ("register", "forgot-password", "reset-password", "verify-email")
_PUBLIC_FORM_BYTES = 8 * 1024
# Where the browser reports what the page's Content-Security-Policy blocked.
CSP_REPORT_PATH = f"{API_PREFIX}{csp_report.PATH}"

# The web page lives inside the package, so it is installed with it.
_STATIC_DIR = Path(__file__).parent / "static"
# Only the page's own files may run or load, and it may only talk to its own server. Sent as
# a header (not a <meta>) so it also covers framing, and only on the page: /docs keeps working.
_CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
    f"report-uri {CSP_REPORT_PATH}; report-to csp"
)
_PAGE_HEADERS = {
    "Content-Security-Policy": _CONTENT_SECURITY_POLICY,
    "Reporting-Endpoints": f'csp="{CSP_REPORT_PATH}"',
    "Cache-Control": "no-cache",  # revalidate (ETag) so a deploy is seen at once
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


class _StaticFiles(StaticFiles):
    def file_response(self, *args, **kwargs) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers.update(_PAGE_HEADERS)
        return response


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    yield
    await close_client()
    await engine.dispose()


async def extraction_not_configured(
    request: Request, exc: ExtractionNotConfigured
) -> Response:
    problem = Problem(
        ErrorCode.EXTRACTION_NOT_CONFIGURED, "Invoice extraction is not available"
    )
    return await http_error(request, ApiError(status.HTTP_503_SERVICE_UNAVAILABLE, problem))


# Swagger UI is loaded from a CDN, so the exact version is pinned and each file is checked
# against its SHA-384: if the CDN (or a man in the middle) served something else, the
# browser refuses to run it. To update, change the version and recompute both hashes.
_SWAGGER_VERSION = "5.36.0"
_SWAGGER_BASE = f"https://cdn.jsdelivr.net/npm/swagger-ui-dist@{_SWAGGER_VERSION}"
_SWAGGER_JS_SRI = "sha384-fUpRgC19yPykTqzdrUbdAg8NTiu16NEKf9U12J+IJWCg8/1mEI8f2+PEIz60Wyd+"
_SWAGGER_CSS_SRI = "sha384-z/AtSaOHGn5MJ5auAHXUypohywlIWLBZo1jeGmhdpVIbCnFhxAH92cwdV41oyINc"
_DOCS_HTML = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>Invoice API - Swagger UI</title>
<link rel="stylesheet" href="{_SWAGGER_BASE}/swagger-ui.css"
 integrity="{_SWAGGER_CSS_SRI}" crossorigin="anonymous">
</head>
<body>
<div id="swagger-ui"></div>
<script src="{_SWAGGER_BASE}/swagger-ui-bundle.js"
 integrity="{_SWAGGER_JS_SRI}" crossorigin="anonymous"></script>
<script>
SwaggerUIBundle({{
  url: "/openapi.json",
  dom_id: "#swagger-ui",
  presets: [SwaggerUIBundle.presets.apis],
  deepLinking: true,
}});
</script>
</body>
</html>"""
_DOCS_HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY"}


def _version() -> str:
    try:
        return importlib.metadata.version("invoice-api")
    except importlib.metadata.PackageNotFoundError:
        return "0.0.0"


_API_DESCRIPTION = """
Extracts supplier, number, date, amounts and currency from invoice text or a PDF with an LLM,
**checks that the figures add up** and stores the result for the authenticated user.

Passing validation does not make an extraction correct: uncertain ones are flagged
`needs_review`. This is not accounting or tax advice.
"""

_TAGS = [
    {"name": "auth", "description": "Accounts, sessions and the password / email flows."},
    {"name": "users", "description": "The signed-in user: profile, data export, deletion."},
    {
        "name": "invoices",
        "description": "Extraction, listing, search, summary and CSV export.",
    },
    {"name": "suppliers", "description": "The user's suppliers."},
    {
        "name": "categories",
        "description": "The user's categories, which the extractor may pick.",
    },
    {"name": "usage", "description": "Own daily model spend and extraction quality."},
    {"name": "features", "description": "Public settings the web page needs."},
    {"name": "health", "description": "Liveness and readiness probes. Public."},
]


_PROBLEM = "application/problem+json"


def _wants_problem(request: Request) -> bool:
    return _PROBLEM in request.headers.get("accept", "")


def _problem(
    request: Request, status_code: int, detail, headers=None, background=None, **extra
) -> JSONResponse:
    title = HTTPStatus(status_code).phrase
    body = {
        "type": "about:blank",
        "title": title,
        "status": status_code,
        "detail": detail,
        "instance": request.url.path,
        **extra,
    }
    return JSONResponse(
        body,
        status_code=status_code,
        headers=headers,
        media_type=_PROBLEM,
        background=background,
    )


async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
    """The API's errors are `{"detail": ..., "code": ...}`; a client that asks for
    `Accept: application/problem+json` gets the same error as RFC 9457 instead."""
    code = code_of(exc)
    background = exc.background if isinstance(exc, ApiError) else None
    if not _wants_problem(request):
        return JSONResponse(
            {"detail": exc.detail, "code": code},
            status_code=exc.status_code,
            headers=exc.headers,
            background=background,
        )
    return _problem(
        request,
        exc.status_code,
        exc.detail,
        headers=exc.headers,
        background=background,
        code=code,
    )


# Field errors shown for one request. A body can be made to have tens of thousands.
_MAX_FIELD_ERRORS = 20


async def invalid_request(request: Request, exc: RequestValidationError) -> Response:
    # Without the value that was sent: it can be a password, or something that JSON cannot
    # write (NaN, half of a surrogate pair), which would turn this answer into a 500.
    errors = jsonable_encoder(exc.errors()[:_MAX_FIELD_ERRORS], exclude={"input", "ctx"})
    if not _wants_problem(request):
        return JSONResponse(
            {"detail": errors, "code": ErrorCode.VALIDATION_ERROR},
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return _problem(
        request,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "The request is not valid",
        errors=errors,
        code=ErrorCode.VALIDATION_ERROR,
    )


async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """A bug must not leak a traceback or an internal message; the id finds it in the log."""
    request_id = request.scope.get("request_id", "")
    logging.getLogger("invoice_api.error").error(
        "Unhandled %s", type(exc).__name__, exc_info=exc, extra={"request_id": request_id}
    )
    return JSONResponse(
        {
            "detail": "Internal server error",
            "code": ErrorCode.INTERNAL_ERROR,
            "request_id": request_id,
        },
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        # Starlette answers this one outside the middleware that adds them to the others.
        headers={**security_headers(hsts=request.app.state.hsts), "X-Request-ID": request_id},
    )


def create_app(environment: Environment, enable_docs: bool | None = None) -> FastAPI:
    # The interactive docs list every route and field. Unless forced either way,
    # they are for development only.
    if enable_docs is None:
        enable_docs = environment is not Environment.PRODUCTION
    # /docs is served below (with integrity checks) and ReDoc is not offered at all.
    app = FastAPI(
        title="Invoice API",
        summary="Structured data from invoice text or PDF, validated before it is stored.",
        description=_API_DESCRIPTION,
        version=_version(),
        license_info={"name": "MIT", "identifier": "MIT"},
        openapi_tags=_TAGS,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/openapi.json" if enable_docs else None,
    )
    if enable_docs:

        @app.get("/docs", include_in_schema=False)
        async def swagger_ui() -> HTMLResponse:
            return HTMLResponse(_DOCS_HTML, headers=_DOCS_HEADERS)

    # The last one added is the outermost: headers and the log also see the 413 that
    # the size limit answers.
    app.add_middleware(
        BodySizeLimitMiddleware,
        default_limit=settings.MAX_REQUEST_BODY_BYTES,
        # Room for the multipart framing around a file of the largest allowed size.
        limits={
            **dict.fromkeys(UPLOAD_PATHS, settings.MAX_UPLOAD_BYTES + UPLOAD_OVERHEAD_BYTES),
            CSP_REPORT_PATH: csp_report.MAX_BYTES,
            **{
                f"{prefix}/auth/{name}": _PUBLIC_FORM_BYTES
                for prefix in (API_PREFIX, LEGACY_API_PREFIX)
                for name in _PUBLIC_FORMS
            },
        },
    )
    app.add_middleware(RequestLogMiddleware)
    app.state.hsts = environment is Environment.PRODUCTION
    app.add_middleware(SecurityHeadersMiddleware, hsts=app.state.hsts)
    app.add_exception_handler(ExtractionNotConfigured, extraction_not_configured)  # ty: ignore[invalid-argument-type]
    app.add_exception_handler(Exception, unexpected_error)
    app.add_exception_handler(StarletteHTTPException, http_error)  # ty: ignore[invalid-argument-type]
    app.add_exception_handler(RequestValidationError, invalid_request)  # ty: ignore[invalid-argument-type]

    api_router = APIRouter()
    for router in (
        api_keys.router,
        webhooks.router,
        categories.router,
        suppliers.router,
        extraction.router,
        # Before `invoices`, whose /invoices/{id} would swallow /invoices/trash and the like.
        invoice_reports.router,
        invoice_trash.router,
        invoices.router,
        auth.router,
        two_factor.router,
        users.router,
        usage.router,
        features.router,
        health.router,
    ):
        api_router.include_router(router)
    app.include_router(csp_report.router, prefix=API_PREFIX, include_in_schema=False)
    app.include_router(
        api_router,
        prefix=API_PREFIX,
        responses={"4XX": {"model": ErrorBody, "description": "Any error"}},
    )
    app.include_router(api_router, prefix=LEGACY_API_PREFIX, include_in_schema=False)

    @app.get(f"{API_PREFIX}/metrics", include_in_schema=False)
    async def read_metrics(request: Request) -> Response:
        token = settings.METRICS_TOKEN
        if token is None:
            raise ApiError(
                status.HTTP_404_NOT_FOUND, Problem(ErrorCode.NOT_FOUND, "Not Found")
            )
        given = request.headers.get("authorization", "")
        expected = f"{BEARER_SCHEME} {token.get_secret_value()}"
        if not secrets.compare_digest(given.encode(), expected.encode()):
            raise unauthorized(Problem(ErrorCode.NOT_AUTHENTICATED, "Invalid metrics token"))
        return PlainTextResponse(metrics.render(), media_type="text/plain; version=0.0.4")

    if settings.SECURITY_CONTACT:

        @app.get("/.well-known/security.txt", include_in_schema=False)
        async def security_txt() -> PlainTextResponse:
            expires = (datetime.now(UTC) + timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%SZ")
            body = (
                f"Contact: {settings.SECURITY_CONTACT}\n"
                f"Expires: {expires}\n"
                "Preferred-Languages: en, es\n"
            )
            return PlainTextResponse(body)

    # Only these two routes are added, so an unknown /api path still answers with the
    # API's own JSON 404 (a catch-all mount at / would shadow it).
    @app.get("/", include_in_schema=False)
    async def home() -> FileResponse:
        return FileResponse(_STATIC_DIR / "index.html", headers=_PAGE_HEADERS)

    app.mount("/static", _StaticFiles(directory=_STATIC_DIR), name="static")
    return app


configure_logging(settings.ENVIRONMENT, settings.LOG_LEVEL)
app = create_app(settings.ENVIRONMENT, settings.ENABLE_DOCS)
