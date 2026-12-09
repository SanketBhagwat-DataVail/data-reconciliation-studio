"""Spike S7: DataComPy SparkSQLCompare on Databricks serverless.

Runs two scenarios over the seeded orders tables and checks each result against the
seed manifest. Records the installed API surface (we could not confirm every parameter
from the docs), runtimes, and whether ReportData.to_dict() is JSON-serializable.

Scenarios
  strict   - no tolerance, case/space sensitive
  relaxed  - abs_tol 0.011 on amount, ignore_case, ignore_spaces

Output: printed JSON + table {catalog}.{schema}.spike_s7_results (one row per check).
"""

from __future__ import annotations

import argparse
import inspect
import json
import time
import traceback
from importlib.metadata import version

import datacompy
from datacompy import SparkSQLCompare
from pyspark.sql import SparkSession

EXCLUDE = ["etl_load_ts"]  # schema-only difference, checked separately


def ctor_params() -> set[str]:
    return set(inspect.signature(SparkSQLCompare.__init__).parameters)


def build_compare(spark, df1, df2, *, relaxed: bool, params: set[str], notes: list[str]):
    kwargs = {
        "join_columns": ["order_id"],
        "df1_name": "source",
        "df2_name": "target",
    }
    if "cache_intermediates" in params:
        kwargs["cache_intermediates"] = False
    else:
        notes.append("cache_intermediates not in signature")
    if relaxed:
        for opt in ("ignore_case", "ignore_spaces"):
            if opt in params:
                kwargs[opt] = True
            else:
                notes.append(f"{opt} not supported by SparkSQLCompare")
        kwargs["abs_tol"] = {"amount": 0.011}
    try:
        return SparkSQLCompare(spark, df1, df2, **kwargs), kwargs
    except (TypeError, ValueError) as e:
        if relaxed and isinstance(kwargs.get("abs_tol"), dict):
            notes.append(f"per-column abs_tol dict rejected ({e}); using scalar 0.011")
            kwargs["abs_tol"] = 0.011
            return SparkSQLCompare(spark, df1, df2, **kwargs), kwargs
        raise


def mismatch_counts(report_dict: dict) -> dict[str, int]:
    stats = (report_dict.get("mismatch_stats") or {}).get("stats") or []
    return {s["column"]: int(s["unequal_cnt"]) for s in stats}


def run_scenario(spark, src, tgt, relaxed: bool, params: set[str]) -> dict:
    notes: list[str] = []
    t0 = time.time()
    cmp, kwargs = build_compare(spark, src, tgt, relaxed=relaxed, params=params, notes=notes)
    t_compare = time.time() - t0

    t1 = time.time()
    data = cmp.build_report_data()
    as_dict = data.to_dict()
    payload = json.dumps(as_dict, default=str)
    t_report = time.time() - t1

    rs = as_dict.get("row_summary", {})
    out = {
        "scenario": "relaxed" if relaxed else "strict",
        "kwargs": {k: v for k, v in kwargs.items()},
        "notes": notes,
        "seconds_compare": round(t_compare, 1),
        "seconds_report": round(t_report, 1),
        "to_dict_json_bytes": len(payload),
        "to_dict_keys": sorted(as_dict),
        "row_summary": {
            k: rs.get(k)
            for k in (
                "common_rows",
                "df1_unique",
                "df2_unique",
                "unequal_rows",
                "equal_rows",
                "has_duplicates",
            )
        },
        "column_summary": {
            k: (as_dict.get("column_summary") or {}).get(k)
            for k in ("df1_unique_columns", "df2_unique_columns")
        },
        "mismatch_by_column": mismatch_counts(as_dict),
    }
    try:
        t2 = time.time()
        full = cmp.all_mismatch()
        out["all_mismatch_rows"] = full.count()
        out["seconds_all_mismatch"] = round(time.time() - t2, 1)
    except Exception as e:  # noqa: BLE001 - spike: record, don't fail
        out["all_mismatch_error"] = repr(e)
    return out


def evaluate(results: dict, manifest: dict[str, int]) -> list[tuple]:
    """(scenario, check, expected, observed, passed)."""
    rows = []
    m = manifest
    for name, r in results.items():
        mc = r["mismatch_by_column"]
        strict = name == "strict"
        exp = {
            "amount": m["value_mismatch"] + (m["within_tolerance"] if strict else 0),
            "status": m["case_only"] if strict else 0,
            "customer_name": m["trailing_space"] if strict else 0,
            "ship_date": m["null_mismatch"],
            "order_ts": m["timestamp_precision"],
        }
        for col, e in exp.items():
            o = mc.get(col, 0)
            rows.append((name, f"mismatch.{col}", e, o, e == o))
        # Duplicates: DataComPy pairs duplicate keys and reports surplus rows as unique,
        # so df1_unique = missing_in_target + surplus duplicates.
        rows.append(
            (
                name,
                "df1_unique",
                m["missing_in_target"] + m["duplicate_key_source"],
                r["row_summary"]["df1_unique"],
                None,
            )
        )
        rows.append(
            (
                name,
                "df2_unique",
                m["missing_in_source"],
                r["row_summary"]["df2_unique"],
                r["row_summary"]["df2_unique"] == m["missing_in_source"],
            )
        )
        if "all_mismatch_rows" in r:
            # Complete (not sampled) detail: rows with >=1 mismatching column.
            rows.append(
                (
                    name,
                    "all_mismatch_rows",
                    r["row_summary"]["unequal_rows"],
                    r["all_mismatch_rows"],
                    r["all_mismatch_rows"] == r["row_summary"]["unequal_rows"],
                )
            )
    return rows


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--catalog", default="sandbox")
    p.add_argument("--schema", default="recon_test")
    args = p.parse_args()
    ns = f"{args.catalog}.{args.schema}"

    spark = SparkSession.builder.getOrCreate()
    params = ctor_params()
    env = {
        "datacompy_version": version("datacompy"),
        "pyspark_version": version("pyspark") if _has("pyspark") else "builtin",
        "spark_connect": type(spark).__module__,
        "ctor_params": sorted(params - {"self"}),
        "methods": sorted(n for n in dir(SparkSQLCompare) if not n.startswith("_")),
    }
    print("ENV", json.dumps(env, indent=2))

    src = spark.table(f"{ns}.orders_source").drop(*EXCLUDE)
    tgt = spark.table(f"{ns}.orders_target").drop(*EXCLUDE)
    manifest = {
        r.difference_type: r.expected_rows for r in spark.table(f"{ns}.seed_manifest").collect()
    }

    results = {}
    for relaxed in (False, True):
        name = "relaxed" if relaxed else "strict"
        try:
            results[name] = run_scenario(spark, src, tgt, relaxed, params)
        except Exception:  # noqa: BLE001
            results[name] = {"error": traceback.format_exc()}
        print("RESULT", name, json.dumps(results[name], indent=2, default=str))

    ok = {k: v for k, v in results.items() if "error" not in v}
    checks = evaluate(ok, manifest)
    for c in checks:
        print("CHECK", c)
    spark.createDataFrame(
        [(*c[:2], int(c[2]), int(c[3] or 0), c[4]) for c in checks],
        "scenario string, check string, expected long, observed long, passed boolean",
    ).write.mode("overwrite").saveAsTable(f"{ns}.spike_s7_results")
    spark.createDataFrame(
        [(json.dumps(env), json.dumps(results, default=str))], "env string, results string"
    ).write.mode("overwrite").saveAsTable(f"{ns}.spike_s7_raw")

    if any(c[4] is False for c in checks) or len(ok) != len(results):
        raise SystemExit("S7: some checks failed; see spike_s7_results")


def _has(mod: str) -> bool:
    try:
        version(mod)
        return True
    except Exception:  # noqa: BLE001
        return False


if __name__ == "__main__":
    print("datacompy", datacompy.__version__)
    main()
