"""Check results and pass/fail evaluation, independent of engine and of Spark."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from recon_engine.plan import ColumnPlan


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool | None  # None = informational / skipped
    observed: float | None = None
    limit: float | None = None
    unit: str = ""
    details: dict[str, Any] = field(default_factory=dict)


def pct(part: float, whole: float) -> float:
    return 0.0 if not whole else round(100.0 * part / whole, 6)


def row_count_check(source_rows: int, target_rows: int, max_diff_pct: float) -> CheckResult:
    diff = abs(source_rows - target_rows)
    p = pct(diff, max(source_rows, 1))
    return CheckResult(
        "row_count",
        p <= max_diff_pct,
        observed=p,
        limit=max_diff_pct,
        unit="pct",
        details={"source_rows": source_rows, "target_rows": target_rows, "difference": diff},
    )


def schema_check(plan: ColumnPlan) -> CheckResult:
    problems = len(plan.only_in_source) + len(plan.only_in_target) + len(plan.type_mismatches)
    return CheckResult(
        "schema",
        problems == 0,
        observed=problems,
        limit=0,
        unit="differences",
        details={
            "only_in_source": plan.only_in_source,
            "only_in_target": plan.only_in_target,
            "type_mismatches": [
                {"column": c, "source": s, "target": t} for c, s, t in plan.type_mismatches
            ],
            "excluded": plan.excluded,
            "compared_columns": plan.all_columns,
        },
    )


def duplicate_check(side: str, duplicate_keys: int, surplus_rows: int) -> CheckResult:
    """Gate: key-based comparison only runs when both sides have unique keys."""
    return CheckResult(
        f"duplicate_keys_{side}",
        duplicate_keys == 0,
        observed=duplicate_keys,
        limit=0,
        unit="keys",
        details={"surplus_rows": surplus_rows},
    )


def missing_check(side: str, missing: int, base_rows: int, max_pct: float) -> CheckResult:
    """`side` is where rows are missing: 'target' (source-only rows) or 'source'."""
    p = pct(missing, base_rows)
    return CheckResult(
        f"missing_in_{side}",
        p <= max_pct,
        observed=missing,
        limit=max_pct,
        unit="rows",
        details={"pct": p, "base_rows": base_rows},
    )


def mismatch_checks(
    rows_mismatched: int,
    common_rows: int,
    per_column: dict[str, int],
    max_pct: float,
    sampled: bool,
) -> list[CheckResult]:
    p = pct(rows_mismatched, common_rows)
    out = [
        CheckResult(
            "rows_mismatched",
            p <= max_pct,
            observed=rows_mismatched,
            limit=max_pct,
            unit="rows",
            details={"pct": p, "common_rows": common_rows},
        )
    ]
    for col, n in sorted(per_column.items()):
        cp = pct(n, common_rows)
        out.append(
            CheckResult(
                f"column:{col}",
                cp <= max_pct,
                observed=n,
                limit=max_pct,
                unit="rows",
                details={"pct": cp, "counted_from_sample": sampled},
            )
        )
    return out


def skipped(name: str, reason: str) -> CheckResult:
    return CheckResult(name, None, details={"skipped": reason})


def overall_status(checks: list[CheckResult]) -> str:
    return "FAILED" if any(c.passed is False for c in checks) else "PASSED"
