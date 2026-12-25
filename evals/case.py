"""What an eval case is."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

CATEGORIES = (
    "Utilities",
    "Software and licenses",
    "Office supplies",
    "Marketing",
    "Professional services",
    "Travel and meals",
)


@dataclass(frozen=True)
class EvalCase:
    id: str
    description: str
    text: str
    expected: dict[str, Any] | None
    categories: tuple[str, ...] = CATEGORIES
    # A scan: the model is given this file and `text` only says what is drawn in it.
    pdf: Path | None = None
