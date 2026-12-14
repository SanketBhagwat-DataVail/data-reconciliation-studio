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

MISMATCH_TYPES = (
    "value_mismatch",
    "missing_in_target",
    "missing_in_source",
    "duplicate_key_source",
    "duplicate_key_target",
)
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
        return "Complete: every difference found is stored."
    if detail_complete is None:
        return "Unknown: this run did not record whether its detail is complete."
    cap_text = f"{cap:,}" if cap is not None else "the configured cap of"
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


def csv_chunks(run_id: str, pages: Iterable[list[dict]]) -> Iterable[str]:
    """CSV text: a header, then one line per stored difference."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(EXPORT_COLUMNS)
    yield buf.getvalue()
    for rows in pages:
        buf.seek(0)
        buf.truncate()
        for r in rows:
            w.writerow(
                [
                    csv_cell(run_id),
                    csv_cell(r["mismatch_type"]),
                    csv_cell(r["column_name"]),
                    csv_cell(r["key_json"]),
                    csv_cell(r["source_value"]),
                    csv_cell(r["target_value"]),
                    "true" if r["is_sampled"] else "false",
                ]
            )
        yield buf.getvalue()
