"""Engine-independent Spark operations: loading, snapshots, the duplicate gate,
missing-row detail, aggregates, masking and the shared mismatch condition."""

from __future__ import annotations

import json

from pyspark.sql import Column, DataFrame
from pyspark.sql import functions as F

from recon_engine.checks import CheckResult
from recon_engine.models import AggregateCheck, ColumnTolerance, CompareOptions
from recon_engine.plan import quote

NUMERIC_PREFIXES = ("tinyint", "smallint", "int", "bigint", "decimal", "double", "float")


def qualified(full_name: str) -> str:
    return ".".join(quote(p) for p in full_name.split("."))


def column_types(spark, full_name: str) -> dict[str, str]:
    return {f.name: f.dataType.simpleString() for f in spark.table(qualified(full_name)).schema}


def delta_version(spark, full_name: str) -> int | None:
    try:
        row = spark.sql(f"DESCRIBE HISTORY {qualified(full_name)} LIMIT 1").collect()[0]
        return int(row["version"])
    except Exception:  # noqa: BLE001 - views / non-Delta sources have no history
        return None


def load(spark, full_name: str, select_exprs: list[str], flt: str | None) -> DataFrame:
    df = spark.table(qualified(full_name))
    if flt:
        df = df.where(flt)  # filter uses the side's own column names, before renaming
    return df.selectExpr(*select_exprs)


def masked_value(col: Column, masked: bool) -> Column:
    v = col.cast("string")
    return F.sha2(v, 256) if masked else v


def row_json(df: DataFrame, masked: set[str]) -> Column:
    return F.to_json(
        F.struct(*[masked_value(F.col(quote(c)), c.lower() in masked).alias(c) for c in df.columns])
    )


def key_json(keys: list[str]) -> Column:
    """Key values as strings, so key_json is identical whichever engine produced it
    (Lakebridge stores keys as strings)."""
    return F.to_json(F.struct(*[F.col(quote(k)).cast("string").alias(k) for k in keys]))


def duplicate_keys(df: DataFrame, keys: list[str], side: str, cap: int):
    """Returns (duplicate_key_count, surplus_rows, sample DataFrame in mismatch layout)."""
    g = df.groupBy(*[quote(k) for k in keys]).count().where("count > 1")
    stats = g.agg(F.count(F.lit(1)).alias("k"), F.sum("count").alias("r")).collect()[0]
    k = int(stats["k"] or 0)
    surplus = int(stats["r"] or 0) - k
    sample = g.limit(cap).select(
        F.lit(f"duplicate_key_{side}").alias("mismatch_type"),
        key_json(keys).alias("key_json"),
        F.lit(None).cast("string").alias("column_name"),
        F.col("count").cast("string").alias("source_value" if side == "source" else "target_value"),
        F.lit(None).cast("string").alias("target_value" if side == "source" else "source_value"),
    )
    return k, surplus, sample


def missing_rows(
    left: DataFrame,
    right: DataFrame,
    keys: list[str],
    missing_in: str,
    masked: set[str],
    cap: int | None,
) -> DataFrame:
    """Rows of `left` whose keys are absent from `right`, in mismatch layout."""
    anti = left.join(right.select(*[quote(k) for k in keys]), on=keys, how="left_anti")
    if cap is not None:
        anti = anti.limit(cap)
    payload = row_json(anti, masked)
    return anti.select(
        F.lit(f"missing_in_{missing_in}").alias("mismatch_type"),
        key_json(keys).alias("key_json"),
        F.lit(None).cast("string").alias("column_name"),
        (payload if missing_in == "target" else F.lit(None).cast("string")).alias("source_value"),
        (payload if missing_in == "source" else F.lit(None).cast("string")).alias("target_value"),
    )


def is_numeric(spark_type: str) -> bool:
    return spark_type.lower().startswith(NUMERIC_PREFIXES)


def mismatch_condition(
    s: Column, t: Column, spark_type: str, tol: ColumnTolerance | None, opts: CompareOptions
) -> Column:
    """True where the pair differs, with DataComPy's semantics (|s-t| > abs + rel*|t|)."""
    if is_numeric(spark_type) and tol and (tol.abs_tol or tol.rel_tol):
        allowed = F.lit(tol.abs_tol) + F.lit(tol.rel_tol) * F.abs(t)
        return (s.isNull() != t.isNull()) | (F.abs(s - t) > allowed)
    if spark_type.lower() == "string":
        if opts.ignore_spaces:
            s, t = F.trim(s), F.trim(t)
        if opts.ignore_case:
            s, t = F.lower(s), F.lower(t)
    return ~s.eqNullSafe(t)


def aggregate_checks(
    src: DataFrame,
    tgt: DataFrame,
    aggregates: list[AggregateCheck],
    tolerances: dict[str, ColumnTolerance],
    sample_groups: int = 50,
) -> list[CheckResult]:
    out = []
    for agg in aggregates:
        fn = agg.function.value
        gb = [quote(g) for g in agg.group_by]
        for col in agg.columns:
            expr = f"{fn}({quote(col)})"
            s = (src.groupBy(*gb) if gb else src).agg(F.expr(expr).alias("source_value"))
            t = (tgt.groupBy(*gb) if gb else tgt).agg(F.expr(expr).alias("target_value"))
            j = s.join(t, on=list(agg.group_by), how="full_outer") if gb else s.crossJoin(t)
            sv, tv = F.col("source_value"), F.col("target_value")
            diff = ~sv.eqNullSafe(tv)
            tol = tolerances.get(col.lower())
            if tol and tol.abs_tol and fn in ("sum", "avg"):
                diff = diff & (sv.isNull() | tv.isNull() | (F.abs(sv - tv) > F.lit(tol.abs_tol)))
            bad = j.where(diff)
            n = bad.count()
            samples = [
                json.loads(r[0])
                for r in bad.select(F.to_json(F.struct(*bad.columns)))
                .limit(sample_groups)
                .collect()
            ]
            name = f"aggregate:{fn}({col})" + (f" by {','.join(agg.group_by)}" if gb else "")
            out.append(
                CheckResult(
                    name,
                    n == 0,
                    observed=n,
                    limit=0,
                    unit="groups",
                    details={"mismatched_groups_sample": samples},
                )
            )
    return out
