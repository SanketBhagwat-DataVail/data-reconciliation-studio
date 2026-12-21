"""DataComPy adapter (SparkSQLCompare, verified in spike S7 with datacompy 1.3.0)."""

from __future__ import annotations

from functools import reduce

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from recon_engine.align import select_lists
from recon_engine.models import ReconConfig
from recon_engine.plan import ColumnPlan
from recon_engine.runners import EngineError, EngineResult
from recon_engine.spark_ops import is_numeric, masked_value, mismatch_condition, missing_rows


def _col_ref(columns: list[str], name: str, side: str) -> str:
    for candidate in (f"{name}_{side}", name):
        if candidate in columns:
            return candidate
    raise EngineError(f"all_mismatch() has no column for {name!r} ({side}); got {columns[:30]}")


def run(
    spark,
    src: DataFrame,
    tgt: DataFrame,
    config: ReconConfig,
    plan: ColumnPlan,
) -> EngineResult:
    from datacompy import SparkSQLCompare

    tolerances = {t.column.lower(): t for t in config.tolerances}
    abs_tol = {
        c: tolerances[c.lower()].abs_tol
        for c in plan.compare_columns
        if c.lower() in tolerances and tolerances[c.lower()].abs_tol
    }
    rel_tol = {
        c: tolerances[c.lower()].rel_tol
        for c in plan.compare_columns
        if c.lower() in tolerances and tolerances[c.lower()].rel_tol
    }
    kwargs = {
        "join_columns": plan.key_columns,
        "df1_name": "source",
        "df2_name": "target",
        "cache_intermediates": False,  # required on serverless
        "cast_column_names_lower": False,
        "ignore_case": config.options.ignore_case,
        "ignore_spaces": config.options.ignore_spaces,
    }
    if abs_tol:
        kwargs["abs_tol"] = abs_tol
    if rel_tol:
        kwargs["rel_tol"] = rel_tol

    # Missing rows below still come from the untouched sides.
    src_types, tgt_types = dict(src.dtypes), dict(tgt.dtypes)
    src_exprs, tgt_exprs = select_lists(plan.all_columns, plan.key_columns, src_types, tgt_types)
    aligned_src, aligned_tgt = src.selectExpr(*src_exprs), tgt.selectExpr(*tgt_exprs)
    aligned_types = dict(aligned_tgt.dtypes)
    warnings = [
        f"{c}: the tolerance isn't applied, because one side holds text"
        for c in plan.compare_columns
        if c.lower() in tolerances and not is_numeric(aligned_types[c])
    ]

    cmp = SparkSQLCompare(spark, aligned_src, aligned_tgt, **kwargs)
    report = cmp.build_report_data().to_dict()
    rs = report["row_summary"]
    per_column = {
        s["column"]: int(s["unequal_cnt"])
        for s in (report.get("mismatch_stats") or {}).get("stats") or []
        if int(s["unequal_cnt"]) > 0
    }

    full = config.full_detail
    cap = None if full else config.mismatch_sample_cap
    masked = {c.lower() for c in config.masked_columns}

    am = cmp.all_mismatch()
    cols = am.columns
    key_struct = F.to_json(
        F.struct(
            *[F.col(_col_ref(cols, k, "source")).cast("string").alias(k) for k in plan.key_columns]
        )
    )
    parts = []
    for c in plan.compare_columns:
        s = F.col(_col_ref(cols, c, "source"))
        t = F.col(_col_ref(cols, c, "target"))
        cond = mismatch_condition(s, t, aligned_types[c], tolerances.get(c.lower()), config.options)
        part = am.where(cond)
        if cap is not None:
            part = part.limit(cap)
        parts.append(
            part.select(
                F.lit("value_mismatch").alias("mismatch_type"),
                key_struct.alias("key_json"),
                F.lit(c).alias("column_name"),
                masked_value(s, c.lower() in masked).alias("source_value"),
                masked_value(t, c.lower() in masked).alias("target_value"),
            )
        )
    value_detail = reduce(DataFrame.unionByName, parts) if parts else None

    missing_detail = [
        missing_rows(src, tgt, plan.key_columns, "target", masked, cap),
        missing_rows(tgt, src, plan.key_columns, "source", masked, cap),
    ]
    miss_t, miss_s = int(rs["df1_unique"]), int(rs["df2_unique"])
    largest = max([miss_t, miss_s, *per_column.values()], default=0)
    return EngineResult(
        engine="datacompy",
        engine_ref=None,
        missing_in_target=miss_t,
        missing_in_source=miss_s,
        rows_mismatched=int(rs["unequal_rows"]),
        per_column=per_column,
        value_detail=value_detail,
        missing_detail=missing_detail,
        detail_complete=full or largest <= config.mismatch_sample_cap,
        warnings=warnings,
    )
