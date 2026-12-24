"""POST /api/invoices/extract-file: upload checks, text vs scan, and the shared rules."""

import pytest
from sqlalchemy import select

from invoice_api.config import settings
from invoice_api.main import app
from invoice_api.models import Invoice, LlmCall
from invoice_api.services.extraction import ExtractionTimeout, get_extractor
from tests.conftest import add_llm_call, user_id_of
from tests.pdf_factory import INVOICE_LINES, make_pdf
from tests.test_extract_endpoint import OK_ATTEMPT, FakeExtractor, succeed

URL = "/api/invoices/extract-file"


class FakeFileExtractor(FakeExtractor):
    async def extract_pdf(self, pdf, categories=()):
        self.calls.append(("<pdf>", list(categories)))
        self.pdf = pdf
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


@pytest.fixture
def use_extractor(client):
    def _use(outcome):
        extractor = FakeFileExtractor(outcome)
        app.dependency_overrides[get_extractor] = lambda: extractor
        return extractor

    return _use


def upload(data: bytes, name="invoice.pdf", field="file", content_type="application/pdf"):
    return {"files": {field: (name, data, content_type)}}


async def post(client, headers, data: bytes, **kwargs):
    return await client.post(URL, headers=headers, **upload(data, **kwargs))


async def test_a_pdf_with_text_is_extracted_and_stored(client, headers_a, use_extractor):
    extractor = use_extractor(succeed())

    response = await post(client, headers_a, make_pdf([INVOICE_LINES]))

    assert response.status_code == 201
    assert response.json()["number"] == "A-1"
    ((text, _),) = extractor.calls
    assert "Total: 121,00 EUR" in text


async def test_a_scanned_pdf_is_sent_whole_to_the_model(client, headers_a, use_extractor):
    extractor = use_extractor(succeed())
    pdf = make_pdf([[]])

    response = await post(client, headers_a, pdf)

    assert response.status_code == 201
    assert extractor.calls[0][0] == "<pdf>"
    assert extractor.pdf == pdf


async def test_a_scan_with_too_many_pages_is_refused_before_the_model(
    client, headers_a, use_extractor
):
    extractor = use_extractor(succeed())
    pdf = make_pdf([[]] * (settings.MAX_SCANNED_PDF_PAGES + 1))

    response = await post(client, headers_a, pdf)

    assert response.status_code == 422
    assert extractor.calls == []


async def test_the_categories_of_the_user_are_passed_on(
    client, headers_a, headers_b, use_extractor
):
    extractor = use_extractor(succeed())
    await client.post("/api/categories", json={"name": "Mine"}, headers=headers_a)
    await client.post("/api/categories", json={"name": "Theirs"}, headers=headers_b)

    await post(client, headers_a, make_pdf([INVOICE_LINES]))

    assert extractor.calls[0][1] == ["Mine"]


async def test_the_file_is_never_stored_only_the_invoice(client, headers_a, db, use_extractor):
    use_extractor(succeed())

    await post(client, headers_a, make_pdf([INVOICE_LINES]))

    assert len((await db.scalars(select(Invoice))).all()) == 1
    assert len((await db.scalars(select(LlmCall))).all()) == 1


async def test_a_file_that_is_not_a_pdf_is_415(client, headers_a, use_extractor):
    extractor = use_extractor(succeed())

    response = await post(client, headers_a, b"just text", content_type="application/pdf")

    assert response.status_code == 415
    assert extractor.calls == []


async def test_the_declared_type_and_the_name_do_not_matter_only_the_content(
    client, headers_a, use_extractor
):
    use_extractor(succeed())

    response = await post(
        client, headers_a, make_pdf([INVOICE_LINES]), name="x.exe", content_type="text/plain"
    )

    assert response.status_code == 201


async def test_a_damaged_pdf_is_422(client, headers_a, use_extractor):
    use_extractor(succeed())

    response = await post(client, headers_a, make_pdf([INVOICE_LINES])[:100])

    assert response.status_code == 422


async def test_a_pdf_with_a_script_is_422(client, headers_a, use_extractor):
    use_extractor(succeed())
    pdf = make_pdf([INVOICE_LINES], catalog_extra="/OpenAction << /S /JavaScript /JS (1) >>")

    response = await post(client, headers_a, pdf)

    assert response.status_code == 422
    assert "scripts" in response.json()["detail"]


async def test_a_missing_file_field_is_422(client, headers_a, use_extractor):
    use_extractor(succeed())

    response = await post(client, headers_a, make_pdf([INVOICE_LINES]), field="other")

    assert response.status_code == 422


async def test_a_json_body_instead_of_a_file_is_422(client, headers_a, use_extractor):
    use_extractor(succeed())

    response = await client.post(URL, json={"text": "x"}, headers=headers_a)

    assert response.status_code == 422


async def test_a_file_over_the_limit_is_413(client, headers_a, use_extractor, monkeypatch):
    use_extractor(succeed())
    big = make_pdf([INVOICE_LINES]) + b" " * (settings.MAX_UPLOAD_BYTES + 100_000)

    response = await post(client, headers_a, big)

    assert response.status_code == 413


async def test_two_files_are_refused(client, headers_a, use_extractor):
    use_extractor(succeed())
    pdf = make_pdf([INVOICE_LINES])

    response = await client.post(
        URL, headers=headers_a, files=[("file", ("a.pdf", pdf)), ("file", ("b.pdf", pdf))]
    )

    assert response.status_code == 422


async def test_without_a_token_nothing_is_parsed(client, use_extractor):
    extractor = use_extractor(succeed())

    response = await post(client, {}, make_pdf([INVOICE_LINES]))

    assert response.status_code == 401
    assert extractor.calls == []


async def test_a_user_over_budget_is_refused_before_the_file_is_read(
    client, headers_a, db, use_extractor
):
    extractor = use_extractor(succeed())
    await add_llm_call(db, await user_id_of(client, headers_a), "1.00")

    response = await post(client, headers_a, b"not even a pdf")

    assert response.status_code == 429
    assert extractor.calls == []


async def test_a_failed_extraction_is_recorded_and_mapped(
    client, headers_a, db, use_extractor
):
    use_extractor(ExtractionTimeout("slow", [OK_ATTEMPT]))

    response = await post(client, headers_a, make_pdf([INVOICE_LINES]))

    assert response.status_code == 504
    assert len((await db.scalars(select(LlmCall))).all()) == 1


async def test_the_same_invoice_in_another_file_is_a_409(client, headers_a, use_extractor):
    use_extractor(succeed())
    await post(client, headers_a, make_pdf([INVOICE_LINES]))

    # The same invoice in a different file: the model is asked again, and it is a duplicate.
    again = await post(client, headers_a, make_pdf([INVOICE_LINES], compress=True))

    assert again.status_code == 409


async def test_the_openapi_describes_the_upload(client):
    schema = (await client.get("/openapi.json")).json()

    body = schema["paths"][URL.replace("/api/", "/api/v1/", 1)]["post"]["requestBody"][
        "content"
    ]["multipart/form-data"]
    assert body["schema"]["properties"]["file"]["format"] == "binary"


async def test_a_pdf_bigger_than_a_json_body_but_within_the_upload_limit_is_accepted(
    client, headers_a, use_extractor
):
    use_extractor(succeed())
    # Trailing bytes after %%EOF are allowed by readers: a plausible "big" invoice PDF.
    big = make_pdf([INVOICE_LINES]) + b"\n%" + b"x" * (settings.MAX_REQUEST_BODY_BYTES * 3)

    response = await post(client, headers_a, big)

    assert response.status_code == 201


async def test_the_json_endpoints_keep_the_small_limit(client, headers_a):
    response = await client.post(
        "/api/invoices/extract",
        content=b'{"text": "' + b"a" * (settings.MAX_REQUEST_BODY_BYTES + 10) + b'"}',
        headers={**headers_a, "Content-Type": "application/json"},
    )

    assert response.status_code == 413


async def test_the_same_file_twice_is_answered_from_the_stored_invoice(
    client, headers_a, use_extractor
):
    extractor = use_extractor(succeed())
    pdf = make_pdf([INVOICE_LINES])
    first = await post(client, headers_a, pdf)

    second = await post(client, headers_a, pdf)

    assert (first.status_code, second.status_code) == (201, 200)
    assert second.headers["Idempotent-Replay"] == "true"
    assert second.json() == first.json()
    assert len(extractor.calls) == 1


async def test_a_text_and_a_file_never_share_a_hash(client, headers_a, use_extractor):
    from invoice_api.services.idempotency import file_hash, text_hash

    assert file_hash(b"abc") != text_hash("abc")
