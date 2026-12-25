from fastapi import APIRouter

from invoice_api.config import settings
from invoice_api.schemas.features import Features

router = APIRouter(prefix="/features", tags=["features"])


@router.get("", response_model=Features)
async def read_features():
    """Public: the limits and options of this deployment. No secret and nothing per user."""
    return Features(
        email_enabled=bool(settings.SMTP_HOST and settings.SMTP_FROM),
        require_email_verification=settings.REQUIRE_EMAIL_VERIFICATION,
        max_invoice_text_chars=settings.MAX_INVOICE_TEXT_CHARS,
        max_upload_bytes=settings.MAX_UPLOAD_BYTES,
        max_pdf_pages=settings.MAX_PDF_PAGES,
        max_scanned_pdf_pages=settings.MAX_SCANNED_PDF_PAGES,
        max_batch_items=settings.MAX_BATCH_ITEMS,
        trash_retention_days=settings.TRASH_RETENTION_DAYS,
    )
