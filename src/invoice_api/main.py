import importlib.metadata
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from invoice_api.config import Environment, settings
from invoice_api.database import engine
from invoice_api.logging_config import configure_logging
from invoice_api.middleware import (
    BodySizeLimitMiddleware,
    RequestLogMiddleware,
    SecurityHeadersMiddleware,
)
from invoice_api.routers import (
    auth,
    categories,
    extraction,
    features,
    health,
    invoices,
    suppliers,
    usage,
    users,
)
from invoice_api.services.extraction import ExtractionNotConfigured, close_client

UPLOAD_PATH = "/api/invoices/extract-file"
UPLOAD_OVERHEAD_BYTES = 64 * 1024

# The web page lives inside the package, so it is installed with it.
_STATIC_DIR = Path(__file__).parent / "static"
# Only the page's own files may run or load, and it may only talk to its own server. Sent as
# a header (not a <meta>) so it also covers framing, and only on the page: /docs keeps working.
_CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
_PAGE_HEADERS = {
    "Content-Security-Policy": _CONTENT_SECURITY_POLICY,
    "Cache-Control": "no-cache",  # revalidate (ETag) so a deploy is seen at once
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


class _StaticFiles(StaticFiles):
    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers.update(_PAGE_HEADERS)
        return response


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    await close_client()
    await engine.dispose()


async def extraction_not_configured(request: Request, exc: ExtractionNotConfigured):
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "Invoice extraction is not available"},
    )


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


async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """A bug must not leak a traceback or an internal message; the id finds it in the log."""
    request_id = request.scope.get("request_id", "")
    logging.getLogger("invoice_api.error").error(
        "Unhandled %s", type(exc).__name__, exc_info=exc, extra={"request_id": request_id}
    )
    return JSONResponse(
        {"detail": "Internal server error", "request_id": request_id},
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        headers={"X-Request-ID": request_id},
    )


def create_app(environment: Environment, enable_docs: bool | None = None) -> FastAPI:
    # The interactive docs list every route and field. Unless forced either way,
    # they are for development only.
    if enable_docs is None:
        enable_docs = environment is not Environment.PRODUCTION
    # /docs is served below (with integrity checks) and ReDoc is not offered at all.
    docs = {"docs_url": None, "redoc_url": None}
    if not enable_docs:
        docs["openapi_url"] = None
    app = FastAPI(
        title="Invoice API",
        summary="Structured data from invoice text or PDF, validated before it is stored.",
        description=_API_DESCRIPTION,
        version=_version(),
        license_info={"name": "MIT", "identifier": "MIT"},
        openapi_tags=_TAGS,
        lifespan=lifespan,
        **docs,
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
        limits={UPLOAD_PATH: settings.MAX_UPLOAD_BYTES + UPLOAD_OVERHEAD_BYTES},
    )
    app.add_middleware(RequestLogMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, hsts=environment is Environment.PRODUCTION)
    app.add_exception_handler(ExtractionNotConfigured, extraction_not_configured)
    app.add_exception_handler(Exception, unexpected_error)

    api_router = APIRouter(prefix="/api")
    api_router.include_router(categories.router)
    api_router.include_router(suppliers.router)
    api_router.include_router(extraction.router)
    api_router.include_router(invoices.router)
    api_router.include_router(auth.router)
    api_router.include_router(users.router)
    api_router.include_router(usage.router)
    api_router.include_router(features.router)
    api_router.include_router(health.router)
    app.include_router(api_router)

    # Only these two routes are added, so an unknown /api path still answers with the
    # API's own JSON 404 (a catch-all mount at / would shadow it).
    @app.get("/", include_in_schema=False)
    async def home() -> FileResponse:
        return FileResponse(_STATIC_DIR / "index.html", headers=_PAGE_HEADERS)

    app.mount("/static", _StaticFiles(directory=_STATIC_DIR), name="static")
    return app


configure_logging(settings.ENVIRONMENT, settings.LOG_LEVEL)
app = create_app(settings.ENVIRONMENT, settings.ENABLE_DOCS)
