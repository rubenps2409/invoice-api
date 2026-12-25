"""Tiny synthetic PDFs for tests: no real invoice, no extra dependency."""

import zlib


def _escape(line: str) -> str:
    return line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(
    pages: list[list[str]] | None = None,
    *,
    catalog_extra: str = "",
    page_extra: str = "",
    extra_objects: tuple[str, ...] = (),
    compress: bool = False,
) -> bytes:
    """A valid PDF whose pages hold the given lines of text (Helvetica, Windows-1252).

    `catalog_extra` goes inside the catalog dictionary, for the hostile-file tests, and
    `page_extra` inside each page. `extra_objects` are numbered after the pages (with one
    page, the first of them is object 6).
    An empty page list gives pages without any text (what a scan looks like to a text
    reader).
    """
    pages = pages if pages is not None else [[]]
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    # 1 catalog, 2 page tree, 3 font; the pages follow.
    add(b"")  # placeholder, filled below
    add(b"")
    add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    page_ids = []
    for lines in pages:
        ops = ["BT", "/F1 11 Tf", "14 TL", "50 780 Td"]
        ops += [f"({_escape(line)}) Tj T*" for line in lines]
        ops.append("ET")
        stream = "\n".join(ops).encode("cp1252", errors="replace")
        extra = b""
        if compress:
            stream = zlib.compress(stream)
            extra = b" /Filter /FlateDecode"
        content_id = add(
            b"<< /Length %d%s >>\nstream\n" % (len(stream), extra) + stream + b"\nendstream"
        )
        page_ids.append(
            add(
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R %s >>"
                % (content_id, page_extra.encode())
            )
        )
    for body in extra_objects:
        add(body.encode())
    kids = " ".join(f"{i} 0 R" for i in page_ids)
    objects[0] = f"<< /Type /Catalog /Pages 2 0 R {catalog_extra} >>".encode()
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode()

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


INVOICE_LINES = [
    "FACTURA A-1",
    "Acme S.L.  NIF B12345678",
    "Fecha: 15/03/2026",
    "Base imponible: 100,00 EUR",
    "IVA 21%: 21,00 EUR",
    "Total: 121,00 EUR",
]
