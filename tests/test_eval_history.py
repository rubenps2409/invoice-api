"""The eval history: appended after each run, compared to catch a regression."""

from typing import Any

import pytest

from evals import history
from evals.history import Entry, compare, format_comparison


def entry(**overrides) -> Entry:
    base: dict[str, Any] = {
        "run_at": "2026-12-25T00:00:00+00:00",
        "model": "m",
        "mode": "json",
        "runs": 3,
        "invoice_accuracy": 0.9,
        "field_accuracy": 0.98,
        "cost_usd": "0.05",
        "cases": {"a": 1.0, "b": 1.0, "c": 0.0},
    }
    return Entry(**{**base, **overrides})


def test_entries_survive_a_round_trip_through_the_file(tmp_path):
    path = tmp_path / "results" / "history.jsonl"
    history.append(entry(), path)
    history.append(entry(model="other"), path)

    loaded = history.load(path)

    assert [e.model for e in loaded] == ["m", "other"]
    assert loaded[0] == entry()
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2


def test_a_missing_file_is_an_empty_history(tmp_path):
    assert history.load(tmp_path / "nope.jsonl") == []


def test_regressions_fixes_and_new_cases():
    old = entry()
    new = entry(
        invoice_accuracy=0.85,
        cases={"a": 0.0, "b": 1.0, "c": 1.0, "d": 1.0},
    )

    result = compare(old, new)

    assert result.regressions == ["a"]
    assert result.fixes == ["c"]
    assert result.new_cases == ["d"]
    assert result.has_regressions


def test_an_unchanged_run_has_no_regressions():
    assert not compare(entry(), entry()).has_regressions


def test_a_big_drop_in_accuracy_is_a_regression_even_if_no_case_flipped():
    assert compare(entry(), entry(invoice_accuracy=0.8)).has_regressions


def test_a_case_that_was_flaky_and_still_is_not_a_regression():
    old = entry(cases={"a": 0.5})
    new = entry(cases={"a": 0.5})

    assert compare(old, new).regressions == []


def test_the_comparison_is_readable():
    text = format_comparison(entry(), entry(cases={"a": 0.0, "b": 1.0, "c": 0.0}))

    assert "Regressions: a" in text
    assert "90.0% -> 90.0%" in text


def test_the_command_needs_two_runs(tmp_path):
    path = tmp_path / "h.jsonl"
    history.append(entry(), path)

    with pytest.raises(SystemExit, match="at least two"):
        history.main(["--file", str(path)])


def test_the_command_prints_the_comparison(tmp_path, capsys):
    path = tmp_path / "h.jsonl"
    history.append(entry(), path)
    history.append(entry(), path)

    history.main(["--file", str(path)])

    assert "No regressions." in capsys.readouterr().out


async def test_the_runner_builds_an_entry_from_a_report():
    from evals.cases import CASES
    from evals.runner import history_entry, run_eval_repeated
    from invoice_api.schemas.extraction import ExtractedInvoice
    from invoice_api.services.extraction import ExtractionInvalidOutput, ExtractionResult

    class Perfect:
        model = "fake"

        async def extract_pdf(self, pdf, categories):
            raise NotImplementedError

        async def extract(self, text, categories):
            case = next(c for c in CASES if c.text == text)
            if case.expected is None:
                raise ExtractionInvalidOutput("no invoice", [])
            return ExtractionResult(ExtractedInvoice.model_validate(case.expected), [])

    report = await run_eval_repeated(Perfect(), 2, CASES[:3])

    made = history_entry(report, "json")

    assert made.model == "fake" and made.runs == 2 and made.mode == "json"
    assert made.invoice_accuracy == 1.0
    assert set(made.cases) == {c.id for c in CASES[:3]}
    assert all(rate == 1.0 for rate in made.cases.values())
