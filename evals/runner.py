"""Run the extraction eval and report accuracy, tokens and estimated cost.

    uv run python -m evals.runner            # one run
    uv run python -m evals.runner --runs 5   # repeat, to measure consistency
    uv run python -m evals.runner --model claude-sonnet-5-6 --prices 2,10   # compare a model

It calls the REAL model, so it needs ANTHROPIC_API_KEY and costs a few cents.
Current models have no temperature setting, so two runs can differ: a single
run is an anecdote, several runs are a measurement.
"""

import argparse
import asyncio
import json
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Protocol, get_args

from evals import history
from evals.cases import CASES, EvalCase
from evals.scoring import CaseScore, Summary, score_case, summarize
from invoice_api.config import Effort, OutputMode, settings
from invoice_api.services.extraction import Attempt, ExtractionError, ExtractionResult
from invoice_api.services.llm_usage import estimate_cost_usd

# Cases asked at the same time. A few, so that a run takes seconds and stays far from any
# rate limit.
_CONCURRENCY = 8

RESULTS_FILE = Path(__file__).parent / "results" / "latest.json"


class Extractor(Protocol):
    @property
    def model(self) -> str: ...

    async def extract(self, text: str, categories: tuple[str, ...]) -> ExtractionResult: ...

    async def extract_pdf(
        self, pdf: bytes, categories: tuple[str, ...]
    ) -> ExtractionResult: ...


@dataclass(frozen=True)
class EvalReport:
    model: str
    run_at: str
    scores: list[CaseScore]
    summary: Summary
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal

    def to_dict(self) -> dict:
        # Only ids and scores: never the invoice texts.
        data = asdict(self)
        data["cost_usd"] = str(self.cost_usd)
        return data


async def _score(extractor: Extractor, case: EvalCase) -> CaseScore:
    attempts: list[Attempt]
    try:
        if case.pdf is not None:
            pdf = await asyncio.to_thread(case.pdf.read_bytes)
            result = await extractor.extract_pdf(pdf, case.categories)
        else:
            result = await extractor.extract(case.text, case.categories)
        outcome, attempts = result.invoice, result.attempts
    except ExtractionError as exc:
        outcome, attempts = exc, exc.attempts
    return score_case(
        case,
        outcome,
        attempts=len(attempts),
        input_tokens=sum(a.input_tokens for a in attempts),
        output_tokens=sum(a.output_tokens for a in attempts),
    )


async def run_eval(extractor: Extractor, cases: tuple[EvalCase, ...] = CASES) -> EvalReport:
    slots = asyncio.Semaphore(_CONCURRENCY)

    async def one(case: EvalCase) -> CaseScore:
        async with slots:
            return await _score(extractor, case)

    # The first one alone: it writes the prompt cache that the others read.
    scores = [await one(case) for case in cases[:1]]
    scores += await asyncio.gather(*(one(case) for case in cases[1:]))

    input_tokens = sum(s.input_tokens for s in scores)
    output_tokens = sum(s.output_tokens for s in scores)
    return EvalReport(
        model=extractor.model,
        run_at=datetime.now(UTC).isoformat(timespec="seconds"),
        scores=scores,
        summary=summarize(scores),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=estimate_cost_usd(
            input_tokens,
            output_tokens,
            input_price_per_mtok=settings.LLM_INPUT_PRICE_PER_MTOK,
            output_price_per_mtok=settings.LLM_OUTPUT_PRICE_PER_MTOK,
        ),
    )


def _case_cost(score: CaseScore) -> Decimal:
    return estimate_cost_usd(
        score.input_tokens,
        score.output_tokens,
        input_price_per_mtok=settings.LLM_INPUT_PRICE_PER_MTOK,
        output_price_per_mtok=settings.LLM_OUTPUT_PRICE_PER_MTOK,
    )


def cost_per_invoice(scores: list[CaseScore]) -> dict[str, Decimal]:
    """Mean, 95th percentile and maximum estimated cost of one extraction (refusal cases
    are left out: they always spend every attempt)."""
    costs = sorted(_case_cost(s) for s in scores if not s.expects_refusal)
    if not costs:
        return {}
    p95 = costs[min(len(costs) - 1, -(-95 * len(costs) // 100) - 1)]
    return {
        "mean": sum(costs, Decimal(0)) / len(costs),
        "p95": p95,
        "max": costs[-1],
    }


def _format_cost_stats(scores: list[CaseScore]) -> str:
    stats = cost_per_invoice(scores)
    if not stats:
        return ""
    mean_, p95, top = (f"${stats[k]:.5f}" for k in ("mean", "p95", "max"))
    return f"Cost per invoice: mean {mean_}, p95 {p95}, max {top}"


def format_report(report: EvalReport) -> str:
    s = report.summary
    lines = [
        f"Model: {report.model}   Run: {report.run_at}",
        "",
        f"{'case':<36} {'result':<8} detail",
    ]
    for score in report.scores:
        wrong = [f for f, ok in score.field_results.items() if not ok]
        if score.correct:
            detail = "refused as expected" if score.expects_refusal else ""
        elif score.error:
            detail = f"error: {score.error}"
        else:
            detail = "wrong: " + ", ".join(wrong)
        lines.append(f"{score.case_id:<36} {'OK' if score.correct else 'FAIL':<8} {detail}")
        for name, (expected, got) in score.mismatches.items():
            lines.append(f"    {name}: expected {expected!r}, got {got!r}")

    lines += ["", "Field accuracy (extraction cases):"]
    lines += [f"  {f:<16} {acc:6.1%}" for f, acc in s.field_accuracy.items()]
    lines += [
        f"  {'ALL FIELDS':<16} {s.overall_field_accuracy:6.1%}",
        "",
        f"Invoices fully correct: {s.invoice_accuracy:.1%} of {s.extraction_cases}",
    ]
    if s.refusal_accuracy is not None:
        lines.append(f"Refusals correct:       {s.refusal_accuracy:.1%} of {s.refusal_cases}")
    lines.append(
        f"Tokens: {report.input_tokens} in / {report.output_tokens} out   "
        f"Estimated cost: ${report.cost_usd}"
    )
    if stats := _format_cost_stats(report.scores):
        lines.append(stats)
    return "\n".join(lines)


@dataclass(frozen=True)
class RepeatedReport:
    """The same eval run several times, to see how stable the model is."""

    reports: list[EvalReport]

    @property
    def runs(self) -> int:
        return len(self.reports)

    @property
    def model(self) -> str:
        return self.reports[0].model

    @property
    def input_tokens(self) -> int:
        return sum(r.input_tokens for r in self.reports)

    @property
    def output_tokens(self) -> int:
        return sum(r.output_tokens for r in self.reports)

    @property
    def cost_usd(self) -> Decimal:
        return sum((r.cost_usd for r in self.reports), Decimal(0))

    def invoice_accuracies(self) -> list[float]:
        return [r.summary.invoice_accuracy for r in self.reports]

    def field_accuracies(self) -> list[float]:
        return [r.summary.overall_field_accuracy for r in self.reports]

    def refusal_accuracies(self) -> list[float]:
        return [
            r.summary.refusal_accuracy
            for r in self.reports
            if r.summary.refusal_accuracy is not None
        ]

    def case_pass_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for report in self.reports:
            for score in report.scores:
                counts[score.case_id] = counts.get(score.case_id, 0) + score.correct
        return counts

    def retry_counts(self) -> dict[str, int]:
        """Runs in which an extraction case needed more than one model call.

        A retry that ends well still counts as a pass, so without this the
        headline accuracy would hide first-attempt failures. Refusal cases are
        excluded: they always use every attempt.
        """
        counts: dict[str, int] = {}
        for report in self.reports:
            for score in report.scores:
                if not score.expects_refusal:
                    retried = score.attempts > 1
                    counts[score.case_id] = counts.get(score.case_id, 0) + retried
        return counts

    def wrong_values(self) -> dict[str, Counter[tuple[str, str, str]]]:
        """case id -> Counter of (field, expected, got) over all runs."""
        seen: dict[str, Counter[tuple[str, str, str]]] = {}
        for report in self.reports:
            for score in report.scores:
                for name, (expected, got) in score.mismatches.items():
                    seen.setdefault(score.case_id, Counter())[(name, expected, got)] += 1
        return seen

    def all_scores(self) -> list[CaseScore]:
        return [score for report in self.reports for score in report.scores]

    def to_dict(self) -> dict:
        return {
            "model": self.model,
            "runs": [r.to_dict() for r in self.reports],
            "case_pass_counts": self.case_pass_counts(),
            "cost_usd": str(self.cost_usd),
        }


def mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


async def run_eval_repeated(
    extractor: Extractor, runs: int, cases: tuple[EvalCase, ...] = CASES
) -> RepeatedReport:
    if runs < 1:
        raise ValueError("runs must be at least 1")
    return RepeatedReport([await run_eval(extractor, cases) for _ in range(runs)])


def _range(values: list[float]) -> str:
    return f"mean {mean(values):.1%}  (min {min(values):.1%}, max {max(values):.1%})"


def format_repeated(report: RepeatedReport) -> str:
    wrong = report.wrong_values()
    retries = report.retry_counts()
    lines = [
        f"Model: {report.model}   Runs: {report.runs}",
        "",
        f"{'case':<36} passed",
    ]
    for case_id, passed in report.case_pass_counts().items():
        marker = "" if passed == report.runs else "   <-- not stable"
        if retries.get(case_id):
            marker += f"   (needed a retry in {retries[case_id]}/{report.runs} runs)"
        lines.append(f"{case_id:<36} {passed}/{report.runs}{marker}")
        for (name, expected, got), times in wrong.get(case_id, Counter()).most_common():
            lines.append(f"    {name}: expected {expected!r}, got {got!r}  ({times}x)")

    lines += [
        "",
        f"Invoices fully correct: {_range(report.invoice_accuracies())}",
        f"All fields:             {_range(report.field_accuracies())}",
    ]
    if refusals := report.refusal_accuracies():
        lines.append(f"Refusals correct:       {_range(refusals)}")
    lines.append(
        f"Tokens: {report.input_tokens} in / {report.output_tokens} out   "
        f"Estimated cost: ${report.cost_usd}"
    )
    if stats := _format_cost_stats(report.all_scores()):
        lines.append(stats)
    return "\n".join(lines)


def history_entry(report: EvalReport | RepeatedReport, mode: str) -> history.Entry:
    reports = report.reports if isinstance(report, RepeatedReport) else [report]
    passes: dict[str, int] = {}
    for one in reports:
        for score in one.scores:
            passes[score.case_id] = passes.get(score.case_id, 0) + score.correct
    return history.Entry(
        run_at=reports[0].run_at,
        model=report.model,
        mode=mode,
        effort=settings.LLM_EFFORT,
        runs=len(reports),
        invoice_accuracy=round(mean([r.summary.invoice_accuracy for r in reports]), 4),
        field_accuracy=round(mean([r.summary.overall_field_accuracy for r in reports]), 4),
        cost_usd=str(sum((r.cost_usd for r in reports), Decimal(0))),
        cases={case_id: round(count / len(reports), 4) for case_id, count in passes.items()},
    )


def save_report(report: EvalReport | RepeatedReport, path: Path = RESULTS_FILE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Evaluate invoice extraction.")
    parser.add_argument(
        "--runs", type=int, default=1, help="repeat the eval to measure consistency"
    )
    parser.add_argument(
        "--mode",
        choices=get_args(OutputMode),
        default=None,
        help="how the model answers (default: LLM_OUTPUT_MODE); a non-default run is saved "
        "beside latest.json, never over it, so the two can be compared",
    )
    parser.add_argument("--model", default=None, help="another model (default: LLM_MODEL)")
    parser.add_argument(
        "--prices",
        type=_prices,
        default=None,
        help="its price per million tokens, input and output in USD, such as 2,10",
    )
    parser.add_argument(
        "--effort", choices=get_args(Effort), default=None, help="default: LLM_EFFORT"
    )
    parser.add_argument(
        "--only",
        default=None,
        help="comma-separated case ids: run just those (cheaper; the result is not saved "
        "as latest.json or in the history, because it is not the whole eval)",
    )
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    if args.model and not args.prices:
        parser.error("--model needs --prices: the cost is worked out from them")
    cases = CASES
    if args.only:
        wanted = [name.strip() for name in args.only.split(",") if name.strip()]
        unknown = sorted(set(wanted) - {c.id for c in CASES})
        if unknown:
            parser.error(f"unknown case ids: {', '.join(unknown)}")
        cases = tuple(c for c in CASES if c.id in wanted)
    # What differs from the default setup names the file: nothing overwrites latest.json.
    mode = None if args.mode == "json" else args.mode
    variant = [part for part in (args.model, args.effort, mode) if part]
    if args.mode:
        settings.LLM_OUTPUT_MODE = args.mode
    if args.effort:
        settings.LLM_EFFORT = args.effort
    if args.model:
        settings.LLM_MODEL = args.model
        settings.LLM_INPUT_PRICE_PER_MTOK, settings.LLM_OUTPUT_PRICE_PER_MTOK = args.prices
    results = RESULTS_FILE.with_name("-".join(["latest", *variant]) + ".json")
    asyncio.run(_run(args.runs, results, cases))


def _prices(value: str) -> tuple[Decimal, Decimal]:
    try:
        input_price, output_price = (Decimal(part) for part in value.split(","))
    except (ValueError, InvalidOperation) as exc:
        raise argparse.ArgumentTypeError("two numbers separated by a comma") from exc
    return input_price, output_price


async def _run(
    runs: int, results: Path = RESULTS_FILE, cases: tuple[EvalCase, ...] = CASES
) -> None:
    partial = cases is not CASES
    from invoice_api.services.extraction import (
        ExtractionNotConfigured,
        close_client,
        get_extractor,
    )

    try:
        extractor = await get_extractor()
    except ExtractionNotConfigured:
        raise SystemExit("Set ANTHROPIC_API_KEY in .env to run the eval.") from None

    try:
        report: EvalReport | RepeatedReport
        if runs == 1:
            report = await run_eval(extractor, cases)
            print(format_report(report))
        else:
            report = await run_eval_repeated(extractor, runs, cases)
            print(format_repeated(report))
        if partial:
            print("\nPartial run: nothing saved.")
        else:
            print(f"\nSaved to {save_report(report, results)}")
            history.append(history_entry(report, settings.LLM_OUTPUT_MODE))
    finally:
        await close_client()


if __name__ == "__main__":
    main()
