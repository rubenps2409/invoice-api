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
from pypdf.generic import ArrayObject, DictionaryObject, NullObject, PdfObject

# Less text than this on every page means a scan (or an image-only export). Scanning apps
# leave a line of their own under the picture ("Scanned with..."), which is not the invoice.
_MIN_TEXT_CHARS = 80
# Names that hold scripts or attachments.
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


def _runs_something(open_action: PdfObject) -> bool:
    """Many programs write one that only says where to open the file ("at page 1"), as a list
    or as a "go to". Anything else does something."""
    action = open_action.get_object()
    if isinstance(action, DictionaryObject):
        return action.get("/S") != "/GoTo" or "/Next" in action
    return not isinstance(action, ArrayObject | NullObject)


def _has_active_content(reader: PdfReader) -> bool:
    root = cast(DictionaryObject, reader.trailer["/Root"])
    if "/AA" in root or ("/OpenAction" in root and _runs_something(root["/OpenAction"])):
        return True
    names = root.get("/Names")
    return names is not None and any(
        key in cast(DictionaryObject, names.get_object()) for key in _ACTIVE_NAME_KEYS
    )


def _clean(text: str) -> str:
    """Without what cannot be stored or sent: NUL, and half of a surrogate pair, which a font
    with a wrong table gives."""
    whole = text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return whole.replace("\x00", "")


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
            chunk = _clean(page.extract_text())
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

    has_text = any(len(chunk.strip()) >= _MIN_TEXT_CHARS for chunk in chunks)
    return PdfContent(pages=pages, text="\n".join(chunks).strip() if has_text else None)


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
