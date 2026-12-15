"""PB2 integration test: read recon_orders_demo through the connector, in memory.

Runs as a job (the deployer). It makes sure the dev Unity Catalog HTTP connection
exists, reads the Month x Region grid through it, and compares it with Spark SQL on
the Delta version the model was built from. Paging is forced once to show it gives
the same grid. No table is written. No secret or token is printed.
"""

from __future__ import annotations

import argparse
import json
import sys
import time


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--src-path", required=True)
    p.add_argument("--connection", default="recon_pbi")
    p.add_argument("--scope", default="recon-studio")
    p.add_argument("--workspace-id", required=True)
    p.add_argument("--dataset-id", required=True)
    p.add_argument("--table", default="sandbox.recon_test.orders_target")
    p.add_argument("--delta-version", type=int, default=3)
    return p.parse_args()


def main() -> None:
    args = parse_args()
    sys.path.insert(0, args.src_path)
    from databricks.sdk.runtime import dbutils
    from pyspark.sql import SparkSession
    from pyspark.sql import functions as F

    from recon_engine.connectors.base import connector_for, grain_for
    from recon_engine.connectors.powerbi import (
        PowerBIClient,
        PowerBIModelConnector,
        UCConnectionTransport,
    )
    from recon_engine.models import ReconConfig

    spark = SparkSession.builder.getOrCreate()
    report: list[dict] = []
    ok_all = True

    def log(step, ok, detail):
        nonlocal ok_all
        ok_all &= bool(ok)
        report.append({"step": step, "ok": bool(ok), "detail": detail})
        print(f"[{'ok' if ok else 'FAIL'}] {step}: {json.dumps(detail, default=str)[:1500]}")

    # 1. The dev connection: credentials stay in the secret scope, referenced by secret().
    conn = args.connection
    try:
        spark.sql(f"DESCRIBE CONNECTION {conn}").collect()
        log("connection", True, {"name": conn, "created": False})
    except Exception:  # noqa: BLE001
        tenant = dbutils.secrets.get(args.scope, "pbi-tenant-id").strip().lstrip("\ufeff")
        client_id = dbutils.secrets.get(args.scope, "pbi-client-id").strip().lstrip("\ufeff")
        for v in (tenant, client_id):
            if not all(c.isalnum() or c == "-" for c in v):
                raise SystemExit("unexpected characters in a Power BI id secret") from None
        spark.sql(
            f"""CREATE CONNECTION {conn} TYPE HTTP OPTIONS (
                host 'https://api.powerbi.com', port '443', base_path '/v1.0/myorg',
                client_id '{client_id}',
                client_secret secret('{args.scope}', 'pbi-client-secret'),
                oauth_scope 'https://analysis.windows.net/powerbi/api/.default',
                token_endpoint 'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token'
            )"""
        )
        log("connection", True, {"name": conn, "created": True})

    cfg = ReconConfig.model_validate(
        {
            "name": "pb2_orders_sales_by_month_region",
            "source": dict(zip(("catalog", "schema", "table"), args.table.split("."), strict=True)),
            "target": {
                "kind": "powerbi_model",
                "connection": conn,
                "workspace_id": args.workspace_id,
                "dataset_id": args.dataset_id,
            },
            "measure_check": {
                "dimensions": [
                    {
                        "alias": "month",
                        "source": {"column": "order_month"},
                        "target": {"table": "Orders", "column": "Month"},
                    },
                    {
                        "alias": "region",
                        "source": {"column": "region"},
                        "target": {"table": "Orders", "column": "Region"},
                    },
                ],
                "measures": [
                    {"alias": "sales", "source": "sum(amount)", "target": "Sales Amount"},
                    {"alias": "orders", "source": "count(*)", "target": "Order Count"},
                ],
            },
        }
    )
    grain = grain_for(cfg, "target")

    # 2. Read the model side through the connector (UC connection transport).
    t0 = time.time()
    read = connector_for(cfg.target).read(spark, cfg.target, grain)
    pbi = read.df
    log(
        "read_model_side",
        read.evidence["rows"] > 0,
        {
            "seconds": round(time.time() - t0, 1),
            "schema": pbi.schema.simpleString(),
            "evidence": {k: v for k, v in read.evidence.items() if k != "queries"},
            "first_query": read.evidence["queries"][-1],
        },
    )

    # 3. Ground truth on the same Delta version.
    truth = spark.sql(
        f"""SELECT trunc(order_date, 'MM') AS month, region,
                   CAST(sum(amount) AS DOUBLE) AS sales, CAST(count(*) AS DOUBLE) AS orders
            FROM {args.table} VERSION AS OF {args.delta_version} GROUP BY ALL"""
    )
    joined = (
        pbi.withColumn("month", F.to_date("month"))
        .alias("p")
        .join(truth.alias("t"), ["month", "region"], "full_outer")
    )
    diffs = joined.where(
        F.col("p.sales").isNull()
        | F.col("t.sales").isNull()
        | (F.abs(F.col("p.sales") - F.col("t.sales")) > 0.005)
        | (F.col("p.orders") != F.col("t.orders"))
    )
    n_diff = diffs.count()
    log(
        "grid_equals_databricks",
        n_diff == 0 and pbi.count() == truth.count(),
        {
            "powerbi_rows": pbi.count(),
            "databricks_rows": truth.count(),
            "differences": n_diff,
            "sample": [r.asDict() for r in diffs.limit(5).collect()],
        },
    )

    # 4. Forced paging gives the same grid.
    paged = PowerBIModelConnector(page_rows=40).read(spark, cfg.target, grain)
    same = paged.df.exceptAll(pbi).count() == 0 and pbi.exceptAll(paged.df).count() == 0
    log(
        "paged_read_equals_single_read",
        same and paged.evidence["pages"] > 1,
        {"pages": paged.evidence["pages"], "requests": paged.evidence["requests"]},
    )

    # 5. How large an answer the UC transport carries (PB0 measured 12.3 MB direct).
    transport = UCConnectionTransport(spark, conn)
    client = PowerBIClient(transport)
    for rows, pad in [(40_000, 100), (90_000, 100)]:
        dax = (
            f'EVALUATE SELECTCOLUMNS(GENERATESERIES(1, {rows}), "v", [Value],'
            f' "p", REPT("x", {pad}))'
        )
        t0 = time.time()
        try:
            resp = transport.send(
                "POST",
                f"/groups/{args.workspace_id}/datasets/{args.dataset_id}/executeQueries",
                {"queries": [{"query": dax}], "serializerSettings": {"includeNulls": True}},
            )
            body = json.loads(resp.text) if resp.status == 200 else {}
            table = (body.get("results") or [{}])[0].get("tables", [{}])[0]
            log(
                f"uc_transport_{rows}_rows",
                resp.status == 200 and len(table.get("rows", [])) == rows,
                {
                    "status": resp.status,
                    "bytes": len(resp.text.encode()),
                    "rows": len(table.get("rows", [])),
                    "table_error": table.get("error"),
                    "seconds": round(time.time() - t0, 1),
                },
            )
        except Exception as e:  # noqa: BLE001
            log(f"uc_transport_{rows}_rows", False, str(e)[:800])
    del client

    print("PB2_READ_REPORT " + json.dumps(report, default=str))
    if not ok_all:
        raise SystemExit("PB2 integration checks failed")


if __name__ == "__main__":
    main()
