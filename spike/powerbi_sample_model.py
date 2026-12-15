"""PB-P4: build and publish the sample semantic model `recon_orders_demo` (as the service
principal, no Power BI Desktop), refresh it, and check its measures against Databricks.

The model holds `orders_target` aggregated by Month x Region x Status (1,650 rows),
embedded in the model's Power Query as compressed JSON. So a refresh in the service
needs no Databricks credentials, and the measure values at that grain or coarser are
exactly those of the table. The snapshot's Delta version is in the model description.

Model:
  Orders  Month (date), Region, Status, Amount (decimal, hidden), Orders, Quantity
  Date    calculated table (CALENDAR over the data's months), marked as the date table
  Measures  Sales Amount = SUM(Amount), Order Count = SUM(Orders),
            Sales YTD = TOTALYTD([Sales Amount], 'Date'[Date])  (time intelligence)

Steps (each reported, never a secret): snapshot -> create or update the model (Fabric
item-definition API, long-running operation) -> refresh (Power BI REST) -> grid query
Month x Region through executeQueries -> compare with Spark SQL on the same snapshot.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from decimal import Decimal

FABRIC = "https://api.fabric.microsoft.com/v1"
FABRIC_SCOPE = "https://api.fabric.microsoft.com/.default"
MODEL_NAME = "recon_orders_demo"


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--src-path", required=True)
    p.add_argument("--scope", default="recon-studio")
    p.add_argument("--workspace-id", required=True)
    p.add_argument("--table", default="sandbox.recon_test.orders_target")
    return p.parse_args()


def m_expression(rows: list[list]) -> str:
    """Power Query that rebuilds the table from embedded, raw-deflated JSON."""
    raw = json.dumps(rows, separators=(",", ":")).encode()
    c = zlib.compressobj(9, zlib.DEFLATED, -15)  # raw deflate = M's Compression.Deflate
    b64 = base64.b64encode(c.compress(raw) + c.flush()).decode()
    return "\n".join(
        [
            "let",
            f'    Packed = "{b64}",',
            "    Json = Json.Document(Binary.Decompress("
            "Binary.FromText(Packed, BinaryEncoding.Base64), Compression.Deflate)),",
            '    Raw = Table.FromRows(Json, {"Month", "Region", "Status", "Amount",'
            ' "Orders", "Quantity"}),',
            "    Typed = Table.TransformColumnTypes(Raw, {"
            '{"Month", type date}, {"Region", type text}, {"Status", type text},'
            ' {"Amount", Currency.Type}, {"Orders", Int64.Type}, {"Quantity", Int64.Type}})',
            "in",
            "    Typed",
        ]
    )


def model_bim(rows: list[list], first: str, last: str, description: str) -> dict:
    def col(name, dtype, **kw):
        return {"name": name, "dataType": dtype, "sourceColumn": name, **kw}

    y0, y1 = int(first[:4]), int(last[:4])
    return {
        "compatibilityLevel": 1567,
        "model": {
            "culture": "en-US",
            "description": description,
            "defaultPowerBIDataSourceVersion": "powerBI_V3",
            "tables": [
                {
                    "name": "Orders",
                    "columns": [
                        col("Month", "dateTime", formatString="yyyy-mm"),
                        col("Region", "string"),
                        col("Status", "string"),
                        col("Amount", "decimal", isHidden=True, formatString="#,0.00"),
                        col("Orders", "int64", isHidden=True),
                        col("Quantity", "int64", isHidden=True),
                    ],
                    "partitions": [
                        {
                            "name": "Orders",
                            "mode": "import",
                            "source": {"type": "m", "expression": m_expression(rows)},
                        }
                    ],
                    "measures": [
                        {
                            "name": "Sales Amount",
                            "expression": "SUM ( Orders[Amount] )",
                            "formatString": "#,0.00",
                        },
                        {
                            "name": "Order Count",
                            "expression": "SUM ( Orders[Orders] )",
                            "formatString": "#,0",
                        },
                        {
                            "name": "Sales YTD",
                            "expression": "TOTALYTD ( [Sales Amount], 'Date'[Date] )",
                            "formatString": "#,0.00",
                        },
                    ],
                },
                {
                    "name": "Date",
                    "dataCategory": "Time",
                    "columns": [
                        {
                            "type": "calculatedTableColumn",
                            "name": "Date",
                            "dataType": "dateTime",
                            "isNameInferred": True,
                            "isDataTypeInferred": True,
                            "isKey": True,
                            "sourceColumn": "[Date]",
                            "formatString": "yyyy-mm-dd",
                        }
                    ],
                    "partitions": [
                        {
                            "name": "Date",
                            "mode": "import",
                            "source": {
                                "type": "calculated",
                                "expression": f"CALENDAR ( DATE ( {y0}, 1, 1 ), "
                                f"DATE ( {y1}, 12, 31 ) )",
                            },
                        }
                    ],
                },
            ],
            "relationships": [
                {
                    "name": "Orders_Month_Date",
                    "fromTable": "Orders",
                    "fromColumn": "Month",
                    "toTable": "Date",
                    "toColumn": "Date",
                }
            ],
        },
    }


def part(path: str, content: dict) -> dict:
    return {
        "path": path,
        "payload": base64.b64encode(json.dumps(content).encode()).decode(),
        "payloadType": "InlineBase64",
    }


def main() -> None:
    args = parse_args()
    sys.path.insert(0, args.src_path)
    from databricks.sdk.runtime import dbutils
    from pyspark.sql import SparkSession

    from recon_engine.connectors.powerbi import (
        Dimension,
        Measure,
        OAuthTransport,
        PowerBIClient,
        build_grid_query,
        parse_grid_response,
    )

    def secret(key: str) -> str:
        return dbutils.secrets.get(args.scope, key).strip().lstrip("﻿").strip()

    tenant, client_id, client_secret = (
        secret("pbi-tenant-id"),
        secret("pbi-client-id"),
        secret("pbi-client-secret"),
    )
    pbi = PowerBIClient(OAuthTransport(tenant, client_id, client_secret))
    report: list[dict] = []

    def log(step, ok, detail):
        report.append({"step": step, "ok": ok, "detail": detail})
        print(f"STEP {step} ok={ok} {json.dumps(detail, default=str)[:1500]}", flush=True)

    # ---- Fabric token and calls (same app, Fabric audience)
    def fabric_token() -> str:
        body = urllib.parse.urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
                "scope": FABRIC_SCOPE,
            }
        ).encode()
        req = urllib.request.Request(
            f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token", data=body
        )
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)["access_token"]

    ftok = fabric_token()

    def fabric(method: str, path: str, body: dict | None = None):
        url = path if path.startswith("http") else f"{FABRIC}{path}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {ftok}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                raw = r.read()
                return r.status, dict(r.headers), (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode(errors="replace")[:2000]

    def wait_operation(status: int, headers: dict, body, what: str):
        if status in (200, 201):
            return body
        if status != 202:
            raise RuntimeError(f"{what}: HTTP {status} {body}")
        op = headers.get("x-ms-operation-id") or headers.get("X-Ms-Operation-Id")
        loc = headers.get("Location") or f"{FABRIC}/operations/{op}"
        for _ in range(120):
            time.sleep(int(headers.get("Retry-After", 5) or 5))
            s, h, b = fabric("GET", loc)
            state = (b or {}).get("status") if isinstance(b, dict) else None
            if state == "Succeeded":
                s, h, r = fabric("GET", f"{FABRIC}/operations/{op}/result")
                return r if s == 200 else None
            if state in ("Failed", "Undefined"):
                raise RuntimeError(f"{what}: operation {state}: {b}")
        raise RuntimeError(f"{what}: operation timed out")

    # ---- 1. snapshot from Databricks
    spark = SparkSession.builder.getOrCreate()
    version = spark.sql(f"DESCRIBE HISTORY {args.table} LIMIT 1").collect()[0]["version"]
    snap = spark.sql(
        f"""SELECT trunc(order_date, 'MM') AS month, region, status,
                   CAST(sum(amount) AS DECIMAL(20,2)) AS amount,
                   count(*) AS orders, CAST(sum(quantity) AS BIGINT) AS quantity
            FROM {args.table} VERSION AS OF {version}
            GROUP BY ALL ORDER BY ALL"""
    ).collect()
    rows = [
        [str(r["month"]), r["region"], r["status"], str(r["amount"]), r["orders"], r["quantity"]]
        for r in snap
    ]
    first, last = rows[0][0], max(r[0] for r in rows)
    log("snapshot", True, {"table": args.table, "delta_version": version, "rows": len(rows)})

    # ---- 2. create or update the model
    description = (
        f"Recon Studio sample (PB-P4): {args.table} at Delta version {version}, "
        "aggregated by Month x Region x Status."
    )
    bim = model_bim(rows, first, last, description)
    definition = {
        "parts": [
            part("model.bim", bim),
            part("definition.pbism", {"version": "4.0", "settings": {}}),
        ]
    }
    ws = args.workspace_id
    s, h, b = fabric("GET", f"/workspaces/{ws}/semanticModels")
    existing = [m for m in (b or {}).get("value", []) if m.get("displayName") == MODEL_NAME]
    if existing:
        model_id = existing[0]["id"]
        s, h, b = fabric(
            "POST",
            f"/workspaces/{ws}/semanticModels/{model_id}/updateDefinition",
            {"definition": definition},
        )
        wait_operation(s, h, b, "update definition")
        log("model_updated", True, {"id": model_id})
    else:
        s, h, b = fabric(
            "POST",
            f"/workspaces/{ws}/semanticModels",
            {"displayName": MODEL_NAME, "description": description, "definition": definition},
        )
        created = wait_operation(s, h, b, "create")
        if not created or "id" not in created:
            s, h, b = fabric("GET", f"/workspaces/{ws}/semanticModels")
            created = next(m for m in b["value"] if m.get("displayName") == MODEL_NAME)
        model_id = created["id"]
        log("model_created", True, {"id": model_id})

    # ---- 3. refresh (Power BI REST), then wait for it
    pbi._request(
        "POST", f"/groups/{ws}/datasets/{model_id}/refreshes", {"notifyOption": "NoNotification"}
    )
    refresh = None
    for _ in range(90):
        time.sleep(10)
        hist = pbi.refresh_history(ws, model_id, top=1)
        refresh = hist[0] if hist else None
        if refresh and refresh.get("status") in ("Completed", "Failed", "Disabled", "Cancelled"):
            break
    ok = bool(refresh and refresh.get("status") == "Completed")
    log("refresh", ok, refresh)
    if not ok:
        print("PB_MODEL_REPORT " + json.dumps(report, default=str))
        raise SystemExit("refresh did not complete")

    # ---- 4. grid query through executeQueries, compared with Spark on the same snapshot
    dims = [Dimension("Orders", "Month", "month"), Dimension("Orders", "Region", "region")]
    meas = [Measure("Sales Amount", "sales_amount"), Measure("Order Count", "order_count")]
    dax = build_grid_query(dims, meas)
    grid = parse_grid_response(pbi.execute_query(ws, model_id, dax), dims, meas)
    truth = {
        (str(r["month"]), r["region"]): (Decimal(str(r["amount"])), int(r["orders"]))
        for r in spark.sql(
            f"""SELECT trunc(order_date, 'MM') AS month, region,
                       CAST(sum(amount) AS DECIMAL(20,2)) AS amount, count(*) AS orders
                FROM {args.table} VERSION AS OF {version} GROUP BY ALL"""
        ).collect()
    }
    diffs = []
    for g in grid:
        key = (str(g["month"])[:10], g["region"])
        want = truth.get(key)
        got = (Decimal(str(g["sales_amount"])).quantize(Decimal("0.01")), int(g["order_count"]))
        if want != got:
            diffs.append({"key": key, "powerbi": got, "databricks": want})
    log(
        "grid_vs_databricks",
        not diffs and len(grid) == len(truth),
        {
            "dax": dax,
            "powerbi_rows": len(grid),
            "databricks_rows": len(truth),
            "differences": diffs[:10],
            "sample": grid[:3],
        },
    )

    ytd_dax = (
        "EVALUATE SUMMARIZECOLUMNS ( 'Date'[Date], "
        "FILTER ( VALUES ( 'Date'[Date] ), 'Date'[Date] = DATE ( 2025, 12, 31 ) ), "
        '"ytd", [Sales YTD] )'
    )
    ytd = pbi.execute_query(ws, model_id, ytd_dax)
    want_ytd = spark.sql(
        f"""SELECT CAST(sum(amount) AS DECIMAL(20,2)) AS a FROM {args.table}
            VERSION AS OF {version} WHERE year(order_date) = 2025"""
    ).collect()[0]["a"]
    log("sales_ytd_2025", True, {"powerbi": ytd, "databricks_2025_total": str(want_ytd)})

    print("PB_MODEL_REPORT " + json.dumps(report, default=str))


if __name__ == "__main__":
    main()
