import asyncio
import json
from decimal import Decimal

import pytest

from evals.cases import CASES, EvalCase
from evals.runner import (
    format_repeated,
    format_report,
    history_entry,
    run_eval,
    run_eval_repeated,
    save_report,
)
from evals.scoring import FIELDS, score_case, summarize
from invoice_api.config import settings
from invoice_api.schemas.extraction import ExtractedInvoice
from invoice_api.services.extraction import (
    Attempt,
    AttemptOutcome,
    ExtractionInvalidOutput,
    ExtractionResult,
    ExtractionTimeout,
)


class _ReadsScans:
    """What the scripted extractors share: a scan is answered like its text."""

    async def extract(self, text, categories):
        raise NotImplementedError

    async def extract_pdf(self, pdf, categories):
        case = next(c for c in CASES if c.pdf is not None and c.pdf.read_bytes() == pdf)
        return await self.extract(case.text, categories)


CASE = EvalCase(
    id="c1",
    description="d",
    text="text",
    expected={
        "supplier_name": "Acme S.L.",
        "supplier_tax_id": "B12345678",
        "invoice_number": "A-1",
        "issue_date": "2026-03-15",
        "base_amount": "100.00",
        "tax_amount": "21.00",
        "tax_lines": [{"rate": "21", "base_amount": "100.00", "tax_amount": "21.00"}],
        "withholding_amount": "0.00",
        "total_amount": "121.00",
        "currency": "EUR",
        "category_name": "Utilities",
    },
)
REFUSAL = EvalCase(id="r1", description="d", text="hi", expected=None)


def invoice(**overrides) -> ExtractedInvoice:
    data = {**(CASE.expected or {}), **overrides}
    return ExtractedInvoice.model_validate(data)


# --- score_case -------------------------------------------------------------


def test_a_perfect_extraction_scores_every_field():
    score = score_case(CASE, invoice())

    assert score.correct
    assert score.field_results == dict.fromkeys(FIELDS, True)


@pytest.mark.parametrize(
    ("lines", "shown"),
    [
        ([], "none"),
        ("not a breakdown", "None"),
        ([{"rate": 10, "base_amount": 100, "tax_amount": 21}], "10% 100.00 + 21.00"),
    ],
    ids=["missing", "dropped", "another-rate"],
)
def test_a_wrong_breakdown_is_reported(lines, shown):
    score = score_case(CASE, invoice(tax_lines=lines))

    assert not score.correct
    assert score.mismatches == {"tax_lines": ("21% 100.00 + 21.00", shown)}


@pytest.mark.parametrize("wrong", [None, "A98765432"], ids=["missing", "other-company"])
def test_a_wrong_or_missing_tax_id_is_reported(wrong):
    score = score_case(CASE, invoice(supplier_tax_id=wrong))

    assert not score.correct
    assert [f for f, ok in score.field_results.items() if not ok] == ["supplier_tax_id"]
    assert score.mismatches == {"supplier_tax_id": ("B12345678", str(wrong))}


def test_an_invented_tax_id_is_reported_when_none_was_printed():
    case = EvalCase(
        id="c2",
        description="d",
        text="t",
        expected={**(CASE.expected or {}), "supplier_tax_id": None},
    )

    score = score_case(case, invoice(supplier_tax_id="B12345678"))

    assert not score.correct
    assert score.mismatches == {"supplier_tax_id": ("None", "B12345678")}


def test_each_wrong_field_is_reported():
    wrong = invoice(
        invoice_number="B-2",
        base_amount="90.00",
        tax_amount="31.00",
        category_name=None,
    )

    score = score_case(CASE, wrong)

    assert not score.correct
    failed = {f for f, ok in score.field_results.items() if not ok}
    assert failed == {
        "invoice_number",
        "base_amount",
        "tax_amount",
        "tax_lines",
        "category_name",
    }


def test_mismatches_record_expected_and_actual_values():
    score = score_case(CASE, invoice(issue_date="2026-11-03", category_name="Marketing"))

    assert score.mismatches == {
        "issue_date": ("2026-03-15", "2026-11-03"),
        "category_name": ("Utilities", "Marketing"),
    }


def test_a_correct_extraction_has_no_mismatches():
    assert score_case(CASE, invoice()).mismatches == {}


async def test_the_printed_report_shows_expected_and_actual_values():
    class WrongDate(_ReadsScans):
        model = "fake-model"

        async def extract(self, text, categories):
            case = next(c for c in CASES if c.text == text)
            if case.expected is None:
                raise ExtractionInvalidOutput("no invoice", [])
            data = {**case.expected, "issue_date": "2000-01-01"}
            return ExtractionResult(ExtractedInvoice.model_validate(data), [])

    text = format_report(await run_eval(WrongDate()))

    assert "issue_date: expected '2026-" in text
    assert "got '2000-01-01'" in text


def test_supplier_comparison_ignores_case_and_surrounding_spaces():
    assert score_case(CASE, invoice(supplier_name="ACME s.l.")).correct


def test_amounts_are_compared_as_numbers_not_text():
    assert score_case(CASE, invoice(base_amount="100", total_amount="121")).correct


def test_a_failed_extraction_counts_every_field_as_wrong():
    error = ExtractionTimeout("slow", [Attempt(AttemptOutcome.TIMEOUT)])

    score = score_case(CASE, error)

    assert not score.correct
    assert score.field_results == dict.fromkeys(FIELDS, False)
    assert score.error == "ExtractionTimeout"


def test_refusal_cases_are_correct_only_when_the_output_was_invalid():
    refused = ExtractionInvalidOutput("no invoice", [Attempt(AttemptOutcome.INVALID_OUTPUT)])
    timed_out = ExtractionTimeout("slow", [Attempt(AttemptOutcome.TIMEOUT)])

    assert score_case(REFUSAL, refused).correct
    assert not score_case(REFUSAL, timed_out).correct  # an outage is not a refusal
    assert not score_case(REFUSAL, invoice()).correct  # invented an invoice


def test_an_invented_invoice_shows_the_figures_but_no_names():
    made_up = invoice(
        supplier_name="Secret Supplier S.L.",
        base_amount="645.00",
        tax_amount="126.00",
        total_amount="771.00",
        currency="USD",
    )

    score = score_case(REFUSAL, made_up)

    assert not score.correct
    expected, got = score.mismatches["returned_instead_of_refusing"]
    assert expected == "a refusal"
    assert got == "base=645.00 tax=126.00 withholding=0.00 total=771.00 currency=USD"
    assert "Secret" not in got


def test_a_real_refusal_or_an_outage_adds_no_mismatch():
    refused = ExtractionInvalidOutput("no invoice", [Attempt(AttemptOutcome.INVALID_OUTPUT)])
    timed_out = ExtractionTimeout("slow", [Attempt(AttemptOutcome.TIMEOUT)])

    assert score_case(REFUSAL, refused).mismatches == {}
    assert score_case(REFUSAL, timed_out).mismatches == {}


async def test_the_repeated_report_counts_what_the_model_invented_instead_of_refusing():
    class Inventor(_ReadsScans):
        model = "m"

        async def extract(self, text, categories):
            return ExtractionResult(
                invoice(base_amount="645.00", tax_amount="126.00", total_amount="771.00"),
                [Attempt(AttemptOutcome.OK)],
            )

    only_refusal = (EvalCase(id="r1", description="d", text="x", expected=None),)

    report = await run_eval_repeated(Inventor(), 3, only_refusal)

    assert report.case_pass_counts() == {"r1": 0}
    assert "returned_instead_of_refusing" in format_repeated(report)
    assert "base=645.00" in format_repeated(report)
    assert "(3x)" in format_repeated(report)


def test_usage_is_carried_into_the_score():
    score = score_case(CASE, invoice(), attempts=2, input_tokens=900, output_tokens=50)

    assert (score.attempts, score.input_tokens, score.output_tokens) == (2, 900, 50)


# --- summarize --------------------------------------------------------------


def test_summary_computes_field_invoice_and_refusal_accuracy():
    scores = [
        score_case(CASE, invoice()),
        score_case(CASE, invoice(category_name=None)),
        score_case(REFUSAL, ExtractionInvalidOutput("x", [])),
        score_case(REFUSAL, invoice()),
    ]

    summary = summarize(scores)

    assert (summary.extraction_cases, summary.refusal_cases) == (2, 2)
    assert summary.invoice_accuracy == 0.5
    assert summary.refusal_accuracy == 0.5
    assert summary.field_accuracy["category_name"] == 0.5
    assert summary.field_accuracy["total_amount"] == 1.0
    # Two invoices, one wrong field among all of them.
    total_fields = 2 * len(FIELDS)
    assert summary.overall_field_accuracy == pytest.approx((total_fields - 1) / total_fields)


def test_summary_without_refusal_cases_has_no_refusal_accuracy():
    assert summarize([score_case(CASE, invoice())]).refusal_accuracy is None


# --- run_eval with a scripted extractor -------------------------------------


class PerfectExtractor(_ReadsScans):
    """Answers every case with its expected value (refuses the refusal cases)."""

    model = "fake-model"

    async def extract(self, text, categories):
        case = next(c for c in CASES if c.text == text)
        attempt = Attempt(AttemptOutcome.OK, input_tokens=1000, output_tokens=100)
        if case.expected is None:
            raise ExtractionInvalidOutput(
                "no invoice", [Attempt(AttemptOutcome.INVALID_OUTPUT, 800, 20)]
            )
        return ExtractionResult(ExtractedInvoice.model_validate(case.expected), [attempt])


class BrokenExtractor(_ReadsScans):
    model = "fake-model"

    async def extract(self, text, categories):
        raise ExtractionTimeout("slow", [Attempt(AttemptOutcome.TIMEOUT)])


async def test_a_perfect_extractor_scores_one_hundred_percent():
    report = await run_eval(PerfectExtractor())

    assert report.summary.invoice_accuracy == 1.0
    assert report.summary.overall_field_accuracy == 1.0
    assert report.summary.refusal_accuracy == 1.0
    assert all(s.correct for s in report.scores)


async def test_report_adds_up_tokens_and_estimates_the_cost():
    report = await run_eval(PerfectExtractor())

    extraction = sum(1 for c in CASES if c.expected is not None)
    refusals = len(CASES) - extraction
    assert report.input_tokens == extraction * 1000 + refusals * 800
    assert report.output_tokens == extraction * 100 + refusals * 20
    assert report.cost_usd > Decimal(0)


async def test_a_broken_extractor_scores_zero_without_crashing():
    report = await run_eval(BrokenExtractor())

    assert report.summary.invoice_accuracy == 0.0
    assert report.summary.refusal_accuracy == 0.0
    assert {s.error for s in report.scores} == {"ExtractionTimeout"}


async def test_saved_report_is_json_and_never_contains_invoice_texts(tmp_path):
    report = await run_eval(PerfectExtractor())

    path = save_report(report, tmp_path / "out" / "latest.json")
    raw = path.read_text(encoding="utf-8")

    data = json.loads(raw)
    assert data["model"] == "fake-model"
    assert len(data["scores"]) == len(CASES)
    assert all(c.text not in raw for c in CASES)


async def test_the_printed_report_lists_failures_and_totals():
    text = format_report(await run_eval(BrokenExtractor()))

    assert "FAIL" in text
    assert "ExtractionTimeout" in text
    assert "Estimated cost" in text
    assert "Invoices fully correct: 0.0%" in text


# --- repeated runs ----------------------------------------------------------


class FlakyExtractor(_ReadsScans):
    """Reads one date wrongly on every other call to the same case."""

    model = "fake-model"
    flaky_case = "es_utility_with_due_date"

    def __init__(self):
        self.calls = 0

    async def extract(self, text, categories):
        case = next(c for c in CASES if c.text == text)
        if case.expected is None:
            raise ExtractionInvalidOutput(
                "no invoice", [Attempt(AttemptOutcome.INVALID_OUTPUT)]
            )
        data = dict(case.expected)
        if case.id == self.flaky_case:
            self.calls += 1
            if self.calls % 2 == 0:
                data["issue_date"] = "2026-05-02"
        return ExtractionResult(
            ExtractedInvoice.model_validate(data), [Attempt(AttemptOutcome.OK, 10, 5)]
        )


async def test_repeating_a_stable_extractor_passes_every_case_every_time():
    report = await run_eval_repeated(PerfectExtractor(), runs=3)

    assert set(report.case_pass_counts().values()) == {3}
    assert report.invoice_accuracies() == [1.0, 1.0, 1.0]


async def test_repeated_runs_expose_a_flaky_case():
    report = await run_eval_repeated(FlakyExtractor(), runs=4)

    counts = report.case_pass_counts()
    assert counts[FlakyExtractor.flaky_case] == 2
    assert all(n == 4 for case, n in counts.items() if case != FlakyExtractor.flaky_case)
    assert min(report.invoice_accuracies()) < max(report.invoice_accuracies())


async def test_the_repeated_report_counts_each_wrong_value():
    report = await run_eval_repeated(FlakyExtractor(), runs=4)

    text = format_repeated(report)

    assert "es_utility_with_due_date" in text
    assert "2/4" in text
    assert "not stable" in text
    assert "got '2026-05-02'  (2x)" in text


async def test_repeated_report_adds_up_cost_and_tokens():
    single = await run_eval(PerfectExtractor())

    report = await run_eval_repeated(PerfectExtractor(), runs=3)

    assert report.input_tokens == 3 * single.input_tokens
    assert report.cost_usd == 3 * single.cost_usd


async def test_repeated_report_is_saved_as_json(tmp_path):
    report = await run_eval_repeated(PerfectExtractor(), runs=2)

    path = save_report(report, tmp_path / "latest.json")

    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(data["runs"]) == 2
    assert all(c.text not in path.read_text(encoding="utf-8") for c in CASES)


async def test_zero_runs_is_rejected():
    with pytest.raises(ValueError):
        await run_eval_repeated(PerfectExtractor(), runs=0)


class RetryingExtractor(_ReadsScans):
    """Needs a second model call on every other call to one case."""

    model = "fake-model"
    retried_case = "large_amount"

    def __init__(self):
        self.calls = 0

    async def extract(self, text, categories):
        case = next(c for c in CASES if c.text == text)
        if case.expected is None:
            raise ExtractionInvalidOutput(
                "no invoice",
                [
                    Attempt(AttemptOutcome.INVALID_OUTPUT),
                    Attempt(AttemptOutcome.INVALID_OUTPUT),
                ],
            )
        attempts = [Attempt(AttemptOutcome.OK, 10, 5)]
        if case.id == self.retried_case:
            self.calls += 1
            if self.calls % 2 == 1:
                attempts.insert(
                    0, Attempt(AttemptOutcome.INVALID_OUTPUT, 10, 5, detail="bad json")
                )
        return ExtractionResult(ExtractedInvoice.model_validate(case.expected), attempts)


async def test_retries_that_end_well_are_still_visible():
    report = await run_eval_repeated(RetryingExtractor(), runs=4)

    assert set(report.case_pass_counts().values()) == {4}  # all pass...
    retries = report.retry_counts()
    assert retries[RetryingExtractor.retried_case] == 2  # ...but one needed retries
    assert "large_amount" in retries
    assert all(n == 0 for c, n in retries.items() if c != RetryingExtractor.retried_case)
    assert not any(c.startswith("refuse_") for c in retries)  # refusals excluded
    assert "needed a retry in 2/4 runs" in format_repeated(report)


async def test_a_stable_extractor_never_reports_retries():
    report = await run_eval_repeated(PerfectExtractor(), runs=3)

    assert set(report.retry_counts().values()) == {0}
    assert "retry" not in format_repeated(report)


# --- cost per invoice and the history ----------------------------------------------------


async def test_the_report_shows_the_cost_per_invoice():
    class Fixed(_ReadsScans):
        model = "m"

        async def extract(self, text, categories):
            attempt = Attempt(AttemptOutcome.OK, input_tokens=1000, output_tokens=100)
            return ExtractionResult(invoice(), [attempt])

    cases = (CASE, EvalCase(id="c2", description="d", text="t2", expected=CASE.expected))
    report = await run_eval(Fixed(), cases)

    text = format_report(report)

    assert "Cost per invoice: mean $" in text and "p95 $" in text and "max $" in text
    assert "Cost per invoice" in format_repeated(await run_eval_repeated(Fixed(), 2, cases))


def test_cost_statistics_skip_refusals_and_use_the_nearest_rank():
    from evals.runner import cost_per_invoice

    def score(case_id, cost, refusal=False):
        return score_case(
            REFUSAL if refusal else CASE,
            invoice(),
            attempts=1,
            cost_usd=Decimal(cost),
        )

    scores = [
        score("a", 1),
        score("b", 2),
        score("r", 9, refusal=True),
    ]

    stats = cost_per_invoice(scores)

    assert stats["mean"] * 4 == stats["max"] * 3  # 1.5 and 2 units: the refusal is left out
    assert stats["p95"] == stats["max"]  # two values: the 95th percentile is the larger
    assert cost_per_invoice([]) == {}


# --- the command line ----------------------------------------------------------------------


@pytest.fixture
def fake_run(monkeypatch, tmp_path):
    """`runner.main` with a scripted extractor, writing to a scratch folder. The settings it
    changes are put back afterwards."""
    from evals import history, runner
    from invoice_api.config import settings
    from invoice_api.services import extraction

    for name in (
        "LLM_MODEL",
        "LLM_EFFORT",
        "LLM_OUTPUT_MODE",
        "LLM_INPUT_PRICE_PER_MTOK",
        "LLM_OUTPUT_PRICE_PER_MTOK",
    ):
        monkeypatch.setattr(settings, name, getattr(settings, name))

    async def extractor():
        fake = PerfectExtractor()
        fake.model = settings.LLM_MODEL
        return fake

    entries = []
    monkeypatch.setattr(extraction, "get_extractor", extractor)
    monkeypatch.setattr(runner, "RESULTS_FILE", tmp_path / "latest.json")
    monkeypatch.setattr(history, "append", entries.append)

    def run(*args: str):
        runner.main(list(args))
        return {path.name for path in tmp_path.iterdir()}, entries

    return run


def test_a_run_with_the_default_setup_is_the_latest_one(fake_run):
    files, entries = fake_run("--mode", "json")

    assert files == {"latest.json"}
    assert entries[0].invoice_accuracy == 1.0


def test_another_model_is_priced_and_saved_apart(fake_run):
    files, entries = fake_run("--model", "claude-other", "--prices", "2,10", "--effort", "low")

    assert files == {"latest-claude-other-low.json"}
    assert (entries[0].model, entries[0].effort) == ("claude-other", "low")
    extractions = sum(case.expected is not None for case in CASES)
    refusals = len(CASES) - extractions
    expected = (
        extractions * (1000 * 2 + 100 * 10) + refusals * (800 * 2 + 20 * 10)
    ) / Decimal(1_000_000)
    assert Decimal(entries[0].cost_usd) == expected


def test_a_partial_run_saves_nothing(fake_run):
    assert fake_run("--only", CASES[0].id) == (set(), [])


@pytest.mark.parametrize(
    "args",
    [
        ["--model", "claude-other"],  # its cost would be worked out with other prices
        ["--model", "claude-other", "--prices", "2"],
        ["--model", "claude-other", "--prices", "a,b"],
        ["--effort", "enormous"],
        ["--only", "not-a-case"],
        ["--runs", "0"],
    ],
)
def test_wrong_options_stop_before_calling_the_model(fake_run, args):
    with pytest.raises(SystemExit):
        fake_run(*args)


async def test_the_first_case_runs_alone_and_the_order_is_kept():
    """It writes the prompt cache the others read; the rest overlap, a few at a time."""
    running, most, alone = 0, 0, []

    class Watched(PerfectExtractor):
        async def extract(self, text, categories):
            nonlocal running, most
            running += 1
            most = max(most, running)
            alone.append(running == 1)
            await asyncio.sleep(0.001)
            running -= 1
            return await super().extract(text, categories)

    report = await run_eval(Watched())

    assert alone[0]
    assert 1 < most <= 8
    assert [score.case_id for score in report.scores] == [case.id for case in CASES]


async def test_a_retry_with_the_fallback_costs_what_the_fallback_costs(monkeypatch):
    monkeypatch.setattr(settings, "LLM_FALLBACK_MODEL", "big")
    monkeypatch.setattr(settings, "LLM_FALLBACK_INPUT_PRICE_PER_MTOK", Decimal(2))
    monkeypatch.setattr(settings, "LLM_FALLBACK_OUTPUT_PRICE_PER_MTOK", Decimal(10))
    attempts = [
        Attempt(AttemptOutcome.INVALID_OUTPUT, 1000, 100, model="small"),
        Attempt(AttemptOutcome.OK, 1000, 100, model="big"),
    ]

    class Retried(_ReadsScans):
        model = "small"

        async def extract(self, text, categories):
            return ExtractionResult(invoice(), attempts)

    report = await run_eval(Retried(), (CASE,))

    small = Decimal(1000) * settings.LLM_INPUT_PRICE_PER_MTOK
    small += Decimal(100) * settings.LLM_OUTPUT_PRICE_PER_MTOK
    assert report.cost_usd == small / 1_000_000 + Decimal("0.003")
    assert json.loads(json.dumps(report.to_dict()))["cost_usd"] == str(report.cost_usd)
    assert history_entry(report, "json").fallback == "big"
