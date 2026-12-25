from pydantic import BaseModel


class Features(BaseModel):
    """What this deployment allows, so a client does not have to hard-code it."""

    # Emails (verification, password reset) can really be sent.
    email_enabled: bool
    require_email_verification: bool
    max_invoice_text_chars: int
    max_upload_bytes: int
    max_pdf_pages: int
    max_scanned_pdf_pages: int
    max_batch_items: int
    trash_retention_days: int
