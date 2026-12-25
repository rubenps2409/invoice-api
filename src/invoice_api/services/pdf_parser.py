"""Reads one PDF in a process of its own. `pdf_text.py` runs this file as a script.

One page can keep a parser busy for minutes, or turn a few hundred bytes into gigabytes,
inside a single call that nothing in the same process can interrupt. Here the operating
system can: the process has a memory ceiling and its parent kills it at the deadline. It is
started with an empty environment, so a flaw in the parser finds no key and no database
address either. That is also why this module imports nothing from the application.
"""

import io
import json
import sys
from dataclasses import dataclass
from typing import cast

from pypdf import PdfReader
from pypdf.generic import DictionaryObject

# Less text than this on every page means a scan (or an image-only export).
_MIN_TEXT_CHARS = 20
# Catalog entries that run something when the file is opened, and names that hold
# scripts or attachments. An invoice has none of them.
_ACTIVE_CATALOG_KEYS = ("/OpenAction", "/AA")
_ACTIVE_NAME_KEYS = ("/JavaScript", "/EmbeddedFiles")


class PdfRejected(Exception):
    """The file cannot be used. The message is safe to show to the user."""


@dataclass(frozen=True)
class PdfContent:
    pages: int
    # None when the file has no text layer: it is a scan, to be read by the model.
    text: str | None


@dataclass(frozen=True)
class Limits:
    pages: int
    chars: int
    memory_bytes: int
    cpu_seconds: int


def _has_active_content(reader: PdfReader) -> bool:
    root = cast(DictionaryObject, reader.trailer["/Root"])
    if any(key in root for key in _ACTIVE_CATALOG_KEYS):
        return True
    names = root.get("/Names")
    return names is not None and any(
        key in cast(DictionaryObject, names.get_object()) for key in _ACTIVE_NAME_KEYS
    )


def parse(data: bytes, limits: Limits) -> PdfContent:
    """The pages and the text of the file. Only `main` makes it safe with a hostile one."""
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise PdfRejected("Encrypted PDFs are not supported")
        pages = len(reader.pages)
        if pages == 0:
            raise PdfRejected("The PDF has no pages")
        if pages > limits.pages:
            raise PdfRejected(f"The PDF has more than {limits.pages} pages")
        if _has_active_content(reader):
            raise PdfRejected("PDFs with scripts, launch actions or attachments are refused")

        chunks: list[str] = []
        length = 0
        for page in reader.pages:
            chunk = page.extract_text().replace("\x00", "")
            chunks.append(chunk)
            length += len(chunk)
            if length > limits.chars:
                raise PdfRejected(
                    f"The text of the PDF is longer than {limits.chars} characters"
                )
    except PdfRejected:
        raise
    except MemoryError as exc:
        raise PdfRejected("The PDF needs too much memory to be read") from exc
    except Exception as exc:  # a malformed file can break the parser in any way
        raise PdfRejected("The PDF is damaged or cannot be read") from exc

    text = "\n".join(chunks).strip()
    return PdfContent(pages=pages, text=text if len(text) >= _MIN_TEXT_CHARS else None)


def _limit_resources(limits: Limits) -> None:
    """Windows has no equivalent: there only the parent's deadline applies (development)."""
    if sys.platform != "win32":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (limits.memory_bytes, limits.memory_bytes))
        # The parent's deadline comes first; this one is for a parent that died.
        resource.setrlimit(resource.RLIMIT_CPU, (limits.cpu_seconds, limits.cpu_seconds))


def main() -> None:
    limits = Limits(**json.loads(sys.argv[1]))
    _limit_resources(limits)
    try:
        content = parse(sys.stdin.buffer.read(), limits)
        answer = {"pages": content.pages, "text": content.text}
    except PdfRejected as exc:
        answer = {"rejected": str(exc)}
    sys.stdout.buffer.write(json.dumps(answer).encode())


if __name__ == "__main__":
    main()
