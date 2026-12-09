"""Spike S1: seed a source/target `orders` pair with a known set of differences.

Runs on Databricks (serverless job). Writes:
  {catalog}.{schema}.orders_source    - "legacy" side
  {catalog}.{schema}.orders_target    - "migrated" side, with injected differences
  {catalog}.{schema}.seed_manifest    - every injected difference and its exact row count

Differences are assigned by bucket = order_id % 1000, so they never overlap and the
manifest counts are exact. The run is deterministic: the same --rows gives the same data.

Usage (job parameters): --catalog sandbox --schema recon_test --rows 10000000
"""

from __future__ import annotations

import argparse

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

# bucket -> (difference_type, column, description). Applied to target unless noted.
BUCKETS = {
    1: ("missing_in_target", None, "row deleted from target"),
    2: ("value_mismatch", "amount", "amount +10.00 (beyond tolerance)"),
    3: ("within_tolerance", "amount", "amount +0.01 (inside abs_tol 0.01)"),
    4: ("case_only", "status", "status upper-cased (ignore_case should pass)"),
    5: ("trailing_space", "customer_name", "trailing space added (ignore_spaces should pass)"),
    6: ("null_mismatch", "ship_date", "ship_date set to NULL in target"),
    7: ("timestamp_precision", "order_ts", "order_ts truncated to whole seconds"),
    8: ("duplicate_key_source", "order_id", "row duplicated in source"),
}
EXTRA_TARGET_ROWS_RATIO = 2000  # one extra target-only row per 2000 source rows
REGIONS = ["NORTH", "SOUTH", "EAST", "WEST", "CENTRAL"]
STATUSES = ["Pending", "Shipped", "Delivered", "Cancelled", "Returned"]


def base_orders(spark: SparkSession, start: int, end: int) -> DataFrame:
    """Deterministic synthetic orders for order_id in [start, end)."""
    h = F.xxhash64("order_id")
    return (
        spark.range(start, end)
        .withColumnRenamed("id", "order_id")
        .withColumn("h", F.abs(h))
        .select(
            "order_id",
            (F.col("h") % 500_000 + 1).alias("customer_id"),
            F.concat(F.lit("Customer "), (F.col("h") % 500_000 + 1).cast("string")).alias(
                "customer_name"
            ),
            F.element_at(
                F.array(*[F.lit(r) for r in REGIONS]), (F.col("h") % 5 + 1).cast("int")
            ).alias("region"),
            F.element_at(
                F.array(*[F.lit(s) for s in STATUSES]), ((F.col("h") / 7) % 5 + 1).cast("int")
            ).alias("status"),
            F.date_add(F.lit("2024-01-01").cast("date"), (F.col("h") % 1000).cast("int")).alias(
                "order_date"
            ),
            # Whole seconds plus 1..999 ms: never on a whole second, so truncating to
            # seconds always produces a difference and the manifest count stays exact.
            F.timestamp_millis(
                F.lit(1_704_067_200_000) + (F.col("h") % 86_400_000) * 1000 + (F.col("h") % 999) + 1
            ).alias("order_ts"),
            ((F.col("h") % 20) + 1).cast("int").alias("quantity"),
            ((F.col("h") % 1_000_000) / 100).cast("decimal(18,2)").alias("amount"),
            F.date_add(F.lit("2024-01-03").cast("date"), (F.col("h") % 1000).cast("int")).alias(
                "ship_date"
            ),
        )
    )


def build(spark: SparkSession, rows: int) -> tuple[DataFrame, DataFrame]:
    src = base_orders(spark, 1, rows + 1)
    b = F.col("order_id") % 1000

    dup = src.where(b == 8)
    source = src.unionByName(dup)

    tgt = src.where(b != 1)
    tgt = (
        tgt.withColumn(
            "amount",
            F.when(b == 2, F.col("amount") + F.lit(10).cast("decimal(18,2)"))
            .when(b == 3, F.col("amount") + F.lit(0.01).cast("decimal(18,2)"))
            .otherwise(F.col("amount"))
            .cast("decimal(18,2)"),
        )
        .withColumn("status", F.when(b == 4, F.upper("status")).otherwise(F.col("status")))
        .withColumn(
            "customer_name",
            F.when(b == 5, F.concat("customer_name", F.lit(" "))).otherwise(F.col("customer_name")),
        )
        .withColumn(
            "ship_date", F.when(b == 6, F.lit(None).cast("date")).otherwise(F.col("ship_date"))
        )
        .withColumn(
            "order_ts",
            F.when(b == 7, F.date_trunc("second", "order_ts")).otherwise(F.col("order_ts")),
        )
    )
    extra = base_orders(spark, rows + 1, rows + 1 + rows // EXTRA_TARGET_ROWS_RATIO)
    # Schema difference: target carries an ETL audit column the source does not have.
    target = tgt.unionByName(extra).withColumn("etl_load_ts", F.current_timestamp())
    return source, target


def manifest(spark: SparkSession, source: DataFrame, target: DataFrame, rows: int) -> DataFrame:
    b = F.col("order_id") % 1000
    src_once = source.dropDuplicates(["order_id"])
    records = []
    for bucket, (kind, column, desc) in BUCKETS.items():
        expected = src_once.where(b == bucket).count()
        records.append((kind, column, desc, expected))
    records.append(
        (
            "missing_in_source",
            None,
            "target-only rows (ids above source range)",
            rows // EXTRA_TARGET_ROWS_RATIO,
        )
    )
    records.append(("schema_extra_column", "etl_load_ts", "column only in target", 1))
    records.append(("row_count_source", None, "total source rows incl. duplicates", source.count()))
    records.append(("row_count_target", None, "total target rows", target.count()))
    return spark.createDataFrame(
        records,
        "difference_type string, column_name string, description string, expected_rows long",
    )


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--catalog", default="sandbox")
    p.add_argument("--schema", default="recon_test")
    p.add_argument("--rows", type=int, default=10_000_000)
    args = p.parse_args()

    spark = SparkSession.builder.getOrCreate()
    ns = f"{args.catalog}.{args.schema}"
    spark.sql(f"CREATE SCHEMA IF NOT EXISTS {ns} COMMENT 'Data Reconciliation Studio spike data'")

    source, target = build(spark, args.rows)
    source.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(
        f"{ns}.orders_source"
    )
    target.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(
        f"{ns}.orders_target"
    )

    # Count from the written tables so the manifest reflects what is actually stored.
    m = manifest(
        spark, spark.table(f"{ns}.orders_source"), spark.table(f"{ns}.orders_target"), args.rows
    )
    m.write.mode("overwrite").saveAsTable(f"{ns}.seed_manifest")
    m.show(truncate=False)


if __name__ == "__main__":
    main()
