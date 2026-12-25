"""The errors of the API: a stable `code` for programs next to a `detail` for people.

The wording of a `detail` may change; a published `code` may not.
"""

from collections.abc import Mapping
from enum import StrEnum
from typing import Any, NamedTuple

from fastapi import BackgroundTasks, HTTPException, status
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from invoice_api.constants import BEARER_SCHEME


class ErrorCode(StrEnum):
    # Account and session
    NOT_AUTHENTICATED = "not_authenticated"
    INVALID_CREDENTIALS = "invalid_credentials"
    SECOND_FACTOR_REQUIRED = "second_factor_required"
    SECOND_FACTOR_INVALID = "second_factor_invalid"
    SECOND_FACTOR_ENABLED = "second_factor_already_enabled"
    SECOND_FACTOR_NOT_ENABLED = "second_factor_not_enabled"
    WRONG_CODE = "wrong_code"
    WRONG_PASSWORD = "wrong_password"
    BREACHED_PASSWORD = "breached_password"
    INVALID_LINK = "invalid_link"
    EMAIL_TAKEN = "email_taken"
    EMAIL_NOT_VERIFIED = "email_not_verified"
    READ_ONLY_KEY = "read_only_key"
    API_KEY_LIMIT = "api_key_limit"
    # Limits
    TOO_MANY_ATTEMPTS = "too_many_attempts"
    TOO_MANY_REQUESTS = "too_many_requests"
    TOO_MANY_EXTRACTIONS = "too_many_extractions"
    DAILY_BUDGET_REACHED = "daily_budget_reached"
    REQUEST_TOO_LARGE = "request_too_large"
    # Extraction. Whether it is the global budget or a busy service is not told apart.
    EXTRACTION_UNAVAILABLE = "extraction_unavailable"
    EXTRACTION_NOT_CONFIGURED = "extraction_not_configured"
    EXTRACTION_INVALID_OUTPUT = "extraction_invalid_output"
    EXTRACTION_TIMEOUT = "extraction_timeout"
    EXTRACTION_PROVIDER_ERROR = "extraction_provider_error"
    UPLOAD_INVALID = "upload_invalid"
    UPLOAD_TIMEOUT = "upload_timeout"
    STORAGE_LIMIT = "storage_limit"
    NOT_A_PDF = "not_a_pdf"
    PDF_REJECTED = "pdf_rejected"
    # Data
    DUPLICATE_INVOICE = "duplicate_invoice"
    DUPLICATE_SUPPLIER = "duplicate_supplier"
    DUPLICATE_TAX_ID = "duplicate_tax_id"
    DUPLICATE_CATEGORY = "duplicate_category"
    IN_USE = "in_use"
    REFERENCE_REMOVED = "reference_removed"
    UNKNOWN_SUPPLIER = "unknown_supplier"
    UNKNOWN_CATEGORY = "unknown_category"
    SUPPLIER_GONE = "supplier_gone"
    INVALID_STATUS_CHANGE = "invalid_status_change"
    INVALID_AMOUNTS = "invalid_amounts"
    INVALID_TAX_LINES = "invalid_tax_lines"
    INVALID_DUE_DATE = "invalid_due_date"
    INVALID_FILTER = "invalid_filter"
    INVALID_CURSOR = "invalid_cursor"
    WEBHOOK_URL_REFUSED = "webhook_url_refused"
    WEBHOOK_LIMIT = "webhook_limit"
    # What any HTTP API answers
    VALIDATION_ERROR = "validation_error"
    NOT_FOUND = "not_found"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    DATABASE_UNAVAILABLE = "database_unavailable"
    INTERNAL_ERROR = "internal_error"
    HTTP_ERROR = "http_error"


class Problem(NamedTuple):
    code: ErrorCode
    detail: str


# Raised from more than one place.
DUPLICATE_INVOICE = Problem(
    ErrorCode.DUPLICATE_INVOICE,
    "An invoice with this number already exists for this supplier",
)
REFERENCE_REMOVED = Problem(
    ErrorCode.REFERENCE_REMOVED, "Supplier or category was removed, retry"
)


class ApiError(HTTPException):
    def __init__(
        self,
        status_code: int,
        problem: Problem,
        headers: Mapping[str, str] | None = None,
        background: BackgroundTasks | None = None,
    ):
        super().__init__(status_code, problem.detail, headers=headers)
        self.code = problem.code
        # FastAPI drops a route's own background tasks when the route raises.
        self.background = background


class ErrorBody(BaseModel):
    """Every error. `detail` is a sentence, or a list of field errors in a 422."""

    detail: str | list[dict[str, Any]]
    code: ErrorCode


# Errors the framework raises by itself (an unknown path, a missing token...).
_FRAMEWORK_CODES = {
    status.HTTP_401_UNAUTHORIZED: ErrorCode.NOT_AUTHENTICATED,
    status.HTTP_404_NOT_FOUND: ErrorCode.NOT_FOUND,
    status.HTTP_405_METHOD_NOT_ALLOWED: ErrorCode.METHOD_NOT_ALLOWED,
    status.HTTP_413_CONTENT_TOO_LARGE: ErrorCode.REQUEST_TOO_LARGE,
    status.HTTP_422_UNPROCESSABLE_CONTENT: ErrorCode.VALIDATION_ERROR,
}


def code_of(exc: StarletteHTTPException) -> ErrorCode:
    if isinstance(exc, ApiError):
        return exc.code
    return _FRAMEWORK_CODES.get(exc.status_code, ErrorCode.HTTP_ERROR)


def unauthorized(problem: Problem, background: BackgroundTasks | None = None) -> ApiError:
    """A 401, with the header that tells the client how to authenticate."""
    return ApiError(
        status.HTTP_401_UNAUTHORIZED,
        problem,
        headers={"WWW-Authenticate": BEARER_SCHEME},
        background=background,
    )


def retry_later(status_code: int, problem: Problem, retry_after_seconds: int) -> ApiError:
    """An error that tells the client when to try again (Retry-After, in seconds)."""
    return ApiError(status_code, problem, headers={"Retry-After": str(retry_after_seconds)})
