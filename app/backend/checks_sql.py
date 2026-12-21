"""Wizard checks that run on the SQL warehouse as the signed-in user: catalog browsing,
table columns, expression validation (EXPLAIN) and key profiling.

Identifiers are validated before they are put into SQL; values go in as parameters.
User expressions have already passed ReconConfig's read-only gate.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from recon_engine.models import ReconConfig

from .access import is_no_access, quote_table
from .warehouse import SqlError, Warehouse
from .wizard import Issue

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PLAN_ERROR = "Error occurred during query planning"
PROFILE_MAX_COLUMNS = 8
PROFILE_EXACT_COLUMNS = 3


class TableUnreadable(Exception):
    pass


def ident(name: str) -> str:
    if not _IDENT.match(name or ""):
        raise ValueError(f"invalid identifier: {name!r}")
    return f"`{name}`"


def col(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


# ---------- browsing ----------


def list_schemas(wh: Warehouse, catalog: str) -> list[str]:
    rows = wh.query(f"SHOW SCHEMAS IN {ident(catalog)}")
    names = [r["databaseName"] for r in rows]
    return sorted(n for n in names if _IDENT.match(n) and n != "information_schema")


def list_tables(wh: Warehouse, catalog: str, schema: str) -> list[str]:
    rows = wh.query(f"SHOW TABLES IN {ident(catalog)}.{ident(schema)}")
    return sorted(
        r["tableName"] for r in rows if not r.get("isTemporary") and _IDENT.match(r["tableName"])
    )


def describe(wh: Warehouse, full_name: str) -> dict[str, str]:
    """Column name -> Spark type string, in table order (same strings the runner sees)."""
    try:
        rows = wh.query(f"DESCRIBE TABLE {quote_table(full_name)}")
    except SqlError as e:
        if is_no_access(e.message):
            raise TableUnreadable(full_name) from e
        raise
    out: dict[str, str] = {}
    for r in rows:
        name = r["col_name"]
        if not name or name.startswith("#"):
            break  # partition / metadata sections follow
        out[name] = r["data_type"]
    return out


# ---------- expressions ----------


def _explain(wh: Warehouse, sql: str) -> str | None:
    """Return an error message, or None if the statement plans cleanly."""
    try:
        rows = wh.query("EXPLAIN " + sql)
    except SqlError as e:
        return e.message.strip()
    text = "\n".join(str(v) for r in rows for v in r.values() if v)
    if text.startswith(_PLAN_ERROR):
        return text.removeprefix(_PLAN_ERROR).strip(" :\n")
    return None


def _short(msg: str) -> str:
    msg = msg.split("SQLSTATE")[0].strip()
    return msg[:300]


def expression_issues(wh: Warehouse, config: ReconConfig) -> list[Issue]:
    """Plan every filter and transform against its table, as the user."""
    src, tgt = quote_table(config.source.full_name), quote_table(config.target.full_name)
    jobs: list[tuple[str, str]] = []  # (field, sql)
    if config.source_filter:
        jobs.append(("source_filter", f"SELECT 1 FROM {src} WHERE ({config.source_filter})"))
    if config.target_filter:
        jobs.append(("target_filter", f"SELECT 1 FROM {tgt} WHERE ({config.target_filter})"))
    for m in config.column_mapping:
        if m.source_transform:
            jobs.append(
                (
                    f"column_mapping.{m.target}.source_transform",
                    f"SELECT ({m.source_transform}) AS v FROM {src}",
                )
            )
        if m.target_transform:
            jobs.append(
                (
                    f"column_mapping.{m.target}.target_transform",
                    f"SELECT ({m.target_transform}) AS v FROM {tgt}",
                )
            )
    if not jobs:
        return []
    with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as pool:
        results = list(pool.map(lambda j: _explain(wh, j[1]), jobs))
    return [
        Issue("error", f"Invalid expression: {_short(err)}", field)
        for (field, _), err in zip(jobs, results, strict=True)
        if err
    ]


# ---------- keys ----------


def profile_keys(
    wh: Warehouse, full_name: str, columns: list[str], where: str | None = None
) -> dict:
    """Uniqueness of candidate key columns, in one scan.

    The most likely candidates are counted exactly, so a truly unique key reads as
    unique; the rest are estimated (about 1% error).
    """
    columns = columns[:PROFILE_MAX_COLUMNS]
    if not columns:
        return {"rows": 0, "columns": []}
    parts = ["count(*) AS n"]
    for i, c in enumerate(columns):
        if i < PROFILE_EXACT_COLUMNS:
            parts.append(f"count(DISTINCT {col(c)}) AS d{i}")
        else:
            parts.append(f"approx_count_distinct({col(c)}, 0.01) AS d{i}")
        parts.append(f"count_if({col(c)} IS NULL) AS z{i}")
    sql = f"SELECT {', '.join(parts)} FROM {quote_table(full_name)}"
    if where:
        sql += f" WHERE ({where})"
    r = wh.query(sql)[0]
    n = r["n"] or 0
    out = []
    for i, c in enumerate(columns):
        exact = i < PROFILE_EXACT_COLUMNS
        d, z = r[f"d{i}"], r[f"z{i}"]
        out.append(
            {
                "column": c,
                "distinct": d,
                "nulls": z,
                "exact": exact,
                # count(DISTINCT) skips NULLs: unique means every non-NULL value differs.
                "unique": exact and z == 0 and d == n,
                "unique_pct": round(100.0 * min(d, n) / n, 2) if n else None,
            }
        )
    return {"rows": n, "columns": out}


PAIR_COLUMNS = 5
PAIRS_COUNTED = 4


def unique_pair(wh: Warehouse, full_name: str, columns: list[str]) -> list[str] | None:
    """Two of the likeliest key columns that identify each row together, or None.

    All pairs are estimated in one scan; only the likely ones are then counted exactly.
    """
    names = columns[:PAIR_COLUMNS]
    pairs = [(a, b) for i, a in enumerate(names) for b in names[i + 1 :]]
    if not pairs:
        return None
    counts = ", ".join(
        f"approx_count_distinct(struct({col(a)}, {col(b)}), 0.02) AS p{i}"
        for i, (a, b) in enumerate(pairs)
    )
    r = wh.query(f"SELECT count(*) AS n, {counts} FROM {quote_table(full_name)}")[0]
    if not r["n"]:
        return None
    # The estimate can't tell "unique" from "nearly unique", so the likely pairs are counted.
    # Earlier columns are likelier keys: of several unique pairs, the first one is taken.
    likely = [p for i, p in enumerate(pairs) if r[f"p{i}"] >= 0.93 * r["n"]][:PAIRS_COUNTED]
    if not likely:
        return None
    with ThreadPoolExecutor(max_workers=len(likely)) as pool:
        stats = list(pool.map(lambda p: key_stats(wh, full_name, list(p), None), likely))
    return next(
        (
            list(p)
            for p, st in zip(likely, stats, strict=True)
            if not st["duplicates"] and not st["null_keys"]
        ),
        None,
    )


def key_stats(wh: Warehouse, full_name: str, keys: list[str], where: str | None) -> dict:
    """Exact duplicate and NULL counts for the chosen key, with the config's filter."""
    k = ", ".join(col(x) for x in keys)
    nulls = " OR ".join(f"{col(x)} IS NULL" for x in keys)
    sql = (
        f"SELECT count(*) AS n, count(DISTINCT {k}) AS d, count_if({nulls}) AS z"
        f" FROM {quote_table(full_name)}"
    )
    if where:
        sql += f" WHERE ({where})"
    r = wh.query(sql)[0]
    # count(DISTINCT a, b) skips rows with a NULL key part.
    return {"rows": r["n"], "duplicates": r["n"] - r["z"] - r["d"], "null_keys": r["z"]}


def key_issues(
    wh: Warehouse, config: ReconConfig, plan_source_names: dict[str, str]
) -> list[Issue]:
    if not config.join_keys:
        return []
    target_keys = list(config.join_keys)
    lower = {k.lower(): v for k, v in plan_source_names.items()}
    source_keys = [lower.get(k.lower(), k) for k in target_keys]
    sides = [
        ("source", config.source.full_name, source_keys, config.source_filter),
        ("target", config.target.full_name, target_keys, config.target_filter),
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        stats = list(pool.map(lambda s: key_stats(wh, s[1], s[2], s[3]), sides))
    issues = []
    for (side, _, keys, _), st in zip(sides, stats, strict=True):
        label = ", ".join(keys)
        if st["duplicates"]:
            issues.append(
                Issue(
                    "warning",
                    f"Key ({label}) is not unique in the {side}: {st['duplicates']:,} surplus rows."
                    " The column comparison will be skipped until keys are unique; add a filter"
                    " or choose more key columns.",
                    "join_keys",
                )
            )
        if st["null_keys"]:
            issues.append(
                Issue(
                    "warning",
                    f"{st['null_keys']:,} {side} rows have a NULL in the key ({label}).",
                    "join_keys",
                )
            )
        if not st["duplicates"] and not st["null_keys"]:
            issues.append(
                Issue(
                    "info",
                    f"Key ({label}) is unique in the {side} ({st['rows']:,} rows).",
                    "join_keys",
                )
            )
    return issues
