"""Investigating a run's stored differences (M6): groups, hotspots, filters, CSV export.

Pure logic, no I/O. The full count of each kind of difference comes from the run's check
results (always complete, except per-column counts on a sampled Lakebridge run). The
stored rows in `recon_mismatch` may be a sample: this module says which, group by group.

Values in `recon_mismatch` are masked when written (the config's masked columns are
SHA-256 hashed), so exports never hold a raw masked value.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation

MISMATCH_TYPES = (
    "value_mismatch",
    "missing_in_target",
    "missing_in_source",
    "duplicate_key_source",
    "duplicate_key_target",
    "measure_mismatch",  # measure checks (PB3): one row per differing cell
    "unmatched_in_model",
)
MEASURE_ENGINE = "measure_grid"
PAGE_MAX = 200
EXPORT_PAGE = 10_000
EXPORT_MAX = 100_000
KEY_MAX = 500
EXPORT_COLUMNS = [
    "run_id",
    "mismatch_type",
    "column_name",
    "key",
    "source_value",
    "target_value",
    "sampled",
]


MEASURE_EXPORT_COLUMNS = [*EXPORT_COLUMNS[:6], "difference", "difference_pct", "sampled"]
HOTSPOT_TOP = 10


class FilterError(ValueError):
    pass


def check_for_group(mismatch_type: str, column: str | None) -> str | None:
    """The check whose `observed` is the full count of a group of stored differences."""
    if mismatch_type == "value_mismatch":
        return f"column:{column}" if column else None
    if mismatch_type.startswith("missing_in_"):
        return mismatch_type
    if mismatch_type.startswith("duplicate_key_"):
        return "duplicate_keys_" + mismatch_type.removeprefix("duplicate_key_")
    if mismatch_type == "measure_mismatch":
        return f"measure:{column}" if column else None
    if mismatch_type == "unmatched_in_model":
        return "unmatched_in_model"
    return None


def groups(stored: list[dict], checks: list[dict]) -> list[dict]:
    """One row per (type, column): rows stored, full count, and whether storage is complete.

    `stored`: rows of (mismatch_type, column_name, rows). `checks`: check results with
    `details` already parsed. A per-column count taken from a sample is a lower bound.
    """
    by_name = {c["check_name"]: c for c in checks}
    out = []
    for g in stored:
        check = by_name.get(check_for_group(g["mismatch_type"], g["column_name"]) or "")
        details = (check or {}).get("details") or {}
        if not isinstance(details, dict):
            details = {}
        total = check.get("observed") if check else None
        total = int(total) if total is not None else None
        stored_rows = int(g["rows"])
        lower_bound = bool(details.get("counted_from_sample"))
        out.append(
            {
                "mismatch_type": g["mismatch_type"],
                "column_name": g["column_name"],
                "stored": stored_rows,
                "total": total,
                "total_is_lower_bound": lower_bound,
                "pct": details.get("pct"),
                # Unknown total: say "sample" only if the run says detail is incomplete.
                "complete": None if total is None else (stored_rows >= total and not lower_bound),
            }
        )
    out.sort(
        key=lambda g: (-(g["total"] or g["stored"]), g["mismatch_type"], g["column_name"] or "")
    )
    return out


def hotspots(group_rows: list[dict]) -> list[dict]:
    """Columns with value differences, most first (full counts where known)."""
    cols = [g for g in group_rows if g["mismatch_type"] == "value_mismatch" and g["column_name"]]
    return sorted(cols, key=lambda g: (-(g["total"] or g["stored"]), g["column_name"]))


def overall_complete(detail_complete: bool | None, group_rows: list[dict]) -> bool | None:
    """The run's own flag; for runs that stopped before the engine (no flag), the groups'."""
    if detail_complete is not None:
        return detail_complete
    flags = [g["complete"] for g in group_rows]
    if flags and None not in flags:
        return all(flags)
    return None


def detail_note(engine: str | None, detail_complete: bool | None, cap: int | None) -> str:
    """How much of the row-level detail this run stored, in the engine's terms."""
    if detail_complete:
        if engine == MEASURE_ENGINE:
            return "Complete: every differing cell of the grid is stored."
        return "Complete: every difference found is stored."
    if detail_complete is None:
        return "Unknown: this run did not record whether its detail is complete."
    cap_text = f"{cap:,}" if cap is not None else "the configured cap of"
    if engine == MEASURE_ENGINE:
        return (
            f"Sample: up to {cap_text} differing cells are stored. The counts in the checks"
            " are complete."
        )
    if engine == "lakebridge":
        return (
            f"Sample: Lakebridge stores up to {cap_text} rows per kind of difference, so"
            " some groups below are partial. Per-column counts on this run are counted"
            " from that sample, so they are lower bounds. The row counts in the checks"
            " are complete."
        )
    return (
        f"Sample: up to {cap_text} rows are stored per column and per missing side."
        " The counts in the checks are complete."
    )


def where_clause(
    mismatch_type: str | None, column: str | None, key: str | None
) -> tuple[str, dict]:
    """SQL filter on recon_mismatch (run_id always), with named parameters."""
    parts = ["run_id = :run_id"]
    params: dict = {}
    if mismatch_type:
        if mismatch_type not in MISMATCH_TYPES:
            raise FilterError(f"unknown difference type {mismatch_type!r}")
        parts.append("mismatch_type = :mismatch_type")
        params["mismatch_type"] = mismatch_type
    if column:
        parts.append("column_name = :column_name")
        params["column_name"] = column
    if key is not None and key.strip():
        key = key.strip()
        if len(key) > KEY_MAX:
            raise FilterError(f"key search is limited to {KEY_MAX} characters")
        # Exact match on any part of the key (composite keys: any one column).
        parts.append("exists(map_values(from_json(key_json, 'map<string,string>')), v -> v = :key)")
        params["key"] = key
    return " AND ".join(parts), params


def page_sql(table: str, where: str, limit: int, offset: int) -> str:
    if not (1 <= limit <= max(PAGE_MAX, EXPORT_PAGE)) or offset < 0:
        raise FilterError("bad page")
    return (
        "SELECT mismatch_type, column_name, key_json, source_value, target_value, is_sampled,"
        " count(*) OVER () AS total"
        f" FROM {table} WHERE {where}"
        " ORDER BY mismatch_type, column_name NULLS FIRST, key_json"
        f" LIMIT {int(limit)} OFFSET {int(offset)}"
    )


def _number(value) -> Decimal | None:
    if value is None:
        return None
    try:
        x = Decimal(str(value))
    except InvalidOperation:
        return None  # a hidden or hashed value, or a missing row's JSON
    return x if x.is_finite() else None


def difference(row: dict) -> tuple[float | None, float | None]:
    """(target − source, as a % of |source|) for a differing measure cell; computed here,
    not stored (PB3), in decimal so stored values subtract exactly. None when either value
    isn't a number the user can see."""
    if row.get("mismatch_type") != "measure_mismatch":
        return None, None
    s, t = _number(row.get("source_value")), _number(row.get("target_value"))
    if s is None or t is None:
        return None, None
    d = t - s
    return float(d), (None if s == 0 else float(100 * d / abs(s)))


def with_difference(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        d, pct = difference(r)
        out.append({**r, "difference": d, "difference_pct": pct})
    return out


def hotspots_sql(table: str, where: str) -> str:
    """Per dimension, the values with the most differing cells (measure checks), with the
    summed absolute difference where the user can see values."""
    cells = (
        "SELECT dimension, value, count(*) AS cells,"
        " sum(abs(try_cast(target_value AS DOUBLE) - try_cast(source_value AS DOUBLE)))"
        " AS abs_difference"
        f" FROM {table}"
        " LATERAL VIEW explode(from_json(key_json, 'map<string,string>')) k AS dimension, value"
        f" WHERE {where}"
        " GROUP BY dimension, value"
    )
    ranked = (
        "SELECT *, row_number() OVER (PARTITION BY dimension"
        " ORDER BY cells DESC, abs_difference DESC NULLS LAST, value) AS rn"
        f" FROM ({cells})"
    )
    return (
        f"SELECT dimension, value, cells, abs_difference FROM ({ranked})"
        f" WHERE rn <= {HOTSPOT_TOP} ORDER BY dimension, rn"
    )


def hotspot_groups(rows: list[dict]) -> list[dict]:
    """[{dimension, values: [{value, cells, abs_difference}]}] in the order received."""
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(r["dimension"], []).append(
            {"value": r["value"], "cells": int(r["cells"]), "abs_difference": r["abs_difference"]}
        )
    return [{"dimension": d, "values": v} for d, v in out.items()]


_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")


def csv_cell(value) -> str:
    """A cell that spreadsheet programs will not run as a formula."""
    if value is None:
        return ""
    text = str(value)
    if text.startswith(_FORMULA_START) and not _NUMBER.fullmatch(text):
        return "'" + text
    return text


def csv_chunks(run_id: str, pages: Iterable[list[dict]], measure: bool = False) -> Iterable[str]:
    """CSV text: a header, then one line per stored difference. A measure check's rows
    also carry the difference (target − source) and its percentage."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(MEASURE_EXPORT_COLUMNS if measure else EXPORT_COLUMNS)
    yield buf.getvalue()
    for rows in pages:
        buf.seek(0)
        buf.truncate()
        for r in rows:
            line = [
                csv_cell(run_id),
                csv_cell(r["mismatch_type"]),
                csv_cell(r["column_name"]),
                csv_cell(r["key_json"]),
                csv_cell(r["source_value"]),
                csv_cell(r["target_value"]),
            ]
            if measure:
                d, pct = difference(r)
                line += [csv_cell(d), csv_cell(None if pct is None else round(pct, 6))]
            w.writerow([*line, "true" if r["is_sampled"] else "false"])
        yield buf.getvalue()


def evidence_rows(evidence: dict) -> list[tuple[str, str, str]]:
    """The run's evidence flattened to (side, item, value) for a CSV."""
    out: list[tuple[str, str, str]] = []

    def walk(side: str, prefix: str, v) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                walk(side, f"{prefix}.{k}" if prefix else k, x)
        elif isinstance(v, list) and v and all(isinstance(x, str) for x in v):
            for i, x in enumerate(v, 1):
                out.append((side, f"{prefix}[{i}]", x))
        else:
            out.append((side, prefix, "" if v is None else str(v)))

    for key, value in evidence.items():
        if isinstance(value, dict):
            walk(key, "", value)
        else:
            out.append(("run", key, "" if value is None else str(value)))
    return out


def evidence_csv(run_id: str, evidence: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["run_id", "side", "item", "value"])
    for side, item, value in evidence_rows(evidence):
        w.writerow([csv_cell(run_id), csv_cell(side), csv_cell(item), csv_cell(value)])
    return buf.getvalue()
