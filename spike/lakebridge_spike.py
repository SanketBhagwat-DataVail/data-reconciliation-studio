"""Spike S3+S4: Lakebridge Reconcile run from a job with a config built in code.

Databricks -> Databricks on the seeded orders tables (SQL Server source comes later).
Scenarios, each a separate recon_id:
  all_strict      - report_type "all", no thresholds, sampling at the max (50,000)
  all_threshold   - same, plus a column threshold on amount (+-0.011)
  aggregates      - SUM/COUNT/MIN/MAX, grouped by region where useful

Then reads Lakebridge's metadata tables, checks them against seed_manifest, and records
output schemas (S5 input). Results: {catalog}.{schema}.spike_s3_results / spike_s3_raw.
"""

from __future__ import annotations

import argparse
import json
import time
import traceback
from importlib.metadata import version

from databricks.labs.lakebridge.config import (
    ReconcileConfig,
    ReconcileMetadataConfig,
    SourceConnectionConfig,
    TableRecon,
    TargetConnectionConfig,
)
from databricks.labs.lakebridge.reconcile.exception import ReconciliationException
from databricks.labs.lakebridge.reconcile.recon_config import (
    Aggregate,
    ColumnThresholds,
    SamplingOptions,
    SamplingSpecifications,
    Table,
)
from databricks.labs.lakebridge.reconcile.trigger_recon_aggregate_service import (
    TriggerReconAggregateService,
)
from databricks.labs.lakebridge.reconcile.trigger_recon_service import TriggerReconService
from databricks.sdk import WorkspaceClient
from pyspark.sql import SparkSession

META_SCHEMA = "recon_lakebridge"
META_VOLUME = "reconcile_volume"
SAMPLE_MAX = 50_000


def recon_config(catalog: str, schema: str, report_type: str) -> ReconcileConfig:
    return ReconcileConfig(
        report_type=report_type,
        source=SourceConnectionConfig(dialect="databricks", catalog=catalog, schema=schema),
        target=TargetConnectionConfig(catalog=catalog, schema=schema),
        metadata_config=ReconcileMetadataConfig(
            catalog=catalog, schema=META_SCHEMA, volume=META_VOLUME
        ),
    )


def table(**extra) -> Table:
    return Table(
        source_name="orders_source",
        target_name="orders_target",
        join_columns=["order_id"],
        **extra,
    )


def sampling() -> SamplingOptions:
    return SamplingOptions(specifications=SamplingSpecifications(value=SAMPLE_MAX))


def run(name, fn, ws, spark, tables, cfg) -> dict:
    t0 = time.time()
    out = {"scenario": name}
    try:
        res = fn(ws, spark, TableRecon(tables=tables), cfg)
        out["raised"] = False
    except ReconciliationException as e:
        # Raised when a table had an exception; mismatches alone do not raise.
        res = e.reconcile_output
        out["raised"] = True
        out["exception"] = str(e)[:2000]
    except Exception:  # noqa: BLE001 - spike: record and continue
        out["error"] = traceback.format_exc()[-4000:]
        out["seconds"] = round(time.time() - t0, 1)
        return out
    out["seconds"] = round(time.time() - t0, 1)
    out["recon_id"] = res.recon_id
    out["tables"] = [
        {
            "status": str(r.status),
            "exception_message": r.exception_message,
        }
        for r in res.results
    ]
    return out


def collect_outputs(spark, meta: str, recon_id: str) -> dict:
    def q(sql: str, *tables: str):
        if not all(spark.catalog.tableExists(f"{meta}.{t}") for t in tables):
            return None
        return [r.asDict(recursive=True) for r in spark.sql(sql).collect()]

    main = q(f"SELECT * FROM {meta}.main WHERE recon_id = '{recon_id}'", "main") or []
    ids = ", ".join(str(m["recon_table_id"]) for m in main) or "NULL"
    out = {"main": main}
    out["metrics"] = q(f"SELECT * FROM {meta}.metrics WHERE recon_table_id IN ({ids})", "metrics")
    out["details_counts"] = q(
        f"SELECT recon_type, count(*) AS n FROM {meta}.details "
        f"WHERE recon_table_id IN ({ids}) GROUP BY recon_type",
        "details",
    )
    out["mismatch_columns_in_sample"] = q(
        f"SELECT col, count(*) AS n FROM {meta}.details "
        f"LATERAL VIEW explode(mismatch_columns) AS col "
        f"WHERE recon_table_id IN ({ids}) GROUP BY col",
        "details",
    )
    out["schema_rows"] = q(
        f"SELECT source_column, source_datatype, databricks_column, databricks_datatype, is_valid "
        f"FROM {meta}.schema_details WHERE recon_table_id IN ({ids})",
        "schema_details",
    )
    out["aggregate_metrics"] = q(
        f"SELECT m.rule_id, r.rule_info, m.recon_metrics FROM {meta}.aggregate_metrics m "
        f"JOIN {meta}.aggregate_rules r USING (rule_id) WHERE m.recon_table_id IN ({ids})",
        "aggregate_metrics",
        "aggregate_rules",
    )
    out["aggregate_details_counts"] = q(
        f"SELECT rule_id, recon_type, count(*) AS n FROM {meta}.aggregate_details "
        f"WHERE recon_table_id IN ({ids}) GROUP BY rule_id, recon_type",
        "aggregate_details",
    )
    return out


def table_schemas(spark, meta: str) -> dict:
    # Lakebridge leaves short-lived views (e.g. *_df_threshold_vw) that may already be
    # dropped by the time we read them, so only permanent tables, and tolerate races.
    out = {}
    for t in spark.catalog.listTables(meta):
        if t.isTemporary or (t.tableType or "").upper() == "VIEW":
            continue
        try:
            out[t.name] = spark.table(f"{meta}.{t.name}").schema.simpleString()
        except Exception as e:  # noqa: BLE001
            out[t.name] = f"unreadable: {type(e).__name__}"
    return out


def evaluate(results: dict, manifest: dict) -> list[tuple]:
    """(scenario, check, expected, observed, passed)."""
    rows = []
    m = manifest
    for name in ("all_strict", "all_threshold"):
        r = results.get(name, {})
        metrics = (r.get("outputs") or {}).get("metrics") or []
        if not metrics:
            rows.append((name, "metrics_present", 1, 0, False))
            continue
        rm = metrics[0]["recon_metrics"]
        rc, cc = rm.get("row_comparison") or {}, rm.get("column_comparison") or {}
        rows.append(
            (
                name,
                "missing_in_target",
                m["missing_in_target"],
                rc.get("missing_in_target"),
                rc.get("missing_in_target") == m["missing_in_target"],
            )
        )
        rows.append(
            (
                name,
                "missing_in_source",
                m["missing_in_source"],
                rc.get("missing_in_source"),
                rc.get("missing_in_source") == m["missing_in_source"],
            )
        )
        # Expected values are the seeded truth, so a failing check marks a Lakebridge gap.
        # Strict: 6 buckets differ (amount x2, status, customer_name, ship_date, order_ts).
        # Threshold on amount (+-0.011): the +0.01 bucket passes, the +10 bucket is reported
        # as threshold_mismatch, the other 4 buckets stay absolute mismatches.
        expected_abs = 60_000 if name == "all_strict" else 40_000
        abs_mm = cc.get("absolute_mismatch")
        rows.append((name, "absolute_mismatch_rows", expected_abs, abs_mm, abs_mm == expected_abs))
        exp_thr = 0 if name == "all_strict" else m["value_mismatch"]
        thr = cc.get("threshold_mismatch")
        rows.append((name, "threshold_mismatch_rows", exp_thr, thr, thr == exp_thr))
        cols = set((cc.get("mismatch_columns") or "").split(","))
        rows.append(
            (
                name,
                "customer_name_flagged",
                1,
                int("customer_name" in cols),
                "customer_name" in cols,
            )
        )
        # Duplicate keys in the source are not visible in any Lakebridge metric.
        rows.append((name, "duplicate_keys_reported", m["duplicate_key_source"], 0, False))
        rows.append(
            (
                name,
                "source_record_count",
                m["row_count_source"],
                rm.get("source_record_count"),
                None,
            )
        )
        rows.append(
            (
                name,
                "target_record_count",
                m["row_count_target"],
                rm.get("target_record_count"),
                rm.get("target_record_count") == m["row_count_target"],
            )
        )
        sample = {d["recon_type"]: d["n"] for d in r["outputs"].get("details_counts", [])}
        rows.append(
            (
                name,
                "details_sample_mismatch",
                min(SAMPLE_MAX, expected_abs),
                sample.get("mismatch", 0),
                None,
            )
        )

    # Schema run: the target-only column should be reported.
    schema_rows = ((results.get("schema_only") or {}).get("outputs") or {}).get("schema_rows") or []
    seen = {(s.get("databricks_column") or s.get("source_column")) for s in schema_rows}
    rows.append(
        (
            "schema_only",
            "etl_load_ts_reported",
            1,
            int("etl_load_ts" in seen),
            "etl_load_ts" in seen,
        )
    )

    # Aggregates: mismatching groups per rule vs ground truth (verified by SQL on 10M rows).
    expected_agg = {
        ("sum", "amount"): 5,
        ("max", "amount"): 3,
        ("count", "order_id"): 1,
        ("min", "order_ts"): 0,
    }
    agg = ((results.get("aggregates") or {}).get("outputs") or {}).get("aggregate_metrics") or []
    for a in agg:
        key = (a["rule_info"]["agg_type"], a["rule_info"]["agg_column"])
        obs = a["recon_metrics"]["mismatch"]
        exp = expected_agg.get(key)
        rows.append(("aggregates", f"{key[0]}({key[1]})_groups", exp or 0, obs, obs == exp))
    return rows


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--catalog", default="sandbox")
    p.add_argument("--schema", default="recon_test")
    args = p.parse_args()
    cat, sch = args.catalog, args.schema
    meta = f"{cat}.{META_SCHEMA}"

    spark = SparkSession.builder.getOrCreate()
    ws = WorkspaceClient()
    spark.sql(f"CREATE SCHEMA IF NOT EXISTS {meta} COMMENT 'Lakebridge reconcile metadata (spike)'")
    spark.sql(f"CREATE VOLUME IF NOT EXISTS {meta}.{META_VOLUME}")

    env = {
        "lakebridge_version": version("databricks-labs-lakebridge"),
        "databricks_sdk_version": version("databricks-sdk"),
    }
    print("ENV", json.dumps(env))

    manifest = {
        r.difference_type: r.expected_rows
        for r in spark.table(f"{cat}.{sch}.seed_manifest").collect()
    }

    results = {}
    # Schema check keeps etl_load_ts, which exists only in the target.
    results["schema_only"] = run(
        "schema_only",
        TriggerReconService.trigger_recon,
        ws,
        spark,
        [table()],
        recon_config(cat, sch, "schema"),
    )
    # Data runs drop it: Lakebridge's data report raises ColumnMismatchException when the
    # two sides have different column sets (found in the first spike run).
    drop = ["etl_load_ts"]
    results["all_strict"] = run(
        "all_strict",
        TriggerReconService.trigger_recon,
        ws,
        spark,
        [table(sampling_options=sampling(), drop_columns=drop)],
        recon_config(cat, sch, "all"),
    )
    results["all_threshold"] = run(
        "all_threshold",
        TriggerReconService.trigger_recon,
        ws,
        spark,
        [
            table(
                sampling_options=sampling(),
                drop_columns=drop,
                column_thresholds=[
                    ColumnThresholds(
                        column_name="amount",
                        lower_bound="-0.011",
                        upper_bound="0.011",
                        type="decimal",
                    )
                ],
            )
        ],
        recon_config(cat, sch, "all"),
    )
    results["aggregates"] = run(
        "aggregates",
        TriggerReconAggregateService.trigger_recon_aggregates,
        ws,
        spark,
        [
            table(
                aggregates=[
                    Aggregate(type="sum", agg_columns=["amount"], group_by_columns=["region"]),
                    Aggregate(type="count", agg_columns=["order_id"]),
                    Aggregate(type="min", agg_columns=["order_ts"]),
                    Aggregate(type="max", agg_columns=["amount"], group_by_columns=["region"]),
                ]
            )
        ],
        recon_config(cat, sch, "aggregate"),
    )

    for name, r in results.items():
        if r.get("recon_id"):
            try:
                r["outputs"] = collect_outputs(spark, meta, r["recon_id"])
            except Exception:  # noqa: BLE001
                r["outputs_error"] = traceback.format_exc()[-3000:]
        print("RESULT", name, json.dumps(r, indent=2, default=str)[:20000])

    # Ground truth for aggregates, computed directly.
    gt = spark.sql(f"""
        WITH s AS (SELECT region, sum(amount) s_sum, max(amount) s_max
                   FROM {cat}.{sch}.orders_source GROUP BY region),
             t AS (SELECT region, sum(amount) t_sum, max(amount) t_max
                   FROM {cat}.{sch}.orders_target GROUP BY region)
        SELECT region, s_sum, t_sum, s_sum <> t_sum AS sum_differs,
               s_max, t_max, s_max <> t_max AS max_differs
        FROM s JOIN t USING (region)
        UNION ALL
        SELECT '_all_', (SELECT count(order_id) FROM {cat}.{sch}.orders_source),
               (SELECT count(order_id) FROM {cat}.{sch}.orders_target), NULL,
               (SELECT unix_millis(min(order_ts)) FROM {cat}.{sch}.orders_source),
               (SELECT unix_millis(min(order_ts)) FROM {cat}.{sch}.orders_target), NULL
        """).collect()
    print("AGG_GROUND_TRUTH", [r.asDict() for r in gt])

    schemas = table_schemas(spark, meta)
    print("OUTPUT_SCHEMAS", json.dumps(schemas, indent=2))

    checks = evaluate(results, manifest)
    for c in checks:
        print("CHECK", c)
    spark.createDataFrame(
        [(c[0], c[1], int(c[2] or 0), int(c[3] or 0), c[4]) for c in checks],
        "scenario string, check string, expected long, observed long, passed boolean",
    ).write.mode("overwrite").saveAsTable(f"{cat}.{sch}.spike_s3_results")
    spark.createDataFrame(
        [
            (
                json.dumps(env),
                json.dumps(results, default=str),
                json.dumps(schemas),
                json.dumps([r.asDict() for r in gt], default=str),
            )
        ],
        "env string, results string, output_schemas string, agg_ground_truth string",
    ).write.mode("overwrite").saveAsTable(f"{cat}.{sch}.spike_s3_raw")


if __name__ == "__main__":
    main()
