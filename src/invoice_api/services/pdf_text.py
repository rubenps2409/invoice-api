"""Read the text of an uploaded PDF, or say why it cannot be used.

A PDF is untrusted input in a complicated format, so this module only *reads*: it
never runs anything in the file, and it refuses the features that exist to run
things (scripts, launch actions, attachments) and anything that is too big to be
an invoice. The file is processed in memory and dropped: it is never stored.
"""

import asyncio
import io
import time
from dataclasses import dataclass
from typing import cast

from pypdf import PdfReader
from pypdf.generic import DictionaryObject

from invoice_api.config import settings

PDF_MAGIC = b"%PDF-"
# Viewers accept the header anywhere in the first kilobyte; so does this.
_MAGIC_WINDOW = 1024
# Less text than this on every page means a scan (or an image-only export).
_MIN_TEXT_CHARS = 20
# Catalog entries that run something when the file is opened, and names that hold
# scripts or attachments. An invoice has none of them.
_ACTIVE_CATALOG_KEYS = ("/OpenAction", "/AA")
_ACTIVE_NAME_KEYS = ("/JavaScript", "/EmbeddedFiles")


class PdfRejected(Exception):
    """The file cannot be used. The message is safe to show to the user."""


class NotAPdf(PdfRejected):
    pass


@dataclass(frozen=True)
class PdfContent:
    pages: int
    # None when the file has no text layer: it is a scan, to be read by the model.
    text: str | None


def looks_like_pdf(data: bytes) -> bool:
    return PDF_MAGIC in data[:_MAGIC_WINDOW]


def _has_active_content(reader: PdfReader) -> bool:
    root = cast(DictionaryObject, reader.trailer["/Root"])
    if any(key in root for key in _ACTIVE_CATALOG_KEYS):
        return True
    names = root.get("/Names")
    return names is not None and any(
        key in cast(DictionaryObject, names.get_object()) for key in _ACTIVE_NAME_KEYS
    )


def read_pdf(data: bytes) -> PdfContent:
    """Blocking and CPU-bound: call it through `read_pdf_async`."""
    if not looks_like_pdf(data):
        raise NotAPdf("The file is not a PDF")
    deadline = time.monotonic() + settings.PDF_PARSE_TIMEOUT_SECONDS
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise PdfRejected("Encrypted PDFs are not supported")
        pages = len(reader.pages)
        if pages == 0:
            raise PdfRejected("The PDF has no pages")
        if pages > settings.MAX_PDF_PAGES:
            raise PdfRejected(f"The PDF has more than {settings.MAX_PDF_PAGES} pages")
        if _has_active_content(reader):
            raise PdfRejected("PDFs with scripts, launch actions or attachments are refused")

        chunks: list[str] = []
        length = 0
        for page in reader.pages:
            if time.monotonic() > deadline:
                raise PdfRejected("The PDF took too long to read")
            chunk = page.extract_text().replace("\x00", "")
            chunks.append(chunk)
            length += len(chunk)
            if length > settings.MAX_INVOICE_TEXT_CHARS:
                raise PdfRejected(
                    f"The text of the PDF is longer than {settings.MAX_INVOICE_TEXT_CHARS} "
                    "characters"
                )
    except PdfRejected:
        raise
    except Exception as exc:  # a malformed file can break the parser in any way
        raise PdfRejected("The PDF is damaged or cannot be read") from exc

    text = "\n".join(chunks).strip()
    return PdfContent(pages=pages, text=text if len(text) >= _MIN_TEXT_CHARS else None)


async def read_pdf_async(data: bytes) -> PdfContent:
    return await asyncio.to_thread(read_pdf, data)
