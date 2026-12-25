import time
from datetime import date
from decimal import Decimal

import pytest

from invoice_api.normalization import (
    date_is_printed,
    normalize_tax_id,
    printed_amounts,
    supplier_name_key,
)

# --- tax ids ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("B12345678", "B12345678"),
        ("b12345678", "B12345678"),
        ("B-12345678", "B12345678"),
        ("B 12.345.678", "B12345678"),
        ("  B12345678  ", "B12345678"),
        ("ESB12345678", "B12345678"),
        ("ES-B12345678", "B12345678"),
        ("es b65.432.109", "B65432109"),
        ("12345678Z", "12345678Z"),
        ("DE123456789", "DE123456789"),
        ("FR12 345678901", "FR12345678901"),
        ("AB123", "AB123"),  # the shortest and the longest that are accepted
        ("1" * 20, "1" * 20),
    ],
)
def test_tax_ids_are_reduced_to_a_canonical_form(raw, expected):
    assert normalize_tax_id(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "   ",
        "N/A",
        "none",
        "unknown",
        "B1",
        "AB12",
        "12",
        "ABCDEFGH",
        "B123 45678 ñ",
        "1" * 21,
    ],
)
def test_values_that_are_not_tax_ids_become_none(raw):
    assert normalize_tax_id(raw) is None


def test_normalising_twice_changes_nothing():
    once = normalize_tax_id("ES-B65.432.109")

    assert normalize_tax_id(once) == once


def test_a_foreign_vat_number_starting_with_es_is_not_truncated():
    # Only the 11-character "ES" + NIF form is a Spanish VAT number.
    assert normalize_tax_id("ES1234") == "ES1234"
    assert normalize_tax_id("ES123456789012") == "ES123456789012"


# --- supplier names ---------------------------------------------------------


@pytest.mark.parametrize(
    "other",
    [
        "ACME S.L.",
        "Acme, S.L.",
        "ACME, S.L.",
        "acme sl",
        "  Acme   S.L.  ",
        "Acme",
        "Acmé S.L.",
        "Acme S.L.U.",
    ],
)
def test_spellings_of_the_same_company_share_a_key(other):
    assert supplier_name_key(other) == supplier_name_key("Acme S.L.")


@pytest.mark.parametrize(
    "other",
    ["Acme Soluciones S.L.", "Acmes S.L.", "Sacme", "Acme Norte"],
)
def test_different_companies_do_not_share_a_key(other):
    assert supplier_name_key(other) != supplier_name_key("Acme S.L.")


def test_a_legal_form_is_only_dropped_at_the_end():
    assert supplier_name_key("Sa Nostra Viatges") == "sa nostra viatges"
    assert supplier_name_key("S.L. Acme") == "sl acme"


def test_a_name_that_is_only_a_legal_form_keeps_a_usable_key():
    assert supplier_name_key("S.L.") == "sl"
    assert supplier_name_key("...") == "..."


def test_accents_are_ignored():
    assert supplier_name_key("Papelería El Cuaderno") == supplier_name_key(
        "PAPELERIA EL CUADERNO"
    )


# --- amounts printed in an invoice -----------------------------------------


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("Total: 1.512,50 €", "1512.50"),
        ("Total 1,512.50", "1512.50"),
        ("Total: 1512.50", "1512.50"),
        ("Total 1 512,50 EUR", "1512.50"),
        ("Total 1\u00a0512,50 EUR", "1512.50"),
        ("Total CHF 1'512.50", "1512.50"),
        ("Total abono: -54,45 €", "54.45"),
        ("Total 130.00", "130.00"),
        ("Total 12", "12.00"),
        ("TOTAL 101.942,50", "101942.50"),
        ("Importe 1.234", "1234.00"),  # a thousands separator...
        ("Importe 1.234", "1.23"),  # ...or a decimal point: both readings are kept
        ("Total 1.512.000,00", "1512000.00"),
        ("Total 1.512.000", "1512000.00"),  # repeated separators can only group digits
        ("Total 1,512,000", "1512000.00"),
        ("Total CHF 1´512.50", "1512.50"),
        ("Total 1\u2009512,50 EUR", "1512.50"),
        ("Total 12 345 678,90", "12345678.90"),
        ("Total 1,23,456.00", "123456.00"),  # as they are grouped in India
        # Next to other figures, with nothing that says where each one ends
        ("Összesen: 100 000 27 000 127 000 Ft", "127000.00"),
        ("Összesen: 100 000 27 000 127 000 Ft", "27000.00"),
        ("31/12/2026 125 000,00 €", "125000.00"),
        ("2026,100.00,21.00,121.00", "121.00"),
        ("A-1,100.00,21.00,121.00", "100.00"),
    ],
)
def test_printed_amounts_reads_the_usual_number_formats(text, amount):
    assert Decimal(amount) in printed_amounts(text)


def test_printed_amounts_does_not_invent_a_sum():
    text = "Base 600,00 IVA 126,00 Suplidos 45,00 TOTAL 771,00"

    assert Decimal("771.00") in printed_amounts(text)
    assert Decimal("726.00") not in printed_amounts(text)  # base + tax: never printed


def test_repeated_separators_have_a_single_reading():
    assert printed_amounts("Total 1.512.000") == {Decimal("1512000")}
    assert printed_amounts("Total 1.512") == {Decimal("1512"), Decimal("1.51")}


def test_a_part_of_a_number_is_not_a_printed_amount():
    assert printed_amounts("Total 1.512,50") == {Decimal("1512.50")}
    assert Decimal("512.50") not in printed_amounts("Total 21512,50")


@pytest.mark.parametrize("piece", ["1 000 ", "100.00,", "1.", "1,2.3'", "000 000 ", "9" * 50])
def test_reading_the_amounts_takes_time_in_proportion_to_the_text(piece):
    text = piece * (100_000 // len(piece))

    started = time.perf_counter()
    printed_amounts(text)

    assert time.perf_counter() - started < 2


def test_printed_amounts_of_a_text_without_numbers_is_empty():
    assert printed_amounts("No amounts here") == set()


# --- dates --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Fecha: 05/03/2026",
        "Fecha: 5/3/2026.",
        "Datum: 05.03.2026",
        "Factuurdatum: 05-03-2026",
        "Fecha: 05 / 03 / 2026",
        "Fecha\n05\n03\n2026",
        "Fecha: 05/03/26",
        "Date: 03/05/2026",  # month first
        "Date: 2026-03-05T10:00",
        "2026年3月5日",
        "Madrid, 5 de marzo de 2026",
        "a 5 de marzo del año 2026",
        "Invoice date: 5 March 2026",
        "the 5th of March, 2026",
        "Le 5 févr. 2026",
        "Rechnungsdatum 5. März 2026",
        "05-mar-2026",
        "05-MAR-26",
        "05MAR2026",
        "March 5, 2026",
        "Mar. 5th 2026",
        "Mar-05-2026",
        "2026-Mar-05",
        "2026. március 5.",
        "05 MAR 26",
        "20260305",
        "05\u20112011\u2011".replace("2011", "03") + "2026",
        "05\u201303\u20132026",
    ],
)
def test_a_date_is_found_however_it_is_printed(text):
    assert date_is_printed(text, date(2026, 3, 5))


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Factura 2026/0388 - Fecha: 05/03/2025",  # the year is in the number, not the date
        "Factura 05-2026 del 05/03/2025",
        "INV-2026-0305\nDate: March 5, 2025",
        "Fecha: 15/03/2026",
        "Fecha: 05/03/20261",
        "Fecha: 6 de marzo de 2026",
        "Fecha: 05/03",
        "5 licencias a 26,00 EUR. Fecha: 05/03/2025",
        "Factura 5\nVencimiento 2026",
        "5 cajas 26,00 EUR",
        "Ref. 120260305",
    ],
)
def test_another_date_or_loose_figures_are_not_that_date(text):
    assert not date_is_printed(text, date(2026, 3, 5))


@pytest.mark.parametrize("piece", ["5" + " " * 50, "05/", "5 a ", "a 5 ", " a", "年月"])
def test_looking_for_a_date_takes_time_in_proportion_to_the_text(piece):
    text = piece * (200_000 // len(piece))

    started = time.perf_counter()
    date_is_printed(text, date(2026, 5, 5))

    assert time.perf_counter() - started < 1
