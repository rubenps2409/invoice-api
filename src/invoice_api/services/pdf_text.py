"""Read the text of an uploaded PDF, or say why it cannot be used.

A PDF is untrusted input in a complicated format, so it is only *read*: nothing in the file
is ever run, and the features that exist to run things (scripts, launch actions,
attachments) are refused, like anything too big to be an invoice. The reading happens in a
process of its own (`pdf_parser.py`) that this module starts and, at the deadline, kills. The
file is processed in memory and dropped: it is never stored.
"""

import asyncio
import json
import math
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from invoice_api.config import settings
from invoice_api.services.concurrency import Slots
from invoice_api.services.pdf_parser import PdfContent, PdfRejected

__all__ = ["NotAPdf", "PdfContent", "PdfRejected", "read_pdf", "read_pdf_async"]

PDF_MAGIC = b"%PDF-"
# Viewers accept the header anywhere in the first kilobyte; so does this.
_MAGIC_WINDOW = 1024
_PARSER = Path(__file__).with_name("pdf_parser.py")
# Windows cannot start Python without this one. Nothing else reaches the parser.
_ENVIRONMENT = {name: os.environ[name] for name in ("SYSTEMROOT",) if name in os.environ}

# One file at a time per user, so nobody takes every turn, and a short line in all: each
# one waiting keeps its file in memory.
_per_user = Slots(running=1, waiting=2)
_in_all = Slots(running=settings.PDF_MAX_CONCURRENT_PARSES, waiting=10)
# Threads of its own, that only wait for the parser: the default ones also hash passwords.
_threads = ThreadPoolExecutor(settings.PDF_MAX_CONCURRENT_PARSES, thread_name_prefix="pdf")


class NotAPdf(PdfRejected):
    pass


def looks_like_pdf(data: bytes) -> bool:
    return PDF_MAGIC in data[:_MAGIC_WINDOW]


def _limits() -> str:
    return json.dumps(
        {
            "pages": settings.MAX_PDF_PAGES,
            "chars": settings.MAX_INVOICE_TEXT_CHARS,
            "memory_bytes": settings.PDF_PARSE_MEMORY_MB * 1024 * 1024,
            "cpu_seconds": math.ceil(settings.PDF_PARSE_TIMEOUT_SECONDS) + 1,
        }
    )


def read_pdf(data: bytes) -> PdfContent:
    """Blocks until the parser ends or is killed: call it through `read_pdf_async`."""
    if not looks_like_pdf(data):
        raise NotAPdf("The file is not a PDF")
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-B", str(_PARSER), _limits()],
            input=data,
            stdout=subprocess.PIPE,
            # What the parser says about a file is text chosen by whoever made the file.
            stderr=subprocess.DEVNULL,
            env=_ENVIRONMENT,
            timeout=settings.PDF_PARSE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise PdfRejected("The PDF took too long to read") from exc
    try:
        answer = json.loads(done.stdout)
    except ValueError as exc:  # it was killed or crashed before it could answer
        raise PdfRejected("The PDF is damaged or cannot be read") from exc
    if "rejected" in answer:
        raise PdfRejected(answer["rejected"])
    return PdfContent(**answer)


async def read_pdf_async(user_id: int, data: bytes) -> PdfContent:
    """`TooManyInFlight` when this user, or everybody together, has too many in line."""
    async with _per_user.slot(user_id), _in_all.slot():
        return await asyncio.get_running_loop().run_in_executor(_threads, read_pdf, data)
