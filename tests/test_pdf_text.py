import asyncio
import re
import subprocess
import sys
import threading
import time
import zlib

import pytest

from invoice_api.config import settings
from invoice_api.services import pdf_text
from invoice_api.services.concurrency import TooManyInFlight
from invoice_api.services.pdf_parser import Limits, parse
from invoice_api.services.pdf_text import (
    NotAPdf,
    PdfContent,
    PdfRejected,
    read_pdf,
    read_pdf_async,
)
from tests.pdf_factory import INVOICE_LINES, make_pdf

LIMITS = Limits(
    pages=settings.MAX_PDF_PAGES,
    chars=settings.MAX_INVOICE_TEXT_CHARS,
    memory_bytes=0,
    cpu_seconds=0,
)


def test_the_text_of_a_pdf_is_read():
    content = read_pdf(make_pdf([INVOICE_LINES]))

    assert content.pages == 1
    assert content.text is not None
    assert "Total: 121,00 EUR" in content.text
    assert "FACTURA A-1" in content.text


def test_a_compressed_pdf_is_read_too():
    content = read_pdf(make_pdf([INVOICE_LINES], compress=True))

    assert content.text is not None
    assert "IVA 21%" in content.text


def test_the_pages_are_joined():
    content = read_pdf(make_pdf([["one", *INVOICE_LINES], ["two"]]))

    assert content.pages == 2
    assert content.text is not None
    assert content.text.index("one") < content.text.index("two")


async def test_the_async_version_reads_the_same():
    content = await read_pdf_async(1, make_pdf([INVOICE_LINES]))

    assert content.text is not None


def test_a_pdf_without_text_is_a_scan():
    content = read_pdf(make_pdf([[]]))

    assert content.text is None
    assert content.pages == 1


def test_almost_no_text_still_counts_as_a_scan():
    assert read_pdf(make_pdf([["12"]])).text is None


@pytest.mark.parametrize("data", [b"", b"hello", b"PK\x03\x04 zip", b"<html></html>"])
def test_a_file_that_is_not_a_pdf_is_refused(data):
    with pytest.raises(NotAPdf):
        read_pdf(data)


def test_the_header_may_come_after_some_bytes():
    assert read_pdf(b"\n\n" + make_pdf([INVOICE_LINES])).text


def test_a_truncated_pdf_is_refused_not_crashing():
    with pytest.raises(PdfRejected, match="damaged"):
        read_pdf(make_pdf([INVOICE_LINES])[:120])


def test_a_header_followed_by_garbage_is_refused():
    with pytest.raises(PdfRejected, match="damaged"):
        read_pdf(b"%PDF-1.7\n" + bytes(range(256)) * 20)


def test_too_many_pages_are_refused():
    pdf = make_pdf([INVOICE_LINES] * (settings.MAX_PDF_PAGES + 1))

    with pytest.raises(PdfRejected, match="more than"):
        read_pdf(pdf)


def test_the_page_limit_is_inclusive():
    assert read_pdf(make_pdf([INVOICE_LINES] * settings.MAX_PDF_PAGES)).pages == (
        settings.MAX_PDF_PAGES
    )


def test_text_longer_than_an_invoice_is_refused(monkeypatch):
    monkeypatch.setattr(settings, "MAX_INVOICE_TEXT_CHARS", 50)

    with pytest.raises(PdfRejected, match="longer than 50"):
        read_pdf(make_pdf([INVOICE_LINES]))


@pytest.mark.parametrize(
    "extra",
    [
        "/OpenAction << /S /JavaScript /JS (app.alert(1)) >>",
        "/AA << /O << /S /JavaScript /JS (1) >> >>",
        "/Names << /JavaScript << /Names [(a) << /S /JavaScript /JS (1) >>] >> >>",
        "/Names << /EmbeddedFiles << /Names [] >> >>",
    ],
)
def test_pdfs_with_active_content_are_refused(extra):
    with pytest.raises(PdfRejected, match="scripts"):
        read_pdf(make_pdf([INVOICE_LINES], catalog_extra=extra))


@pytest.mark.parametrize(
    "extra",
    [
        "/OpenAction [5 0 R /XYZ null null 0]",
        "/OpenAction [5 0 R /FitH null]",
        "/OpenAction << /S /GoTo /D [5 0 R /Fit] >>",
        "/OpenAction null",
    ],
)
def test_a_file_that_only_says_where_to_open_it_is_read(extra):
    """LibreOffice, LaTeX and many invoicing programs write one of these."""
    content = read_pdf(make_pdf([INVOICE_LINES], catalog_extra=extra))

    assert content.text is not None


@pytest.mark.parametrize(
    "extra",
    [
        "/OpenAction << /S /Launch /F (calc.exe) >>",
        "/OpenAction << /S /URI /URI (https://example.com) >>",
        "/OpenAction << /S /GoTo /D [5 0 R /Fit] /Next << /S /JavaScript /JS (1) >> >>",
        "/OpenAction << /D [5 0 R /Fit] >>",
        "/OpenAction (odd)",
    ],
)
def test_an_open_action_that_does_something_is_refused(extra):
    with pytest.raises(PdfRejected, match="scripts"):
        read_pdf(make_pdf([INVOICE_LINES], catalog_extra=extra))


@pytest.mark.parametrize(
    "pages",
    [
        [["Escaneado con CamScanner"]],
        [["Scanned with CamScanner"], ["Scanned with CamScanner"]],
        [[f"Page {n} of 12"] for n in range(1, 11)],
    ],
)
def test_a_scan_with_a_line_of_the_scanning_app_is_still_a_scan(pages):
    content = read_pdf(make_pdf(pages))

    assert content == PdfContent(pages=len(pages), text=None)


def test_one_page_with_text_makes_it_a_text_file():
    content = read_pdf(make_pdf([["Page 1"], INVOICE_LINES]))

    assert content.text is not None and "Page 1" in content.text


def test_half_a_surrogate_pair_in_a_font_table_does_not_reach_the_text():
    table = (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap "
        "1 begincodespacerange <00> <FF> endcodespacerange "
        "2 beginbfchar <46> <D83D> <54> <D83EDDFE> endbfchar endcmap end end"
    )
    pdf = make_pdf(
        [INVOICE_LINES],
        extra_objects=(f"<< /Length {len(table)} >>\nstream\n{table}\nendstream",),
    ).replace(b"/Encoding /WinAnsiEncoding >>", b"/ToUnicode 6 0 R /FirstChar 0       >>")

    text = parse(pdf, LIMITS).text

    assert text is not None and "\ufffd" in text and "\U0001f9fe" in text
    text.encode()  # what the client of the model does


def test_an_encrypted_pdf_is_refused():
    import io

    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf([INVOICE_LINES]))))
    writer.encrypt("secret")
    buffer = io.BytesIO()
    writer.write(buffer)

    with pytest.raises(PdfRejected, match="Encrypted"):
        read_pdf(buffer.getvalue())


def test_a_slow_file_is_given_up_on(monkeypatch):
    monkeypatch.setattr(settings, "PDF_PARSE_TIMEOUT_SECONDS", 1e-9)

    with pytest.raises(PdfRejected, match="too long"):
        read_pdf(make_pdf([INVOICE_LINES] * 3))


def test_nul_bytes_in_the_text_are_dropped():
    content = read_pdf(make_pdf([["Total \\000 121,00 EUR and more text here"]]))

    assert "\x00" not in (content.text or "")


def test_a_decompression_bomb_is_refused_quickly():
    bomb = zlib.compress(b"BT /F1 11 Tf (x) Tj ET " + b" " * (400 * 1024 * 1024), 9)
    assert len(bomb) < 1024 * 1024  # fits in an upload
    pdf = make_pdf([INVOICE_LINES])
    # Swap the page's content stream for the bomb.
    start = pdf.index(b"stream\n") + len(b"stream\n")
    end = pdf.index(b"\nendstream")
    head = pdf[:start].replace(b"/Length %d" % (end - start), b"/Length %d" % len(bomb))
    head = head.replace(b">>\nstream", b"/Filter /FlateDecode >>\nstream")
    hostile = head + bomb + pdf[end:]

    started = time.monotonic()
    try:
        content = read_pdf(hostile)
    except PdfRejected:
        content = None

    assert time.monotonic() - started < 10
    assert content is None or content.text is None or len(content.text) < 1000


def test_every_eval_invoice_keeps_its_printed_amounts_through_a_pdf():
    """The total check looks the model's total up in the text. A PDF's text comes out of
    a different reader than a pasted text, so every printed amount must survive it."""
    from evals.cases import CASES
    from invoice_api.normalization import printed_amounts

    for case in CASES:
        if case.expected is None:
            continue
        pdf = make_pdf([case.text.split("\n")])
        extracted = parse(pdf, LIMITS).text

        assert extracted is not None, case.id
        missing = printed_amounts(case.text) - printed_amounts(extracted)
        assert not missing, (case.id, missing)


# --- odd files that viewers open ---------------------------------------------------------


def test_accents_and_the_euro_sign_are_read():
    lines = [*INVOICE_LINES, "Papelería Peñón", "Total a pagar: 1.210,00 €"]
    text = read_pdf(make_pdf([lines])).text

    assert text is not None
    assert "Papelería Peñón" in text
    assert "1.210,00 €" in text


@pytest.mark.parametrize("degrees", [90, 180, 270])
def test_a_rotated_page_is_read(degrees):
    text = read_pdf(make_pdf([INVOICE_LINES], page_extra=f"/Rotate {degrees}")).text

    assert text is not None
    assert "121,00" in text


def test_a_wrong_index_is_rebuilt():
    # Mail servers and old generators leave the offset of the table wrong; viewers cope.
    data = re.sub(rb"startxref\n\d+", b"startxref\n7", make_pdf([INVOICE_LINES]))

    text = read_pdf(data).text

    assert text is not None
    assert "FACTURA A-1" in text


def test_text_after_the_end_mark_is_ignored():
    content = read_pdf(make_pdf([INVOICE_LINES]) + b"\r\n<!-- added by a proxy -->\r\n")

    assert content.text is not None
    assert "proxy" not in content.text


def test_an_image_page_does_not_hide_the_text_of_the_others():
    content = read_pdf(make_pdf([[], INVOICE_LINES]))

    assert content.pages == 2
    assert content.text is not None
    assert "121,00" in content.text


# --- odd files that are refused ------------------------------------------------------------


def test_a_pdf_without_pages_is_refused():
    with pytest.raises(PdfRejected):
        read_pdf(make_pdf([]))


def test_scripts_behind_a_reference_are_found():
    data = make_pdf(
        [INVOICE_LINES],
        catalog_extra="/Names 6 0 R",
        extra_objects=("<< /JavaScript << /Names [] >> >>",),
    )

    with pytest.raises(PdfRejected, match="scripts"):
        read_pdf(data)


def test_a_page_tree_that_points_to_itself_ends():
    data = make_pdf([INVOICE_LINES]).replace(b"/Kids [5 0 R]", b"/Kids [2 0 R]")
    started = time.monotonic()

    with pytest.raises(PdfRejected):
        read_pdf(data)
    assert time.monotonic() - started < 5


# --- the process that reads it --------------------------------------------------------------


def _with_content(content: bytes, to_unicode: str = "0041") -> bytes:
    """A one-page file with this content stream, whose font turns the code 41 into the
    given UTF-16 text."""
    cmap = (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /X def "
        "1 begincodespacerange <00> <FF> endcodespacerange "
        f"1 beginbfchar <41> <{to_unicode}> endbfchar endcmap end end"
    ).encode()

    def stream(raw: bytes) -> bytes:
        packed = zlib.compress(raw, 9)
        head = b"<< /Length %d /Filter /FlateDecode >>" % len(packed)
        return head + b"\nstream\n" + packed + b"\nendstream"

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        stream(content),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /ToUnicode 6 0 R >>",
        stream(cmap),
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    size, start = len(objects) + 1, len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n%s" % (size, table)
    return out + b"trailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (size, start)


def test_a_page_that_never_ends_is_cut_at_the_deadline(monkeypatch):
    monkeypatch.setattr(settings, "PDF_PARSE_TIMEOUT_SECONDS", 1.0)
    endless = _with_content(b"BT /F1 12 Tf " + b"(ab) Tj 1 0 0 1 0 0 Tm " * 600_000 + b"ET")
    assert len(endless) < 100_000
    started = time.monotonic()

    with pytest.raises(PdfRejected, match="too long"):
        read_pdf(endless)

    assert time.monotonic() - started < 4  # the parser was killed, not waited for


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no memory ceiling to set")
def test_a_small_file_that_expands_to_gigabytes_is_refused():
    bomb = _with_content(b"BT /F1 12 Tf <" + b"41" * 4_000_000 + b"> Tj ET", "0041" * 250)
    assert len(bomb) < 20_000

    with pytest.raises(PdfRejected, match="too much memory"):
        read_pdf(bomb)


def test_the_parser_gets_no_secret_and_its_complaints_are_not_logged(monkeypatch):
    seen = {}

    def fake_run(command, **kwargs):
        seen.update(kwargs, command=command)
        return subprocess.CompletedProcess(command, 0, stdout=b'{"pages": 1, "text": null}')

    monkeypatch.setattr(pdf_text.subprocess, "run", fake_run)

    assert read_pdf(b"%PDF-1.4") == PdfContent(pages=1, text=None)
    assert set(seen["env"]) <= {"SYSTEMROOT"}
    assert seen["stderr"] == subprocess.DEVNULL
    assert settings.SECRET_KEY not in str(seen["command"])


def test_a_parser_that_dies_without_an_answer_is_a_refusal(monkeypatch):
    def killed(command, **kwargs):
        return subprocess.CompletedProcess(command, -9, stdout=b"")

    monkeypatch.setattr(pdf_text.subprocess, "run", killed)

    with pytest.raises(PdfRejected, match="damaged"):
        read_pdf(b"%PDF-1.4")


async def test_one_user_cannot_take_every_turn(monkeypatch):
    """One file of each user is read at a time, two more wait, and the rest are refused."""
    gate = threading.Event()
    reading = []

    def slow(data):
        reading.append(data)
        gate.wait(5)
        return PdfContent(pages=1, text=None)

    monkeypatch.setattr(pdf_text, "read_pdf", slow)
    mine = [asyncio.create_task(read_pdf_async(1, b"mine")) for _ in range(3)]
    await asyncio.sleep(0.05)

    with pytest.raises(TooManyInFlight):
        await read_pdf_async(1, b"one too many")
    other = asyncio.create_task(read_pdf_async(2, b"other"))
    await asyncio.sleep(0.05)
    assert sorted(reading) == [b"mine", b"other"]

    gate.set()
    await asyncio.gather(*mine, other)
