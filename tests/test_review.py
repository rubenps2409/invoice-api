"""What flags an extraction for review, confirming and correcting, and the quality figures."""

from datetime import date

import pytest
from sqlalchemy import select

from invoice_api.main import app
from invoice_api.models import InvoiceCorrection
from invoice_api.schemas.extraction import ExtractedInvoice
from invoice_api.services.extraction import get_extractor
from invoice_api.services.review import ReviewReason, review_reasons
from tests.test_extract_endpoint import EXTRACTED, FakeExtractor, succeed

TODAY = date(2026, 6, 1)
TEXT = (
    "Factura A-1 de Acme S.L., NIF B12345678, 15/03/2026. Base 100,00 IVA 21,00 Total 121,00"
)


def extracted(**overrides) -> ExtractedInvoice:
    return ExtractedInvoice.model_validate(
        {**EXTRACTED, "supplier_tax_id": "B12345678", **overrides}
    )


def reasons(invoice=None, *, text=TEXT, retried=False, today=TODAY):
    return review_reasons(invoice or extracted(), text=text, retried=retried, today=today)


# --- the checks -------------------------------------------------------------------------


def test_a_grounded_invoice_has_no_reason_for_review():
    assert reasons() == []


def test_a_retry_is_a_reason():
    assert reasons(retried=True) == [ReviewReason.RETRIED]


def test_a_scan_is_always_a_reason_because_nothing_can_be_checked():
    assert ReviewReason.SCANNED in reasons(text=None)
    assert ReviewReason.NUMBER_NOT_PRINTED not in reasons(text=None)


def test_a_number_that_is_not_in_the_text_is_flagged():
    assert reasons(extracted(invoice_number="Z-99")) == [ReviewReason.NUMBER_NOT_PRINTED]


@pytest.mark.parametrize("printed", ["A 1", "a-1", "Nº A/1", "A.1"])
def test_punctuation_and_case_do_not_hide_a_printed_number(printed):
    text = f"Factura {printed} 15/03/2026 base 100,00 iva 21,00 total 121,00 B12345678"

    assert reasons(text=text) == []


def test_a_tax_id_that_is_not_in_the_text_is_flagged():
    assert reasons(extracted(supplier_tax_id="B87654321")) == [ReviewReason.TAX_ID_NOT_PRINTED]


def test_a_tax_id_printed_with_separators_still_matches():
    text = "Factura A-1 15/03/2026 CIF B-123.456.78 Base 100,00 IVA 21,00 Total 121,00"

    assert reasons(text=text) == []


def test_an_amount_that_is_not_printed_is_flagged():
    text = "Factura A-1 NIF B12345678 15/03/2026 Base 90,00 IVA 21,00 Total 121,00"

    assert reasons(text=text) == [ReviewReason.BASE_NOT_PRINTED]


def test_a_summed_tax_is_flagged_and_a_printed_withholding_is_not():
    invoice = extracted(
        base_amount="800.00",
        tax_amount="168.00",
        withholding_amount="120.00",
        total_amount="848.00",
    )
    text = (
        "Factura A-1 15/03/2026 NIF B12345678 Base 800,00 IVA 100,00 IVA 68,00 IRPF -120,00"
        " Total 848,00"
    )

    assert reasons(invoice, text=text) == [ReviewReason.TAX_NOT_PRINTED]


def test_a_zero_withholding_needs_no_printed_figure():
    assert ReviewReason.WITHHOLDING_NOT_PRINTED not in reasons()


def test_no_tax_id_is_not_a_reason():
    assert reasons(extracted(supplier_tax_id=None)) == []


@pytest.mark.parametrize("issued", ["1999-12-31", "2026-06-04", "2027-01-01"])
def test_an_implausible_date_is_flagged(issued):
    assert ReviewReason.DATE_IMPLAUSIBLE in reasons(extracted(issue_date=issued))


@pytest.mark.parametrize("issued", ["2000-01-01", "2026-06-02", "2026-06-03"])
def test_the_first_date_and_two_days_ahead_are_tolerated(issued):
    text = TEXT.replace("15/03/2026", issued)

    assert reasons(extracted(issue_date=issued), text=text) == []


# --- the tax by rate ----------------------------------------------------------------------

TWO_RATES = {
    "base_amount": "150.00",
    "tax_amount": "26.00",
    "total_amount": "176.00",
    "tax_lines": [
        {"rate": 21, "base_amount": 100, "tax_amount": 21},
        {"rate": 10, "base_amount": 50, "tax_amount": 5},
    ],
}
TWO_RATES_TEXT = (
    "Factura A-1 15/03/2026 NIF B12345678 Base 21%: 100,00 cuota 21,00"
    " Base 10%: 50,00 cuota 5,00 Total 176,00"
)


def test_a_base_that_is_the_sum_of_the_printed_ones_is_not_flagged():
    assert reasons(extracted(**TWO_RATES), text=TWO_RATES_TEXT) == []


def test_without_the_breakdown_the_same_sums_are_flagged():
    invoice = extracted(**{**TWO_RATES, "tax_lines": []})

    assert reasons(invoice, text=TWO_RATES_TEXT) == [
        ReviewReason.BASE_NOT_PRINTED,
        ReviewReason.TAX_NOT_PRINTED,
    ]


def test_a_figure_of_a_rate_that_is_not_printed_is_flagged_with_the_sums():
    text = TWO_RATES_TEXT.replace("50,00", "40,00")

    assert reasons(extracted(**TWO_RATES), text=text) == [
        ReviewReason.BASE_NOT_PRINTED,
        ReviewReason.TAX_NOT_PRINTED,
        ReviewReason.TAX_BREAKDOWN_NOT_PRINTED,
    ]


def test_a_breakdown_does_not_explain_a_withholding():
    invoice = extracted(
        **{**TWO_RATES, "withholding_amount": "17.00", "total_amount": "159.00"}
    )

    assert reasons(invoice, text=TWO_RATES_TEXT) == [ReviewReason.WITHHOLDING_NOT_PRINTED]


@pytest.mark.parametrize("printed", ["21%", "21 %", "21,00 %", "21.0%"])
def test_a_single_rate_only_has_to_be_printed(printed):
    invoice = extracted(tax_lines=[{"rate": 21, "base_amount": 100, "tax_amount": 21}])
    text = f"Factura A-1 15/03/2026 B12345678 Base 100,00 IVA {printed} 21,00 Total 121,00"

    assert reasons(invoice, text=text) == []


def test_a_rate_that_is_not_printed_is_flagged():
    invoice = extracted(
        base_amount="100.00",
        tax_amount="10.00",
        total_amount="110.00",
        tax_lines=[{"rate": 10, "base_amount": 100, "tax_amount": 10}],
    )
    text = "Factura A-1 15/03/2026 NIF B12345678 Base 100,00 IVA 11,00 Total 110,00 IVA 9,00"

    assert ReviewReason.TAX_BREAKDOWN_NOT_PRINTED in reasons(invoice, text=text)


def test_an_exempt_base_does_not_need_its_zero_printed():
    invoice = extracted(
        tax_amount="0.00",
        total_amount="100.00",
        tax_lines=[{"rate": 0, "base_amount": 100, "tax_amount": 0}],
    )

    text = "Factura A-1 15/03/2026 B12345678 Exenta 100,00 Total 100,00"

    assert reasons(invoice, text=text) == []


@pytest.mark.parametrize(
    ("rate", "flagged"), [(21, False), ("21.04", False), ("21.06", True), (10, True)]
)
@pytest.mark.parametrize("text", [TEXT, None])
def test_a_tax_that_is_not_its_rate_is_flagged(rate, flagged, text):
    invoice = extracted(tax_lines=[{"rate": rate, "base_amount": 100, "tax_amount": 21}])

    assert (ReviewReason.TAX_BREAKDOWN_INCONSISTENT in reasons(invoice, text=text)) is flagged


def test_a_breakdown_that_was_dropped_is_flagged():
    invoice = extracted(tax_lines=[{"rate": 21, "base_amount": 1, "tax_amount": 1}])

    assert invoice.tax_lines is None
    assert reasons(invoice) == [ReviewReason.TAX_BREAKDOWN_INCONSISTENT]


def test_a_year_that_is_not_the_printed_one_is_flagged():
    text = TEXT.replace("A-1", "A-1/2025")

    assert reasons(extracted(issue_date="2025-03-15"), text=text) == [
        ReviewReason.DATE_NOT_PRINTED
    ]


def test_the_date_of_a_scan_cannot_be_looked_up():
    assert ReviewReason.DATE_NOT_PRINTED not in reasons(text=None)


def test_several_reasons_come_together():
    found = reasons(extracted(invoice_number="Z-9", issue_date="1990-01-01"), retried=True)

    assert found == [
        "retried",
        "number_not_printed",
        "date_not_printed",
        "date_implausible",
    ]


# --- through the API ----------------------------------------------------------------------


@pytest.fixture
def use_flagged(client):
    def _use(reason_list=("number_not_printed",), **overrides):
        result = succeed(**overrides)
        extractor = FakeExtractor(
            type(result)(result.invoice, result.attempts, tuple(reason_list))
        )
        app.dependency_overrides[get_extractor] = lambda: extractor

    return _use


async def extract(client, headers, text="Invoice text 1"):
    return await client.post("/api/invoices/extract", json={"text": text}, headers=headers)


async def test_a_flagged_extraction_is_stored_as_needing_review(
    client, headers_a, use_flagged
):
    use_flagged(("retried", "scanned"))

    invoice = (await extract(client, headers_a)).json()

    assert invoice["extracted"] is True
    assert invoice["needs_review"] is True
    assert invoice["review_reasons"] == ["retried", "scanned"]
    assert invoice["reviewed_at"] is None


async def test_a_clean_extraction_needs_no_review(client, headers_a, use_flagged):
    use_flagged(())

    invoice = (await extract(client, headers_a)).json()

    assert (invoice["extracted"], invoice["needs_review"], invoice["review_reasons"]) == (
        True,
        False,
        [],
    )


async def test_a_manual_invoice_is_not_extracted(
    client, headers_a, make_supplier, make_invoice
):
    supplier = await make_supplier(headers_a)

    invoice = await make_invoice(headers_a, supplier["id"])

    assert (invoice["extracted"], invoice["needs_review"]) == (False, False)


async def test_the_list_can_show_only_what_needs_review(client, headers_a, use_flagged):
    use_flagged(("retried",))
    flagged = (await extract(client, headers_a, "one")).json()
    use_flagged((), invoice_number="B-2", issue_date="2026-06-20")
    await extract(client, headers_a, "two")

    pending = await client.get("/api/invoices?needs_review=true", headers=headers_a)
    rest = await client.get("/api/invoices?needs_review=false", headers=headers_a)

    assert [i["id"] for i in pending.json()] == [flagged["id"]]
    assert len(rest.json()) == 1


async def test_confirming_clears_the_flag(client, headers_a, use_flagged):
    use_flagged(("retried",))
    invoice = (await extract(client, headers_a)).json()

    response = await client.post(f"/api/invoices/{invoice['id']}/review", headers=headers_a)

    body = response.json()
    assert response.status_code == 200
    assert body["needs_review"] is False and body["reviewed_at"] is not None
    assert body["review_reasons"] == ["retried"]  # the history stays


async def test_confirming_twice_changes_nothing(client, headers_a, use_flagged):
    use_flagged(("retried",))
    invoice = (await extract(client, headers_a)).json()
    first = (
        await client.post(f"/api/invoices/{invoice['id']}/review", headers=headers_a)
    ).json()

    second = (
        await client.post(f"/api/invoices/{invoice['id']}/review", headers=headers_a)
    ).json()

    assert first["reviewed_at"] == second["reviewed_at"]


async def test_nobody_can_confirm_another_users_invoice(
    client, headers_a, headers_b, use_flagged
):
    use_flagged(("retried",))
    invoice = (await extract(client, headers_a)).json()

    response = await client.post(f"/api/invoices/{invoice['id']}/review", headers=headers_b)

    assert response.status_code == 404
    assert (await client.get(f"/api/invoices/{invoice['id']}", headers=headers_a)).json()[
        "needs_review"
    ] is True


async def test_confirming_needs_a_session(client):
    assert (await client.post("/api/invoices/1/review")).status_code == 401


async def test_correcting_a_field_is_recorded_and_clears_the_flag(
    client, db, headers_a, use_flagged
):
    use_flagged(("number_not_printed",))
    invoice = (await extract(client, headers_a)).json()

    response = await client.patch(
        f"/api/invoices/{invoice['id']}", json={"number": "A-1-FIXED"}, headers=headers_a
    )

    assert response.json()["needs_review"] is False
    fields = (await db.scalars(select(InvoiceCorrection.field))).all()
    assert fields == ["number"]


async def test_a_patch_that_changes_nothing_records_nothing(
    client, db, headers_a, use_flagged
):
    use_flagged(("retried",))
    invoice = (await extract(client, headers_a)).json()

    response = await client.patch(
        f"/api/invoices/{invoice['id']}", json={"number": invoice["number"]}, headers=headers_a
    )

    assert response.json()["needs_review"] is True
    assert (await db.scalars(select(InvoiceCorrection))).all() == []


async def test_marking_paid_is_not_a_correction_and_keeps_the_flag(
    client, db, headers_a, use_flagged
):
    use_flagged(("retried",))
    invoice = (await extract(client, headers_a)).json()

    response = await client.patch(
        f"/api/invoices/{invoice['id']}", json={"status": "paid"}, headers=headers_a
    )

    assert response.json()["needs_review"] is True
    assert (await db.scalars(select(InvoiceCorrection))).all() == []


async def test_editing_a_manual_invoice_records_no_correction(
    client, db, headers_a, make_supplier, make_invoice
):
    supplier = await make_supplier(headers_a)
    invoice = await make_invoice(headers_a, supplier["id"])

    await client.patch(
        f"/api/invoices/{invoice['id']}", json={"number": "OTHER"}, headers=headers_a
    )

    assert (await db.scalars(select(InvoiceCorrection))).all() == []


async def test_deleting_an_invoice_deletes_its_corrections(client, db, headers_a, use_flagged):
    use_flagged(("retried",))
    invoice = (await extract(client, headers_a)).json()
    await client.patch(
        f"/api/invoices/{invoice['id']}", json={"number": "X"}, headers=headers_a
    )

    await client.delete(f"/api/invoices/{invoice['id']}", headers=headers_a)

    assert (await db.scalars(select(InvoiceCorrection))).all() == []


# --- quality -------------------------------------------------------------------------------


async def test_quality_of_a_user_without_extractions(client, headers_a):
    body = (await client.get("/api/usage/quality", headers=headers_a)).json()

    assert body == {
        "extracted_invoices": 0,
        "pending_review": 0,
        "confirmed_without_changes": 0,
        "corrected_invoices": 0,
        "corrections_by_field": {},
        "review_reasons": {},
        "calls_by_outcome": {},
        "average_latency_ms": None,
    }


async def test_quality_counts_reviews_corrections_and_calls(client, headers_a, use_flagged):
    use_flagged(("retried", "scanned"), invoice_number="A-1")
    one = (await extract(client, headers_a, "one")).json()
    use_flagged(("retried",), invoice_number="A-2", issue_date="2026-04-20")
    two = (await extract(client, headers_a, "two")).json()
    use_flagged((), invoice_number="A-3", issue_date="2026-05-20")
    await extract(client, headers_a, "three")
    await client.post(f"/api/invoices/{one['id']}/review", headers=headers_a)
    await client.patch(
        f"/api/invoices/{two['id']}",
        json={"number": "A-2b", "issue_date": "2026-03-16"},
        headers=headers_a,
    )

    body = (await client.get("/api/usage/quality", headers=headers_a)).json()

    assert body["extracted_invoices"] == 3
    assert body["pending_review"] == 0
    assert body["confirmed_without_changes"] == 1
    assert body["corrected_invoices"] == 1
    assert body["corrections_by_field"] == {"issue_date": 1, "number": 1}
    assert body["review_reasons"] == {"retried": 2, "scanned": 1}
    assert body["calls_by_outcome"] == {"ok": 3}
    assert body["average_latency_ms"] == 900


async def test_quality_never_shows_another_users_figures(
    client, headers_a, headers_b, use_flagged
):
    use_flagged(("retried",))
    await extract(client, headers_a)

    body = (await client.get("/api/usage/quality", headers=headers_b)).json()

    assert body["extracted_invoices"] == 0 and body["review_reasons"] == {}


async def test_quality_needs_a_session(client):
    assert (await client.get("/api/usage/quality")).status_code == 401


# --- currency ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "currency", "flagged"),
    [
        (TEXT, "EUR", False),  # the text names no currency: nothing to contradict
        (TEXT + " EUR", "EUR", False),
        (TEXT + " EUR", "USD", True),
        (TEXT + " €", "EUR", False),
        (TEXT + " €", "USD", True),
        (TEXT + " £", "GBP", False),
        (TEXT + " $", "USD", False),
        (TEXT + " $", "CAD", False),  # a dollar sign does not say which dollar
        (TEXT + " $", "EUR", True),
        (TEXT + " USD $", "CAD", True),  # the code wins over the sign
        (TEXT + " Total 10 USD, 9 EUR", "EUR", False),
        (TEXT + " CHF", "CHF", False),
        (TEXT + " EURO", "USD", False),  # a word that merely contains a code is not a code
        (TEXT + " ¥", "JPY", False),
        (TEXT + " ¥", "CNY", False),
    ],
)
def test_the_currency_must_not_contradict_the_text(text, currency, flagged):
    found = reasons(extracted(currency=currency), text=text)

    assert (ReviewReason.CURRENCY_MISMATCH in found) is flagged


def test_a_scan_has_no_text_to_contradict():
    assert ReviewReason.CURRENCY_MISMATCH not in reasons(text=None)


def test_a_brazilian_real_is_not_taken_for_a_dollar_mismatch():
    assert ReviewReason.CURRENCY_MISMATCH not in reasons(
        extracted(currency="BRL"), text=TEXT + " R$ 121,00"
    )
    assert ReviewReason.CURRENCY_MISMATCH in reasons(
        extracted(currency="USD"), text=TEXT + " R$ 121,00"
    )


@pytest.mark.parametrize(
    "words", ["RON BARCELO 70CL 121,00 €", "Curso CAD 3D 121,00 €", "Bomba COP 4,2 121,00 €"]
)
def test_a_word_that_is_also_a_code_does_not_hide_the_sign_of_the_currency(words):
    text = f"{TEXT} {words}"

    assert reasons(text=text) == []
    assert reasons(extracted(currency="USD"), text=text) == [ReviewReason.CURRENCY_MISMATCH]
