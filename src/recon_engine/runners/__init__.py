"""Engine adapters. Each returns an EngineResult in the normalized layout."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class EngineError(RuntimeError):
    pass


@dataclass
class EngineResult:
    engine: str
    engine_ref: str | None
    missing_in_target: int
    missing_in_source: int
    rows_mismatched: int
    per_column: dict[str, int]
    # DataFrames in results.MISMATCH_COLUMNS layout (or None)
    value_detail: Any = None
    missing_detail: list[Any] = field(default_factory=list)
    detail_complete: bool = False
    per_column_from_sample: bool = False
    warnings: list[str] = field(default_factory=list)
