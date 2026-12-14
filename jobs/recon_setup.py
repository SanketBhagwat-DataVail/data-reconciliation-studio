"""recon-setup job: apply the access rules for results and Lakebridge metadata (M7).

Runs as the runner identity, which owns both schemas. Idempotent: run it after each
deploy and whenever the groups change. See recon_engine.governance for the model.

Steps:
1. Create the results tables if missing (same DDL as the runner).
2. Grant the users group read access; put the value mask on recon_mismatch.
3. Revoke every direct grant on the Lakebridge schema and its tables, except the owner's.
4. Report catalog-wide grants that would still expose the Lakebridge schema, and fail if
   --strict is true and any exist.
"""

from __future__ import annotations

import argparse
import sys


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--catalog", required=True)
    p.add_argument("--results-schema", required=True)
    p.add_argument("--lakebridge-schema", required=True)
    p.add_argument("--users-group", required=True)
    p.add_argument("--investigators-group", required=True)
    p.add_argument("--strict", default="false")
    p.add_argument("--src-path", required=True)
    return p.parse_args()


def grants_of(spark, securable: str, name: str) -> list[dict]:
    rows = spark.sql(f"SHOW GRANTS ON {securable} {name}").collect()
    return [
        {
            "principal": r["Principal"],
            "action_type": r["ActionType"],
            "object_type": r["ObjectType"],
        }
        for r in rows
    ]


def main() -> None:
    args = parse_args()
    sys.path.insert(0, args.src_path)
    from pyspark.sql import SparkSession

    from recon_engine import governance as gov
    from recon_engine.results import ResultStore

    spark = SparkSession.builder.getOrCreate()
    me = spark.sql("SELECT current_user() AS u").collect()[0]["u"]
    print(f"running as {me}")

    ResultStore(spark, args.catalog, args.results_schema).ensure()
    for stmt in gov.results_statements(
        args.catalog, args.results_schema, args.users_group, args.investigators_group
    ):
        print(stmt)
        spark.sql(stmt)

    lb = f"{gov.q(args.catalog)}.{gov.q(args.lakebridge_schema)}"
    exists = spark.sql(
        f"SHOW SCHEMAS IN {gov.q(args.catalog)} LIKE '{args.lakebridge_schema}'"
    ).collect()
    if exists:
        owner = spark.sql(f"DESCRIBE SCHEMA EXTENDED {lb}").collect()
        owner = next((r[1] for r in owner if r[0].lower() == "owner"), me)
        targets = [("SCHEMA", lb)] + [
            ("TABLE", f"{lb}.{gov.q(t['tableName'])}")
            for t in spark.sql(f"SHOW TABLES IN {lb}").collect()
        ]
        revoked = 0
        for securable, name in targets:
            for stmt in gov.revokes(securable, name, grants_of(spark, securable, name), owner):
                print(stmt)
                spark.sql(stmt)
                revoked += 1
        print(f"Lakebridge schema {lb}: owner {owner}, {revoked} grant(s) revoked")
    else:
        print(f"Lakebridge schema {lb} does not exist yet; nothing to restrict")

    catalog = gov.q(args.catalog)
    owner_rows = spark.sql(f"DESCRIBE CATALOG EXTENDED {catalog}").collect()
    cat_owner = next((r[1] for r in owner_rows if r[0].lower() == "owner"), None)
    exposure = gov.catalog_exposure(grants_of(spark, "CATALOG", catalog), {me})
    print(f"catalog {catalog} owner: {cat_owner} (the owner can read every schema in it)")
    for e in exposure:
        print(f"WARNING catalog-wide read grant: {e}")
    if exposure and args.strict.lower() == "true":
        raise SystemExit("catalog-wide grants expose the Lakebridge schema (see warnings)")
    print("done")


if __name__ == "__main__":
    main()
