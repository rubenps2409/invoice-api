"""Hostile input must end in a clean refusal, never in an unexpected exception (a 500)."""

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from invoice_api.services.extraction import _strip_prompt_tags
from invoice_api.services.pdf_parser import PdfRejected, parse
from tests.pdf_factory import INVOICE_LINES, make_pdf
from tests.test_pdf_text import LIMITS

VALID = make_pdf([INVOICE_LINES])
SLOW_OK = settings(
    max_examples=150,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)


def reads_or_refuses(data: bytes) -> None:
    """In this process: starting another for each of hundreds of small files adds nothing."""
    try:
        parse(data, LIMITS)
    except PdfRejected:
        pass


@SLOW_OK
@given(st.binary(max_size=2_000))
def test_random_bytes_are_refused_cleanly(data):
    reads_or_refuses(data)


@SLOW_OK
@given(st.binary(max_size=2_000))
def test_random_bytes_after_a_pdf_header_are_refused_cleanly(tail):
    reads_or_refuses(b"%PDF-1.7\n" + tail)


@SLOW_OK
@given(
    position=st.integers(0, len(VALID) - 1),
    replacement=st.integers(0, 255),
)
def test_one_flipped_byte_in_a_valid_pdf_never_crashes(position, replacement):
    data = bytearray(VALID)
    data[position] = replacement
    reads_or_refuses(bytes(data))


@SLOW_OK
@given(cut=st.integers(0, len(VALID)))
def test_a_pdf_cut_anywhere_never_crashes(cut):
    reads_or_refuses(VALID[:cut])


@SLOW_OK
@given(st.text(max_size=400))
def test_prompt_tags_can_never_survive_stripping(text):
    cleaned = _strip_prompt_tags(text)
    lowered = "".join(cleaned.lower().split())  # no whitespace of any kind
    assert "<invoice" not in lowered
    assert "</invoice" not in lowered
    assert "<categories" not in lowered
    assert "</categories" not in lowered
