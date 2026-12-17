"""Measure checks (Phase 2a, PB3): compare two measure grids. Pure logic, no Spark.

A grid is one row per combination of dimension values, with one value per measure
(connectors/base.py). Both grids are aggregates, so they are small enough to compare in
memory; the runner collects them and stores only the differences.

Rules (PLAN.md §5, EXECUTION_PLAN PB3):
- Keys match across types: a date equals the same day at midnight (Power BI sends
  dates as timestamps), 3 equals 3.0, NULL equals NULL.
- `blank_equals_zero`: SUMMARIZECOLUMNS drops rows where every measure is blank, so a
  row missing on one side counts as zeros, and a blank measure equals 0.
- A key with a blank dimension that only a Power BI model side has is the model's
  "(Blank)" member: fact rows the model couldn't link to that dimension. It is reported
  as "unmatched in model", not as an ordinary missing row.
- A measure matches when |source - target| <= abs_tol + rel_tol * |target|, after a
  float-noise allowance (both sides arrive as doubles).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

MEASURE_MISMATCH = "measure_mismatch"
UNMATCHED_IN_MODEL = "unmatched_in_model"
# A grid larger than this is not a measure grid any more; ask for a coarser grain.
MAX_GRID_ROWS = 2_000_000
# Equal within float noise: grids arrive as doubles from JSON or from a decimal cast.
_NOISE_REL, _NOISE_ABS = 1e-12, 1e-9


@dataclass(frozen=True)
class MeasureSpec:
    alias: str
    abs_tol: float = 0.0
    rel_tol: float = 0.0


@dataclass
class GridResult:
    source_rows: int
    target_rows: int
    common: int
    missing_in_target: int  # keys only in the source
    missing_in_source: int  # keys only in the target
    unmatched_in_model: int
    rows_mismatched: int
    per_measure: dict[str, int]
    records: list[tuple[str, str, str | None, str | None, str | None]] = field(
        default_factory=list
    )  # (mismatch_type, key_json, column_name, source_value, target_value)
    complete: bool = True


def key_value(value: Any) -> Any:
    """A dimension value in a form that compares equal across the two sides."""
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        if value.time() == dt.time(0) and value.tzinfo is None:
            return value.date().isoformat()
        return value.isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float | Decimal):
        f = float(value)
        return int(f) if f.is_integer() else f
    if isinstance(value, str):
        # Power BI sends dates as "2025-01-01T00:00:00" when a column is mixed text.
        if len(value) == 19 and value.endswith("T00:00:00"):
            try:
                return dt.date.fromisoformat(value[:10]).isoformat()
            except ValueError:
                return value
        return value
    return str(value)


def measure_value(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)


def within(source: float, target: float, spec: MeasureSpec) -> bool:
    diff = abs(source - target)
    noise = max(_NOISE_ABS, _NOISE_REL * max(abs(source), abs(target)))
    return diff <= spec.abs_tol + spec.rel_tol * abs(target) + noise


def _text(value: float | None, masked: bool) -> str | None:
    if value is None:
        return None
    text = repr(value) if not value.is_integer() else str(int(value))
    return hashlib.sha256(text.encode()).hexdigest() if masked else text


def _key_json(aliases: Sequence[str], key: tuple) -> str:
    return json.dumps(dict(zip(aliases, key, strict=True)), default=str)


def _row_json(aliases: Sequence[str], key: tuple, values: dict[str, float | None]) -> str:
    return json.dumps({**dict(zip(aliases, key, strict=True)), **values}, default=str)


def _index(
    rows: Sequence[dict[str, Any]], dims: Sequence[str], measures: Sequence[MeasureSpec], side: str
) -> dict[tuple, dict[str, float | None]]:
    out: dict[tuple, dict[str, float | None]] = {}
    for r in rows:
        key = tuple(key_value(r[d]) for d in dims)
        if key in out:
            # Two rows for one key: the grid isn't at the stated grain (e.g. a date and
            # a midnight timestamp of the same day in one column). Never guess.
            raise ValueError(
                f"the {side} grid has two rows for {_key_json(dims, key)}; check the dimensions"
            )
        out[key] = {m.alias: measure_value(r[m.alias]) for m in measures}
    return out


def compare_grids(
    source_rows: Sequence[dict[str, Any]],
    target_rows: Sequence[dict[str, Any]],
    dimensions: Sequence[str],
    measures: Sequence[MeasureSpec],
    *,
    blank_equals_zero: bool = True,
    model_sides: frozenset[str] = frozenset(),
    masked: frozenset[str] = frozenset(),
    cap: int = 10_000,
) -> GridResult:
    """Compare two grids keyed by `dimensions`. `model_sides`: which of "source" and
    "target" are Power BI models (for the "(Blank)" member rule). At most `cap`
    records are kept per kind; the counts are always complete."""
    src = _index(source_rows, dimensions, measures, "source")
    tgt = _index(target_rows, dimensions, measures, "target")
    zero = 0.0 if blank_equals_zero else None
    kept: dict[str, int] = {}
    res = GridResult(len(src), len(tgt), 0, 0, 0, 0, 0, {m.alias: 0 for m in measures})

    def keep(record: tuple) -> None:
        bucket = record[0] if record[0] != MEASURE_MISMATCH else f"{record[0]}:{record[2]}"
        kept[bucket] = kept.get(bucket, 0) + 1
        if kept[bucket] <= cap:
            res.records.append(record)
        else:
            res.complete = False

    def all_zero(values: dict[str, float | None]) -> bool:
        return blank_equals_zero and all((v or 0.0) == 0.0 for v in values.values())

    for key in sorted(set(src) | set(tgt), key=lambda k: json.dumps(k, default=str)):
        s, t = src.get(key), tgt.get(key)
        kj = _key_json(dimensions, key)
        if s is None or t is None:
            side_has = "target" if s is None else "source"
            values = t if s is None else s
            if all_zero(values):
                # A blank row: the other side dropped it (SUMMARIZECOLUMNS). Equal.
                res.common += 1
                continue
            row = _row_json(
                dimensions,
                key,
                {m: _text(v, m.lower() in masked) for m, v in values.items()},
            )
            if None in key and side_has in model_sides:
                res.unmatched_in_model += 1
                keep(
                    (
                        UNMATCHED_IN_MODEL,
                        kj,
                        None,
                        row if side_has == "source" else None,
                        row if side_has == "target" else None,
                    )
                )
            elif side_has == "source":
                res.missing_in_target += 1
                keep(("missing_in_target", kj, None, row, None))
            else:
                res.missing_in_source += 1
                keep(("missing_in_source", kj, None, None, row))
            continue

        res.common += 1
        row_differs = False
        for m in measures:
            sv, tv = s[m.alias], t[m.alias]
            if blank_equals_zero:
                sv, tv = (sv if sv is not None else zero), (tv if tv is not None else zero)
            if sv is None and tv is None:
                continue
            if sv is None or tv is None or not within(sv, tv, m):
                row_differs = True
                res.per_measure[m.alias] += 1
                masked_m = m.alias.lower() in masked
                keep((MEASURE_MISMATCH, kj, m.alias, _text(sv, masked_m), _text(tv, masked_m)))
        res.rows_mismatched += row_differs
    return res


def is_finite_grid(rows: Sequence[dict[str, Any]], measures: Sequence[MeasureSpec]) -> bool:
    """False if a measure is NaN or infinite (a division by zero in a model measure)."""
    for r in rows:
        for m in measures:
            v = r.get(m.alias)
            if v is not None and not math.isfinite(float(v)):
                return False
    return True


# --- The Databricks side ---------------------------------------------------------------


def pinned_version(
    history: Sequence[tuple[int, dt.datetime]], refresh_end: dt.datetime
) -> int | None:
    """The table version the model's last refresh read: the latest commit at or before
    the refresh end time (all times aware, UTC). None: the refresh is older than the
    history the table still has."""
    versions = [v for v, ts in history if ts <= refresh_end]
    return max(versions) if versions else None


# Delta operations that rewrite or tidy files but leave the table's rows as they were.
NO_DATA_CHANGE = frozenset(
    {
        "OPTIMIZE",
        "VACUUM START",
        "VACUUM END",
        "SET TBLPROPERTIES",
        "UNSET TBLPROPERTIES",
        "ANALYZE",
        "COMPUTE STATS",
        "SET COLUMN COMMENT",
        "ADD CONSTRAINT",
        "DROP CONSTRAINT",
        "CLUSTER BY",
        "UPGRADE PROTOCOL",
        "SET OWNER",
    }
)


def same_data_version(history: Sequence[tuple[int, str]], pinned: int) -> tuple[int, list[str]]:
    """The newest version whose rows equal those of `pinned`: later commits that only
    tidy files (OPTIMIZE, VACUUM, ...) keep the data. Predictive optimization runs them
    on its own, and Delta refuses to time-travel past its file retention (7 days by
    default), so reading the newest equal version keeps pinning usable. Returns
    (version, the operations skipped over)."""
    later = sorted((v, op.upper()) for v, op in history if v > pinned)
    best, skipped = pinned, []
    for v, op in later:
        if op not in NO_DATA_CHANGE:
            break
        best = v
        skipped.append(op)
    return best, skipped


def parse_refresh_time(text: str) -> dt.datetime:
    """A refresh-history time ("2026-12-14T09:12:33.45Z") as an aware UTC datetime."""
    t = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=dt.UTC)


def _q(ident: str) -> str:
    return "`" + ident.replace("`", "``") + "`"


def grid_sql(
    full_name: str,
    dimensions: Sequence[tuple[str, str]],
    measures: Sequence[tuple[str, str]],
    version: int | None,
    where: str | None,
) -> str:
    """SELECT <dims>, <aggregates> FROM <table> [VERSION AS OF v] [WHERE] GROUP BY ALL.
    `dimensions`: (alias, expression); `measures`: (alias, aggregate expression). The
    expressions were checked by ReconConfig (check_expression); aliases are quoted."""
    table = ".".join(_q(p) for p in full_name.split("."))
    cols = [f"{expr} AS {_q(alias)}" for alias, expr in dimensions]
    cols += [f"CAST({expr} AS DOUBLE) AS {_q(alias)}" for alias, expr in measures]
    sql = f"SELECT {', '.join(cols)} FROM {table}"
    if version is not None:
        sql += f" VERSION AS OF {int(version)}"
    if where:
        sql += f" WHERE {where}"
    if dimensions:
        sql += " GROUP BY ALL"
    return sql
