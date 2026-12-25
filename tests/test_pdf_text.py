import re
import time

import pytest

from invoice_api.config import settings
from invoice_api.services.pdf_text import NotAPdf, PdfRejected, read_pdf, read_pdf_async
from tests.pdf_factory import INVOICE_LINES, make_pdf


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
    content = read_pdf(make_pdf([["page one text here"], ["page two text here"]]))

    assert content.pages == 2
    assert content.text is not None
    assert content.text.index("one") < content.text.index("two")


async def test_the_async_version_reads_the_same():
    content = await read_pdf_async(make_pdf([INVOICE_LINES]))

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
    import zlib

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
        extracted = read_pdf(pdf).text

        assert extracted is not None, case.id
        missing = printed_amounts(case.text) - printed_amounts(extracted)
        assert not missing, (case.id, missing)


# --- odd files that viewers open ---------------------------------------------------------


def test_accents_and_the_euro_sign_are_read():
    text = read_pdf(make_pdf([["Papelería Peñón, S.L.", "Total a pagar: 1.210,00 €"]])).text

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
