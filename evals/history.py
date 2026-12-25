"""A line per eval run, kept in the repository, to see whether quality moves over time.

    uv run python -m evals.history          # compare the last run with the one before

The file holds figures only (case ids, rates, tokens, cost), never invoice texts. It is
appended to by `evals.runner` after every run.
"""

import argparse
import json
from dataclasses import dataclass, field
from pathlib import Path

HISTORY_FILE = Path(__file__).parent / "results" / "history.jsonl"
# A case that passed this share of runs or more counts as passing.
_PASSING = 0.5


@dataclass(frozen=True)
class Entry:
    run_at: str
    model: str
    mode: str
    runs: int
    invoice_accuracy: float
    field_accuracy: float
    cost_usd: str
    effort: str | None = None  # None: the default of the model
    fallback: str | None = None  # the model of the retries, if it is another one
    cases: dict[str, float] = field(default_factory=dict)  # case id -> share of runs passed

    def to_json(self) -> str:
        return json.dumps(self.__dict__, sort_keys=True)

    @classmethod
    def from_json(cls, line: str) -> "Entry":
        return cls(**json.loads(line))


def append(entry: Entry, path: Path = HISTORY_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(entry.to_json() + "\n")


def load(path: Path = HISTORY_FILE) -> list[Entry]:
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [Entry.from_json(line) for line in lines if line.strip()]


@dataclass(frozen=True)
class Comparison:
    regressions: list[str]  # passing before, failing now
    fixes: list[str]  # failing before, passing now
    new_cases: list[str]
    invoice_accuracy_change: float

    @property
    def has_regressions(self) -> bool:
        return bool(self.regressions) or self.invoice_accuracy_change < -0.05


def compare(old: Entry, new: Entry) -> Comparison:
    regressions, fixes = [], []
    for case_id, rate in new.cases.items():
        before = old.cases.get(case_id)
        if before is None:
            continue
        if before >= _PASSING > rate:
            regressions.append(case_id)
        elif rate >= _PASSING > before:
            fixes.append(case_id)
    return Comparison(
        regressions=sorted(regressions),
        fixes=sorted(fixes),
        new_cases=sorted(set(new.cases) - set(old.cases)),
        invoice_accuracy_change=new.invoice_accuracy - old.invoice_accuracy,
    )


def _setup(entry: Entry) -> str:
    effort = f", effort {entry.effort}" if entry.effort else ""
    return f"{entry.model}, {entry.mode}{effort}"


def format_comparison(old: Entry, new: Entry) -> str:
    result = compare(old, new)
    lines = [
        f"{old.run_at} ({_setup(old)}) -> {new.run_at} ({_setup(new)})",
        f"Invoices fully correct: {old.invoice_accuracy:.1%} -> {new.invoice_accuracy:.1%} "
        f"({result.invoice_accuracy_change:+.1%})",
        f"Estimated cost of the run: ${old.cost_usd} -> ${new.cost_usd}",
    ]
    for title, ids in (
        ("Regressions", result.regressions),
        ("Fixed", result.fixes),
        ("New cases", result.new_cases),
    ):
        if ids:
            lines.append(f"{title}: {', '.join(ids)}")
    if not result.has_regressions:
        lines.append("No regressions.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Compare the last two eval runs.")
    parser.add_argument("--file", type=Path, default=HISTORY_FILE)
    args = parser.parse_args(argv)
    entries = load(args.file)
    if len(entries) < 2:
        raise SystemExit("The history needs at least two runs to compare.")
    print(format_comparison(entries[-2], entries[-1]))


if __name__ == "__main__":
    main()
