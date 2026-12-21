"""SQL Server date-times finer than a microsecond (PLAN.md §2, "Passed with limits").

`datetime2(7)`, `datetimeoffset(7)` and `time(7)` hold 100 ns steps. Lakehouse Federation
cuts them to microseconds (spike S2), so a difference in the 7th digit can't be seen. The
checks that use such a column say so. The foreign catalog shows every date-time as a plain
timestamp, so the declared precision is read from SQL Server through the connection.
"""

from __future__ import annotations

import re
from dataclasses import replace

from recon_engine.checks import CheckResult
from recon_engine.models import ReconConfig
from recon_engine.plan import ColumnPlan

SUB_MICROSECOND = "differences below a microsecond not compared"
MICROSECOND_DIGITS = 6


def _spark_literal(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _tsql_literal(value: str) -> str:
    return "N'" + value.replace("'", "''") + "'"


def precision_query(connection: str, database: str, schema: str, table: str) -> str:
    """Spark SQL listing the source's date-time columns and their fractional digits."""
    tsql = (
        "SELECT COLUMN_NAME AS column_name, DATETIME_PRECISION AS digits"
        " FROM INFORMATION_SCHEMA.COLUMNS"
        f" WHERE TABLE_SCHEMA = {_tsql_literal(schema)} AND TABLE_NAME = {_tsql_literal(table)}"
    )
    return (
        f"SELECT column_name, digits FROM remote_query({_spark_literal(connection)},"
        f" database => {_spark_literal(database)}, query => {_spark_literal(tsql)})"
    )


def cut_source_columns(rows: list[tuple[str, int | None]]) -> set[str]:
    """Source columns (lowercase) that lose digits on the way to Databricks."""
    return {name.lower() for name, digits in rows if digits and digits > MICROSECOND_DIGITS}


def timestamp_columns(source_types: dict[str, str]) -> set[str]:
    """The cautious answer when the declared precision can't be read."""
    return {c.lower() for c, t in source_types.items() if t.lower().startswith("timestamp")}


def affected_columns(
    config: ReconConfig, plan: ColumnPlan, cut: set[str], compared_types: dict[str, str]
) -> set[str]:
    """Compared columns (target names, lowercase) whose source value was cut.
    `compared_types`: the types after transformations; a value reduced to a date has no
    fraction left to lose."""
    transforms = {m.target.lower(): m.source_transform for m in config.column_mapping}
    out = set()
    for col in plan.all_columns:
        transform = transforms.get(col.lower())
        if transform:
            uses = any(re.search(rf"(?<!\w){re.escape(c)}(?!\w)", transform.lower()) for c in cut)
        else:
            uses = plan.source_names[col].lower() in cut
        if uses and compared_types.get(col, "").lower() != "date":
            out.add(col.lower())
    return out


_AGGREGATE = re.compile(r"aggregate:(\w+)\((.*?)\)(?: by (.*))?$")


def _uses(name: str, plan: ColumnPlan, affected: set[str]) -> list[str]:
    """The affected columns a check depends on."""
    if name.startswith("missing_in_"):
        cols = plan.key_columns
    elif name == "rows_mismatched":
        cols = plan.all_columns
    elif name.startswith("column:"):
        cols = [name.removeprefix("column:")]
    elif m := _AGGREGATE.match(name):
        fn, col, group_by = m.groups()
        cols = (group_by or "").split(",") + ([] if fn == "count" else [col])
    else:
        cols = []
    return [c for c in cols if c.lower() in affected]


def limit_checks(
    checks: list[CheckResult], plan: ColumnPlan, affected: set[str]
) -> list[CheckResult]:
    """Add the limit to the checks that use an affected column (read by `verdicts`)."""
    out = []
    for c in checks:
        used = _uses(c.name, plan, affected)
        if used and c.passed is not None:
            text = SUB_MICROSECOND
            if not c.name.startswith("column:"):
                text += f" ({', '.join(used)})"
            c = replace(c, details={**c.details, "limits": [text]})
        out.append(c)
    return out
