import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from invoice_api.config import settings
from invoice_api.dependencies import (
    DbSession,
    ExtractionUserId,
    NotifierDep,
    enforce_extraction_hit,
    too_many_extractions,
)
from invoice_api.errors import (
    DUPLICATE_INVOICE,
    ApiError,
    ErrorCode,
    Problem,
    code_of,
    retry_later,
)
from invoice_api.models import Category, Invoice
from invoice_api.quotas import ensure_room_for_invoice, ensure_room_for_supplier
from invoice_api.schemas.extraction import (
    BatchExtractionRequest,
    BatchExtractionResult,
    BatchItemResult,
    ExtractionRequest,
)
from invoice_api.schemas.invoice import InvoiceRead
from invoice_api.services.concurrency import (
    InFlightLimit,
    TooManyInFlight,
    get_in_flight_limit,
    model_calls_per_user,
)
from invoice_api.services.extraction import (
    MAX_PROMPT_CATEGORIES,
    ExtractionError,
    ExtractionInvalidOutput,
    ExtractionResult,
    ExtractionTimeout,
    ExtractionUnavailable,
    InvoiceExtractor,
    get_extractor,
)
from invoice_api.services.idempotency import file_hash, find_previous, single_flight, text_hash
from invoice_api.services.invoice_creation import (
    DuplicateInvoiceError,
    create_invoice_from_extraction,
)
from invoice_api.services.llm_usage import record_attempts, reserve_cost
from invoice_api.services.pdf_text import (
    NotAPdf,
    PdfRejected,
    read_pdf_async,
)
from invoice_api.services.usage_limits import UsageLimitExceeded, UsageScope, check_budget
from invoice_api.services.webhooks import CREATED, Notifier

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/invoices", tags=["invoices"])

_USER_BUDGET_REACHED = Problem(
    ErrorCode.DAILY_BUDGET_REACHED, "Daily extraction budget reached"
)
# Says nothing about the global budget: it is not the user's business.
_TEMPORARILY_UNAVAILABLE = Problem(
    ErrorCode.EXTRACTION_UNAVAILABLE, "Invoice extraction is temporarily unavailable"
)
_UPLOAD_TOO_SLOW = Problem(ErrorCode.UPLOAD_TIMEOUT, "The file took too long to arrive")
# Too many model calls or files in flight: free slots appear within seconds.
_BUSY_RETRY_AFTER_SECONDS = 5

_UNPROCESSABLE = status.HTTP_422_UNPROCESSABLE_CONTENT
# Set on the answer to an input that was already extracted (200 instead of 201).
_REPLAY_HEADER = "Idempotent-Replay"

_ERROR_STATUS: dict[type[ExtractionError], tuple[int, ErrorCode]] = {
    ExtractionInvalidOutput: (_UNPROCESSABLE, ErrorCode.EXTRACTION_INVALID_OUTPUT),
    ExtractionTimeout: (status.HTTP_504_GATEWAY_TIMEOUT, ErrorCode.EXTRACTION_TIMEOUT),
    ExtractionUnavailable: (status.HTTP_502_BAD_GATEWAY, ErrorCode.EXTRACTION_PROVIDER_ERROR),
}


_EXTRACT_RESPONSES: dict[int | str, dict[str, Any]] = {
    409: {
        "description": "The invoice already exists for that supplier, or the user stores as "
        "much as is allowed"
    },
    422: {"description": "Invalid input, or no valid invoice could be extracted"},
    429: {
        "description": "The user's daily extraction budget is spent, or too many of their "
        "extractions are running (see Retry-After)"
    },
    502: {"description": "The model API failed"},
    503: {
        "description": "Extraction is not configured, the daily budget of the whole "
        "service is spent, or too many extractions are running (see Retry-After)"
    },
    504: {"description": "The model took too long to answer"},
}
# The category names are read inside the transaction that stores the invoice.
ExtractCall = Callable[[Sequence[str]], Awaitable[ExtractionResult]]


async def _replay(
    db: AsyncSession, user_id: int, source_hash: str, response: Response
) -> Invoice | None:
    """The invoice this same input already produced, if any: no model call, no cost."""
    previous = await find_previous(db, user_id, source_hash)
    if previous is not None:
        response.status_code = status.HTTP_200_OK
        response.headers[_REPLAY_HEADER] = "true"
    return previous


@asynccontextmanager
async def _budgets_enforced() -> AsyncGenerator[None]:
    """Answers for a budget that is spent. The extraction that crosses the limit is served."""
    try:
        yield
    except UsageLimitExceeded as exc:
        if exc.scope == UsageScope.GLOBAL:
            logger.warning(
                "extraction refused: the daily budget of the whole service is spent"
            )
            raise retry_later(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                _TEMPORARILY_UNAVAILABLE,
                exc.retry_after_seconds,
            ) from exc
        raise retry_later(
            status.HTTP_429_TOO_MANY_REQUESTS, _USER_BUDGET_REACHED, exc.retry_after_seconds
        ) from exc


async def _enforce_budget(db: AsyncSession, user_id: int) -> None:
    """Before the work that comes ahead of the model call, such as reading a PDF."""
    async with _budgets_enforced():
        await check_budget(db, user_id)


def _busy() -> ApiError:
    return retry_later(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        _TEMPORARILY_UNAVAILABLE,
        _BUSY_RETRY_AFTER_SECONDS,
    )


@asynccontextmanager
async def _one_at_a_time(
    db: AsyncSession, user_id: int, source_hash: str
) -> AsyncGenerator[None]:
    """The same input from the same user waits for the one before, which may be calling the
    model: whoever waits must not hold a database connection."""
    await db.rollback()
    try:
        async with single_flight.guard(user_id, source_hash):
            yield
    except TooManyInFlight as exc:
        raise too_many_extractions(_BUSY_RETRY_AFTER_SECONDS) from exc


@asynccontextmanager
async def _model_slot(user_id: int, in_flight: InFlightLimit) -> AsyncGenerator[None]:
    """A turn to call the model: one of the few of this user, and one of the service's."""
    try:
        async with model_calls_per_user().slot(user_id):
            try:
                async with in_flight.slot():
                    yield
            except TooManyInFlight as exc:
                logger.warning("extraction refused: too many model calls in flight")
                raise _busy() from exc
    except TooManyInFlight as exc:
        raise too_many_extractions(_BUSY_RETRY_AFTER_SECONDS) from exc


@dataclass(frozen=True)
class _Input:
    """What the model is given, and how big it is: a text, or a scan of some pages."""

    call: ExtractCall
    chars: int = 0
    pages: int = 0


async def _extract_and_store(
    db: AsyncSession,
    user_id: int,
    extractor: InvoiceExtractor,
    in_flight: InFlightLimit,
    given: _Input,
    source_hash: str,
    notify: Notifier,
) -> Invoice:
    """The part that text and files share: the user's categories, the model call inside
    a slot, the usage record, and the stored invoice."""
    # Refused now rather than after paying for the call.
    await ensure_room_for_invoice(db, user_id)
    await ensure_room_for_supplier(db, user_id)
    names = await db.scalars(
        select(Category.name)
        .where(Category.user_id == user_id)
        .order_by(Category.name)
        .limit(MAX_PROMPT_CATEGORIES)
    )
    categories = names.all()

    # The user lookup and the queries above opened a transaction. End it so the
    # pooled connection is not held while the (slow) model call runs.
    await db.rollback()

    async with _model_slot(user_id, in_flight):
        async with _budgets_enforced():
            reservation = await reserve_cost(
                db, user_id, model=extractor.model, chars=given.chars, pages=given.pages
            )
        try:
            result = await given.call(categories)
        except ExtractionError as exc:
            # The tokens were spent even though the extraction failed.
            await record_attempts(
                db, user_id, exc.attempts, model=extractor.model, reservation=reservation
            )
            status_code, code = _ERROR_STATUS[type(exc)]
            raise ApiError(status_code, Problem(code, str(exc))) from exc

    await record_attempts(
        db, user_id, result.attempts, model=extractor.model, reservation=reservation
    )

    try:
        invoice = await create_invoice_from_extraction(
            db,
            user_id,
            result.invoice,
            source_hash=source_hash,
            review_reasons=result.review_reasons,
        )
    except DuplicateInvoiceError as exc:
        raise ApiError(status.HTTP_409_CONFLICT, DUPLICATE_INVOICE) from exc
    await notify.invoice(CREATED, user_id, invoice)
    return invoice


@router.post(
    "/extract",
    response_model=InvoiceRead,
    status_code=status.HTTP_201_CREATED,
    responses=_EXTRACT_RESPONSES,
)
async def extract_invoice(
    data: ExtractionRequest,
    response: Response,
    db: DbSession,
    user_id: ExtractionUserId,
    extractor: Annotated[InvoiceExtractor, Depends(get_extractor)],
    in_flight: Annotated[InFlightLimit, Depends(get_in_flight_limit)],
    notify: NotifierDep,
) -> Invoice:
    """Extract an invoice from raw text and store it as a pending invoice.

    Sending the same text again returns the invoice it already produced (200, with the
    `Idempotent-Replay` header) instead of calling the model again.
    """
    return await _extract_text(data.text, response, db, user_id, extractor, in_flight, notify)


async def _extract_text(
    text: str,
    response: Response,
    db: AsyncSession,
    user_id: int,
    extractor: InvoiceExtractor,
    in_flight: InFlightLimit,
    notify: Notifier,
) -> Invoice:
    source_hash = text_hash(text)
    async with _one_at_a_time(db, user_id, source_hash):
        if (previous := await _replay(db, user_id, source_hash, response)) is not None:
            return previous
        await _enforce_budget(db, user_id)
        return await _extract_and_store(
            db,
            user_id,
            extractor,
            in_flight,
            _Input(lambda categories: extractor.extract(text, categories), chars=len(text)),
            source_hash,
            notify,
        )


@router.post(
    "/extract-batch",
    responses={422: {"description": "Invalid input (too many texts, empty or too long text)"}},
)
async def extract_batch(
    data: BatchExtractionRequest,
    db: DbSession,
    user_id: ExtractionUserId,
    extractor: Annotated[InvoiceExtractor, Depends(get_extractor)],
    in_flight: Annotated[InFlightLimit, Depends(get_in_flight_limit)],
    notify: NotifierDep,
) -> BatchExtractionResult:
    """Extract several texts, one after another. The answer is always 200 with one
    result per text, in order, each carrying the status its own request would have had
    (201 created, 200 replayed, 409, 422, 429...). One failure does not stop the others."""
    results = []
    for index, text in enumerate(data.texts):
        item_response = Response()
        try:
            if index > 0:  # the request itself counted for the first text
                enforce_extraction_hit(user_id)
            invoice = await _extract_text(
                text, item_response, db, user_id, extractor, in_flight, notify
            )
        except HTTPException as exc:
            await db.rollback()
            results.append(
                BatchItemResult(
                    index=index,
                    status_code=exc.status_code,
                    code=code_of(exc),
                    detail=str(exc.detail),
                )
            )
            continue
        except Exception:
            # Whatever else went wrong with one text must not lose what the others made.
            logger.exception("batch extraction: item %s failed", index)
            await db.rollback()
            results.append(
                BatchItemResult(
                    index=index,
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    code=ErrorCode.INTERNAL_ERROR,
                    detail="Something went wrong with this text",
                )
            )
            continue
        replay = item_response.headers.get(_REPLAY_HEADER) == "true"
        results.append(
            BatchItemResult(
                index=index,
                status_code=status.HTTP_200_OK if replay else status.HTTP_201_CREATED,
                replay=replay,
                invoice=InvoiceRead.model_validate(invoice),
            )
        )
    return BatchExtractionResult(results=results)


_FILE_FIELD = "file"
_NOT_AN_UPLOAD = Problem(ErrorCode.UPLOAD_INVALID, "Expected a multipart/form-data upload")


async def _read_upload(request: Request) -> bytes:
    """The uploaded file's bytes. The multipart body is parsed here, after the user was
    authenticated, so an anonymous request never makes the server parse or spool one."""
    try:
        async with asyncio.timeout(settings.UPLOAD_TIMEOUT_SECONDS):
            form = await request.form(
                max_files=1, max_fields=1, max_part_size=settings.MAX_UPLOAD_BYTES
            )
    except TimeoutError as exc:
        # The rest of the file is never read, so the connection cannot be used again.
        raise ApiError(
            status.HTTP_408_REQUEST_TIMEOUT, _UPLOAD_TOO_SLOW, headers={"Connection": "close"}
        ) from exc
    except StarletteHTTPException as exc:
        if exc.status_code == status.HTTP_413_CONTENT_TOO_LARGE:
            raise  # from the middleware that counts the bytes
        raise ApiError(_UNPROCESSABLE, _NOT_AN_UPLOAD) from exc
    except Exception as exc:
        raise ApiError(_UNPROCESSABLE, _NOT_AN_UPLOAD) from exc
    try:
        upload = form.get(_FILE_FIELD)
        if not isinstance(upload, UploadFile):
            raise ApiError(
                _UNPROCESSABLE,
                Problem(ErrorCode.UPLOAD_INVALID, f"Missing the '{_FILE_FIELD}' file field"),
            )
        data = await upload.read(settings.MAX_UPLOAD_BYTES + 1)
    finally:
        await form.close()
    if len(data) > settings.MAX_UPLOAD_BYTES:
        raise ApiError(
            status.HTTP_413_CONTENT_TOO_LARGE,
            Problem(ErrorCode.REQUEST_TOO_LARGE, "The file is too large"),
        )
    return data


@router.post(
    "/extract-file",
    response_model=InvoiceRead,
    status_code=status.HTTP_201_CREATED,
    responses={
        **_EXTRACT_RESPONSES,
        408: {"description": "The file took too long to arrive"},
        413: {"description": "The file is larger than the upload limit"},
        415: {"description": "The file is not a PDF"},
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": [_FILE_FIELD],
                        "properties": {_FILE_FIELD: {"type": "string", "format": "binary"}},
                    }
                }
            },
        }
    },
)
async def extract_invoice_from_file(
    request: Request,
    response: Response,
    db: DbSession,
    user_id: ExtractionUserId,
    extractor: Annotated[InvoiceExtractor, Depends(get_extractor)],
    in_flight: Annotated[InFlightLimit, Depends(get_in_flight_limit)],
    notify: NotifierDep,
) -> Invoice:
    """Extract an invoice from an uploaded PDF and store it as a pending invoice.

    The file is read in memory and discarded. A PDF with a text layer is read as text
    and goes through every check of the text endpoint; a scan is sent whole to the model.
    Sending the same file again returns its invoice (200, `Idempotent-Replay`).
    """
    # Finding the user opened a transaction, and the file arrives as slowly as its sender
    # wants: do not hold a database connection meanwhile.
    await db.rollback()
    data = await _read_upload(request)
    source_hash = file_hash(data)
    async with _one_at_a_time(db, user_id, source_hash):
        if (previous := await _replay(db, user_id, source_hash, response)) is not None:
            return previous
        await _enforce_budget(db, user_id)
        # Parsing a file is slow CPU work: do not hold a database connection meanwhile.
        await db.rollback()

        try:
            content = await read_pdf_async(user_id, data)
        except TooManyInFlight as exc:
            logger.warning("extraction refused: too many files being read")
            raise _busy() from exc
        except NotAPdf as exc:
            raise ApiError(
                status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, Problem(ErrorCode.NOT_A_PDF, str(exc))
            ) from exc
        except PdfRejected as exc:
            raise ApiError(_UNPROCESSABLE, Problem(ErrorCode.PDF_REJECTED, str(exc))) from exc

        text = content.text
        if text is None:
            if content.pages > settings.MAX_SCANNED_PDF_PAGES:
                raise ApiError(
                    _UNPROCESSABLE,
                    Problem(
                        ErrorCode.PDF_REJECTED,
                        "A scanned PDF can have at most "
                        f"{settings.MAX_SCANNED_PDF_PAGES} pages",
                    ),
                )

            given = _Input(
                lambda categories: extractor.extract_pdf(data, categories), pages=content.pages
            )
        else:
            given = _Input(
                lambda categories: extractor.extract(text, categories), chars=len(text)
            )

        return await _extract_and_store(
            db, user_id, extractor, in_flight, given, source_hash, notify
        )
